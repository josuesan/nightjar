# nightjar

Bot de Telegram que vigila la venta de entradas y avisa solo cuando sale algo nuevo y oficial.
Corre gratis cada ~5 min en GitHub Actions. **No compra**: te manda el enlace y compras tú.

## Setup (10 min)

1. En Telegram, habla con @BotFather → `/newbot` → copia el token.
2. Guarda el token como secreto (te lo pide por la terminal, no queda en el historial):
   ```bash
   gh secret set TELEGRAM_BOT_TOKEN
   ```
3. Escríbele `/start` a tu bot y corre el workflow a mano:
   ```bash
   gh workflow run watch
   ```
   El bot te responde con tu chat id.
4. Guarda el chat id:
   ```bash
   gh secret set TELEGRAM_CHAT_ID
   ```
5. Opcional pero recomendado: una key de IA filtra rumores y detecta lo URGENTE. Gemini tiene capa gratis (aistudio.google.com → Get API key); también sirve una de Claude.
   ```bash
   gh secret set GEMINI_API_KEY      # o ANTHROPIC_API_KEY
   ```

## Comandos

- `/watch <nombre>`: vigilar un artista o evento (incluye Google News)
- `/add <nombre> <url>`: agregar una página
- `/contexto <nombre>: <texto>`: lo que ya se sabe y tu objetivo de compra (cantidad, show, precio, tope, fila)
- `/list`, `/estado`, `/stop <nombre>`

Los comandos se aplican en la próxima corrida (GitHub atrasa los cron: pueden tardar 5-30 min).

## Cómo funciona

- `bot.py` lee los comandos pendientes, revisa cada fuente y compara contra `state.json`.
- La primera corrida de cada fuente solo guarda lo que hay, sin avisar.
- Una línea nueva es candidata si menciona venta/entradas/gira y el artista (o la URL ya es del artista).
- Con `GEMINI_API_KEY` (o `ANTHROPIC_API_KEY`), la IA decide si es oficial y nuevo según el contexto del watch. Modelos: variable `GEMINI_MODEL` (default `gemini-3.5-flash-lite`) o `CLAUDE_MODEL` (default `claude-opus-5-5`). Probar la IA: `gh workflow run watch -f selftest=true`.
- El workflow commitea `state.json` en cada cambio.

## Límites conocidos

- X, Instagram y Reddit piden login (probado): no se pueden leer gratis. Se cubren con Google News; para lo más rápido, activa las notificaciones de @rawayana y @concertsmusicve en tu teléfono.
- rawayana.com y dondeeselafter.com se arman con JavaScript: el bot solo ve el HTML inicial.
- mitickera.com bloquea bots (403); no está en la lista.
- GitHub puede pausar los cron de un repo sin actividad en 60 días; te avisa por correo antes.

## Local

```bash
pip install -r requirements.txt pytest
python -m pytest -q tests
STATE_FILE=local-state.json DRY_RUN=1 python bot.py
```
