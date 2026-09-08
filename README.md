# Garmin Coach — Telegram + MCP

Acceso on-demand a tus datos de Garmin Connect, con la PC apagada:

- **`bot.py`** — bot de Telegram. Le escribís y un LLM (Gemini por defecto)
  responde consultando tus datos reales de Garmin vía function-calling.
- **`mcp_server.py`** — servidor MCP remoto (HTTP) para conectar tus datos a
  Claude (custom connector), ChatGPT (developer mode), etc.
- **`garmin_core.py`** — núcleo compartido: wrapper de Garmin + persistencia de token.
- **`main.py`** — uso local rápido por consola (resumen del día + consejo).
- **`run.py`** — arranca bot + MCP juntos en un proceso (lo que corre en el host).

## Componentes de datos (tools)

`daily_summary` · `sleep` · `activities` · `body_battery` · `stress` · `hrv`
(todas aceptan `day` = `today` / `yesterday` / `YYYY-MM-DD`; `activities` acepta `limit`).

## Puesta en marcha

### 1. Entorno local

```bash
python -m venv .venv && .venv\Scripts\activate    # o usar el conda env garmin_env
pip install -r requirements.txt
copy .env.example .env                            # y completar valores
```

En `.env` como mínimo: `GARMIN_EMAIL`, `GARMIN_PASSWORD`, `GOOGLE_API_KEY`.

### 2. Login inicial de Garmin (una vez, local — resuelve MFA)

```bash
python -m garmin_core --login
```

Crea la carpeta `garmin_tokens/`. Verificá que baja datos:

```bash
python -m garmin_core --selftest
```

(Confirmá que `sleep_score` **no** es `null`.)

### 3. Bot de Telegram

1. Hablale a **@BotFather** → `/newbot` → copiá el token a `TELEGRAM_BOT_TOKEN`.
2. Hablale a **@userinfobot** → copiá tu ID numérico a `TELEGRAM_ALLOWED_IDS`.
3. `python bot.py` y escribile al bot: `/hoy`, o "¿cómo dormí anoche?".

### 4. Servidor MCP (local)

```bash
set MCP_AUTH_TOKEN=una-cadena-larga
python mcp_server.py            # http://localhost:8000/mcp
python mcp_server.py --stdio    # para el MCP Inspector
```

## Deploy en Fly.io (host siempre encendido)

Requisito: [flyctl](https://fly.io/docs/flyctl/install/) y `fly auth login`.

```bash
fly launch --no-deploy                                   # ajustá app/region; ya hay fly.toml
fly volumes create garmin_data --size 1 --region gru     # misma region que primary_region

fly secrets set \
  GARMIN_EMAIL=... GARMIN_PASSWORD=... \
  GOOGLE_API_KEY=... \
  TELEGRAM_BOT_TOKEN=... TELEGRAM_ALLOWED_IDS=123456789 \
  MCP_AUTH_TOKEN=una-cadena-larga

fly deploy
```

### Sembrar el token de Garmin en el volumen

El login con MFA **no** se hace en el host. Copiá el `garmin_tokens/` local:

```bash
fly ssh console -C "mkdir -p /data/garmin_tokens"
fly ssh sftp shell
  put garmin_tokens/oauth1_token.json /data/garmin_tokens/oauth1_token.json
  put garmin_tokens/oauth2_token.json /data/garmin_tokens/oauth2_token.json
  exit
fly apps restart garmin-coach
```

`fly logs` no debería mostrar `GarminAuthError`. Escribile al bot desde el
celular con la PC apagada.

### Conectar a Claude

Settings → Connectors → *Add custom connector* →
`https://garmin-coach.fly.dev/mcp`, header `Authorization: Bearer <MCP_AUTH_TOKEN>`.

## Notas

- **Auth de Garmin desde datacenter**: el host nunca hace login completo, sólo
  refresca el token sembrado (el refresh dura ~1 año). Si se rompe, repetí el
  paso 2 local y volvé a sembrar. Fallback: correr `run.py` en una Raspberry Pi.
- La app de Gemini todavía no toma servidores MCP arbitrarios; ese caso lo cubre
  el bot de Telegram (que ya usa Gemini).
- Cambiar de modelo: `MODEL_NAME` (formato LiteLLM `proveedor/modelo`) + la API
  key correspondiente.
