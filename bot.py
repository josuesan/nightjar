"""Ticket watch bot: checks pages and news for ticket sales and alerts via Telegram.

Runs once per invocation (designed for a GitHub Actions cron):
1. Reads pending Telegram commands (/watch, /add, /list, /stop).
2. Checks every watch's sources and alerts on new, relevant lines.
3. Saves state.json (the workflow commits it).
"""

import hashlib
import json
import os
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup

STATE_FILE = os.environ.get("STATE_FILE", "state.json")
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"
DRY_RUN = os.environ.get("DRY_RUN") == "1"

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
SALE_WORDS = [
    "entradas", "entrada", "boletos", "boleto", "tickets", "ticket", "preventa",
    "pre-venta", "venta", "comprar", "compra", "on sale", "presale", "agotado",
    "sold out", "gira", "tour", "concierto", "show", "fecha", "fechas", "estadio",
]
# News headlines need a sale word; "gira"/"concierto" alone is mostly noise.
NEWS_SALE_WORDS = [
    "entradas", "entrada", "boletos", "boleto", "tickets", "ticket", "preventa",
    "pre-venta", "venta", "ticketera", "precios", "precio", "comprar", "on sale",
    "presale", "agotado", "sold out",
]
MAX_SEEN = 5000
MAX_ALERT_LINES = 5
ERROR_ALERT_AFTER = 3


# ---------- pure helpers ----------

def norm(text):
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", norm(name)).strip("-")


def line_hash(text):
    return hashlib.sha1(norm(text).encode()).hexdigest()[:12]


def news_url(query):
    q = quote_plus(f'"{query}" entradas OR boletos OR tickets OR preventa OR ticketera OR Banesco')
    return f"https://news.google.com/rss/search?q={q}&hl=es-419&gl=VE&ceid=VE:es-419"


def extract_html_lines(html, base_url):
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    lines = []
    for raw in soup.get_text("\n").split("\n"):
        text = " ".join(raw.split())
        if 4 <= len(text) <= 300:
            lines.append({"text": text, "link": base_url})
    return lines


def extract_rss_lines(xml_text):
    root = ET.fromstring(xml_text)
    lines = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if title:
            lines.append({"text": title, "link": link})
    return lines


def contains_word(text_norm, word):
    return re.search(rf"(?<![a-z0-9]){re.escape(norm(word))}(?![a-z0-9])", text_norm) is not None


def is_candidate(text, watch_name, source_url, is_news):
    t = norm(text)
    words = NEWS_SALE_WORDS if is_news else SALE_WORDS
    has_sale = any(contains_word(t, w) for w in words)
    if not has_sale:
        return False
    # News search is already filtered by name; a page whose URL names the artist is too.
    if is_news or slug(watch_name) in norm(source_url).replace("_", "-"):
        return True
    return contains_word(t, watch_name)


def new_lines(seen, lines):
    seen_set = set(seen)
    out, added = [], set()
    for line in lines:
        h = line_hash(line["text"])
        if h not in seen_set and h not in added:
            out.append(line)
            added.add(h)
    return out


def remember(seen, lines):
    merged = list(seen) + [line_hash(l["text"]) for l in lines]
    deduped = list(dict.fromkeys(merged))
    return deduped[-MAX_SEEN:]


# ---------- state ----------

def load_state():
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
    except FileNotFoundError:
        state = {}
    state.setdefault("offset", 0)
    state.setdefault("watches", {})
    return state


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")


def new_watch(name):
    return {"name": name, "urls": [], "sources": {}, "context": ""}


# ---------- telegram ----------

def tg(method, **payload):
    if DRY_RUN:
        print(f"[dry-run] {method}: {json.dumps(payload, ensure_ascii=False)[:500]}")
        return {"ok": True, "result": []}
    r = requests.post(f"https://api.telegram.org/bot{TOKEN}/{method}", json=payload, timeout=30)
    data = r.json()
    if not data.get("ok"):
        print(f"telegram {method} failed: {data.get('description')}", file=sys.stderr)
    return data


def send(text, button_url=None, chat_id=None):
    payload = {"chat_id": chat_id or CHAT_ID, "text": text[:4000], "disable_web_page_preview": True}
    if button_url and button_url.startswith("http"):
        payload["reply_markup"] = {"inline_keyboard": [[{"text": "🎟 Abrir / comprar", "url": button_url}]]}
    tg("sendMessage", **payload)


HELP = (
    "Comandos:\n"
    "/watch <nombre> — vigilar un artista/evento (incluye noticias)\n"
    "/add <nombre> <url> — agregar una página a vigilar\n"
    "/list — ver lo que vigilo\n"
    "/estado — confirmar que sigo vivo y cómo están las fuentes\n"
    "/contexto <nombre>: <texto> — lo que ya se sabe y tu objetivo de compra\n"
    "/stop <nombre> — dejar de vigilar\n\n"
    "Reviso cada ~10 min. Los comandos se aplican en la próxima revisión."
)


def handle_command(state, text):
    parts = text.strip().split()
    if not parts:
        return None
    cmd = parts[0].split("@")[0].lower()
    args = parts[1:]
    watches = state["watches"]

    if cmd in ("/start", "/help"):
        return HELP

    if cmd == "/watch":
        if not args:
            return "Uso: /watch <nombre>"
        name = " ".join(args)
        key = slug(name)
        if key in watches:
            return f"Ya vigilo {watches[key]['name']}."
        watches[key] = new_watch(name)
        return f"Listo, vigilo {name}. Agrega páginas con /add {name} <url>."

    if cmd == "/add":
        urls = [a for a in args if a.startswith("http")]
        name = " ".join(a for a in args if not a.startswith("http"))
        if not urls or not name:
            return "Uso: /add <nombre> <url>"
        key = slug(name)
        watch = watches.setdefault(key, new_watch(name))
        for url in urls:
            if url not in watch["urls"]:
                watch["urls"].append(url)
        return f"Agregado a {watch['name']}: " + ", ".join(urls)

    if cmd == "/list":
        if not watches:
            return "No vigilo nada. Usa /watch <nombre>."
        out = []
        for w in watches.values():
            out.append(f"• {w['name']} (noticias + {len(w['urls'])} páginas)")
            out.extend(f"   {u}" for u in w["urls"])
        return "\n".join(out)

    if cmd == "/contexto":
        rest = text.strip().split(None, 1)[1] if len(parts) > 1 else ""
        name, sep, ctx = rest.partition(":")
        key = slug(name)
        if not sep or key not in watches:
            return "Uso: /contexto <nombre>: <texto>"
        watches[key]["context"] = ctx.strip()
        return f"Contexto de {watches[key]['name']} actualizado."

    if cmd == "/estado":
        if not watches:
            return "Estoy vivo, pero no vigilo nada. Usa /watch <nombre>."
        out = ["Estoy vivo y revisando. Sin novedades oficiales no te escribo."]
        for w in watches.values():
            srcs = w["sources"].values()
            bad = [u for u, src in w["sources"].items() if src["errors"]]
            out.append(f"• {w['name']}: {len(srcs) - len(bad)}/{len(srcs)} fuentes OK. "
                       f"Último aviso: {w.get('last_alert') or 'ninguno todavía'}")
            out.extend(f"   ⚠️ falla: {u}" for u in bad)
        return "\n".join(out)

    if cmd == "/stop":
        key = slug(" ".join(args))
        if key not in watches:
            return "No encontré ese nombre. Mira /list."
        removed = watches.pop(key)
        return f"Dejé de vigilar {removed['name']}."

    return "No entendí. " + HELP


def process_commands(state):
    data = tg("getUpdates", offset=state["offset"], timeout=0, allowed_updates=["message"])
    for update in data.get("result", []):
        state["offset"] = update["update_id"] + 1
        msg = update.get("message") or {}
        chat = str((msg.get("chat") or {}).get("id", ""))
        text = msg.get("text") or ""
        if not text.startswith("/"):
            continue
        if not CHAT_ID:
            send(f"Tu chat id es {chat}. Guárdalo como secreto TELEGRAM_CHAT_ID.", chat_id=chat)
            continue
        if chat != CHAT_ID:
            continue
        reply = handle_command(state, text)
        if reply:
            send(reply)


# ---------- checking ----------

def fetch(url):
    r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "es,en;q=0.8"}, timeout=25)
    r.raise_for_status()
    return r.text


VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "relevant": {"type": "boolean"},
        "urgent": {"type": "boolean"},
        "summary": {"type": "string"},
    },
    "required": ["relevant", "urgent", "summary"],
    "additionalProperties": False,
}


def build_prompt(watch, url, lines):
    listing = "\n".join(f"- {l['text']}" for l in lines)
    context = watch.get("context") or "(sin contexto previo)"
    return (
        f"Vigilas la venta de entradas para: {watch['name']}.\n\n"
        f"Lo que ya se sabe y el objetivo de compra:\n{context}\n\n"
        f"Estas líneas aparecieron nuevas en {url}:\n{listing}\n\n"
        "Marca relevant=true solo si hay algo oficial y nuevo respecto a lo que ya se sabe: "
        "fecha, ciudad, venue, productora, ticketera, precio, inicio de preventa o venta, o "
        "enlace de compra. La prensa y los fans son pistas, no confirmación: si no viene de "
        "una fuente oficial, dilo en el resumen. Ignora otros artistas y notas viejas. "
        "Marca urgent=true si la venta ya abrió o abre en menos de 24 horas. "
        "Si algo parece reventa o estafa (reventa antes de la venta oficial, 'alquiler' de "
        "cuentas bancarias para preventas, enlaces o números no oficiales), adviértelo. "
        "Resume en español venezolano (ustedes, nunca vos), corto y directo: qué salió, "
        "dónde, cuándo y qué zona entra en el rango de precio si hay precios.\n\n"
        'Responde solo con JSON: {"relevant": bool, "urgent": bool, "summary": "texto"}'
    )


def parse_verdict(text):
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
        return bool(data["relevant"]), bool(data.get("urgent", False)), str(data.get("summary", ""))
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def gemini_verdict(prompt):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    r = requests.post(url, json=body, headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, timeout=60)
    if r.status_code != 200:
        print(f"gemini error {r.status_code}: {r.text[:300]}", file=sys.stderr)
        return None
    data = r.json()
    parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
    return parse_verdict("".join(p.get("text", "") for p in parts))


def claude_verdict(prompt):
    import anthropic

    client = anthropic.Anthropic()
    try:
        response = client.beta.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=2000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={
                "effort": "low",
                "format": {"type": "json_schema", "schema": VERDICT_SCHEMA},
            },
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.APIStatusError as e:
        print(f"claude error {e.status_code}: {e.message}", file=sys.stderr)
        return None
    except anthropic.APIConnectionError:
        print("claude connection error", file=sys.stderr)
        return None
    if response.stop_reason == "refusal":
        return None
    return parse_verdict(next((b.text for b in response.content if b.type == "text"), ""))


def llm_filter(watch, url, lines):
    """Returns (relevant, urgent, summary). With no AI key, or if the AI fails, alerts unfiltered."""
    prompt = build_prompt(watch, url, lines)
    verdict = None
    try:
        if os.environ.get("GEMINI_API_KEY"):
            verdict = gemini_verdict(prompt)
        elif os.environ.get("ANTHROPIC_API_KEY"):
            verdict = claude_verdict(prompt)
        else:
            return True, False, None
    except requests.RequestException as e:
        print(f"ai request failed: {e}", file=sys.stderr)
    return verdict or (True, False, None)


def check_source(watch, url, is_news):
    src = watch["sources"].setdefault(url, {"seen": [], "errors": 0, "baseline": False})
    try:
        body = fetch(url)
        lines = extract_rss_lines(body) if is_news else extract_html_lines(body, url)
    except (requests.RequestException, ET.ParseError) as e:
        src["errors"] += 1
        print(f"fetch failed {url}: {e}", file=sys.stderr)
        if src["errors"] == ERROR_ALERT_AFTER:
            send(f"⚠️ No puedo leer {url} ({ERROR_ALERT_AFTER} intentos seguidos): {e}")
        return
    src["errors"] = 0

    fresh = new_lines(src["seen"], lines)
    src["seen"] = remember(src["seen"], lines)
    if not src["baseline"]:
        src["baseline"] = True
        return

    candidates = [l for l in fresh if is_candidate(l["text"], watch["name"], url, is_news)]
    if not candidates:
        return
    relevant, urgent, summary = llm_filter(watch, url, candidates)
    if not relevant:
        print(f"filtered {len(candidates)} lines from {url}")
        return

    shown = candidates[:MAX_ALERT_LINES]
    body = summary or "\n".join(f"• {l['text']}" for l in shown)
    label = "Noticias" if is_news else url
    watch["last_alert"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    head = "🔴 URGENTE" if urgent else "🚨"
    send(f"{head} {watch['name']}\n{body}\n\nFuente: {label}", button_url=shown[0]["link"])


def check_all(state):
    for watch in state["watches"].values():
        check_source(watch, news_url(watch["name"]), is_news=True)
        for url in watch["urls"]:
            check_source(watch, url, is_news=False)
        live = {news_url(watch["name"]), *watch["urls"]}
        watch["sources"] = {u: s for u, s in watch["sources"].items() if u in live}


def selftest():
    watch = {"name": "Rawayana", "context": "Shows el 2 y 3 de abril de 2027 en Caracas. Sin ticketera oficial aún."}
    lines = [{"text": "Rawayana: entradas a la venta desde el lunes en Ticketmundo, desde 50$", "link": ""}]
    provider = "gemini" if os.environ.get("GEMINI_API_KEY") else "claude" if os.environ.get("ANTHROPIC_API_KEY") else "none"
    prompt = build_prompt(watch, "https://ejemplo.com", lines)
    verdict = gemini_verdict(prompt) if provider == "gemini" else claude_verdict(prompt) if provider == "claude" else None
    print(f"selftest provider={provider} verdict={verdict}")
    if provider != "none" and verdict is None:
        sys.exit(1)


def main():
    if os.environ.get("SELFTEST") == "1":
        selftest()
        return
    if not TOKEN and not DRY_RUN:
        # Exit cleanly so the cron doesn't fail every 10 min before setup is done.
        print("Falta TELEGRAM_BOT_TOKEN; nada que hacer.")
        return
    state = load_state()
    try:
        process_commands(state)
        if CHAT_ID or DRY_RUN:
            check_all(state)
    finally:
        save_state(state)


if __name__ == "__main__":
    main()
