# Garmin Coach — Telegram + MCP (local)

Acceso a tus datos de Garmin Connect mientras tu PC está encendida:

- **`bot.py`** — bot de Telegram. Le escribís y un LLM (Gemini por defecto)
  responde consultando tus datos reales de Garmin.
- **`mcp_server.py`** — servidor MCP: se conecta a Claude Desktop (por stdio, en
  la misma PC) o se expone por HTTP a otras máquinas/ChatGPT.
- **`garmin_core.py`** — núcleo: wrapper de Garmin + persistencia de token.
- **`main.py`** — uso rápido por consola (resumen del día + consejo).
- **`start.bat`** — doble clic para arrancar el bot.
- **`run.py`**, **`Dockerfile`**, **`fly.toml`** — sólo si algún día lo querés en
  la nube (ver el final).

## Tools disponibles

`daily_summary` · `sleep` · `activities` · `body_battery` · `stress` · `hrv`
(`day` = `today` / `yesterday` / `YYYY-MM-DD`; `activities` acepta `limit`).

---

## Puesta en marcha (una sola vez)

### 1. Dependencias

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

### 2. Configurar `.env`

```powershell
copy .env.example .env
```

Editá `.env` y completá: `GARMIN_EMAIL`, `GARMIN_PASSWORD`, `GOOGLE_API_KEY`,
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_IDS`.

- **Bot de Telegram**: hablá con **@BotFather** → `/newbot` → copiá el token.
- **Tu ID**: hablá con **@userinfobot** → copiá el número.

### 3. Login de Garmin (resuelve MFA)

```powershell
.venv\Scripts\python -m garmin_core --login
```

Crea `garmin_tokens/`. Verificá que baja datos (que `sleep_score` no sea `null`):

```powershell
.venv\Scripts\python -m garmin_core --selftest
```

---

## Uso diario

### Bot de Telegram

Doble clic en **`start.bat`** (o `.venv\Scripts\python bot.py`). Mientras esa
ventana esté abierta, escribile al bot desde el celular: `/hoy`, `/sueno`, o
texto libre ("¿entreno hoy?"). Cerrá la ventana para apagarlo.

Para que arranque solo al prender la PC: `Win+R` → `shell:startup` → pegá un
acceso directo a `start.bat`.

### Claude Desktop (MCP por stdio — no necesita token ni servidor)

Editá `%APPDATA%\Claude\claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "garmin": {
      "command": "C:\\Users\\USUARIO\\Desktop\\garmin\\.venv\\Scripts\\python.exe",
      "args": ["C:\\Users\\USUARIO\\Desktop\\garmin\\mcp_server.py", "--stdio"]
    }
  }
}
```

Reiniciá Claude Desktop. Preguntale "¿cuántos pasos di hoy?" y usa la tool.
(Claude arranca y para el proceso solo; no hace falta `start.bat` para esto.)

### Consola

```powershell
.venv\Scripts\python main.py
.venv\Scripts\python main.py --day yesterday --no-ai
```

---

## Mantenimiento

- El token de Garmin se refresca solo (~1 año). Si el bot empieza a devolver
  errores de auth, repetí el paso 3.
- Cambiar de modelo: `MODEL_NAME` en `.env` (formato LiteLLM `proveedor/modelo`)
  + la API key correspondiente.

---

## Opcional: correrlo en la nube (PC apagada)

Si más adelante querés que ande sin la PC, están `run.py` (bot + MCP juntos),
`Dockerfile` y `fly.toml` para deploy en Fly.io con volumen persistente para el
token. Resumen: `fly launch --no-deploy` → `fly volumes create garmin_data
--size 1` → `fly secrets set ...` (incluí `MCP_AUTH_TOKEN`) → `fly deploy` →
sembrar `garmin_tokens/oauth1_token.json` y `oauth2_token.json` en `/data/
garmin_tokens/` con `fly ssh sftp`. El login con MFA se hace local; en la nube
sólo se refresca el token.
