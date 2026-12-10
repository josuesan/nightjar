import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["DRY_RUN"] = "1"
os.environ.pop("ANTHROPIC_API_KEY", None)

import bot


def test_candidate_needs_name_on_generic_ticketera():
    url = "https://ve.ticketmundo.com"
    assert not bot.is_candidate("Entradas para Karol G ya a la venta", "Rawayana", url, False)
    assert bot.is_candidate("Rawayana: entradas ya a la venta", "Rawayana", url, False)


def test_candidate_on_artist_page_skips_name():
    url = "https://dondeeselafter.com/rawayana-tour"
    assert bot.is_candidate("Caracas 2 de abril - Comprar entradas", "Rawayana", url, False)
    assert not bot.is_candidate("Suscríbete al newsletter", "Rawayana", url, False)


def test_accents_and_word_boundaries():
    assert bot.is_candidate("RAWAYANA anuncia GIRA", "Rawayana", "https://x.com", False)
    assert not bot.is_candidate("Rawayana showcase", "Rawayana", "https://x.com", False)
    assert not bot.contains_word(bot.norm("ventana"), "venta")


def test_new_lines_and_remember():
    lines = [{"text": "A uno", "link": ""}, {"text": "B dos", "link": ""}]
    seen = bot.remember([], lines[:1])
    assert [l["text"] for l in bot.new_lines(seen, lines)] == ["B dos"]


def test_extract_html_and_rss():
    html = "<html><script>x()</script><body><h1>Rawayana Tour</h1><p>Entradas pronto</p></body></html>"
    texts = [l["text"] for l in bot.extract_html_lines(html, "https://a")]
    assert texts == ["Rawayana Tour", "Entradas pronto"]
    rss = "<rss><channel><item><title>Rawayana gira</title><link>https://n/1</link></item></channel></rss>"
    assert bot.extract_rss_lines(rss) == [{"text": "Rawayana gira", "link": "https://n/1"}]


def test_commands():
    state = {"offset": 0, "watches": {}}
    assert "vigilo Bad Bunny" in bot.handle_command(state, "/watch Bad Bunny")
    bot.handle_command(state, "/add Bad Bunny https://a.com https://b.com")
    assert state["watches"]["bad-bunny"]["urls"] == ["https://a.com", "https://b.com"]
    bot.handle_command(state, "/contexto bad bunny: 2 entradas, máximo 100$")
    assert state["watches"]["bad-bunny"]["context"] == "2 entradas, máximo 100$"
    assert "https://a.com" in bot.handle_command(state, "/list")
    bot.handle_command(state, "/stop Bad Bunny")
    assert state["watches"] == {}


def test_baseline_then_alert(monkeypatch):
    sent = []
    monkeypatch.setattr(bot, "send", lambda text, button_url=None, chat_id=None: sent.append((text, button_url)))
    url = "https://dondeeselafter.com/rawayana-tour"
    pages = iter([
        "<p>Rawayana tour</p><p>Próximamente</p>",
        "<p>Rawayana tour</p><p>Próximamente</p><p>Caracas: entradas a la venta</p>",
    ])
    monkeypatch.setattr(bot, "fetch", lambda u: next(pages))
    watch = bot.new_watch("Rawayana")
    bot.check_source(watch, url, False)
    assert sent == []
    bot.check_source(watch, url, False)
    assert len(sent) == 1 and "Caracas: entradas a la venta" in sent[0][0] and sent[0][1] == url


def test_fetch_errors_alert_once(monkeypatch):
    sent = []
    monkeypatch.setattr(bot, "send", lambda text, button_url=None, chat_id=None: sent.append(text))

    def boom(u):
        raise bot.requests.ConnectionError("down")

    monkeypatch.setattr(bot, "fetch", boom)
    watch = bot.new_watch("Rawayana")
    for _ in range(5):
        bot.check_source(watch, "https://a", False)
    assert len(sent) == 1
