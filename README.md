# Garmin Coach — Telegram + MCP

> **English summary.** A personal running/health coach on top of your own
> Garmin Connect data. A Telegram bot lets you chat with an LLM (Gemini by
> default, any [LiteLLM](https://github.com/BerriAI/litellm) model works) that
> calls tools to read your sleep, HRV, Body Battery, stress, daily summary and
> activities — including per-lap detail for any date — and can reply with
> matplotlib charts (e.g. "compare the pace of my 4×1 km from Nov 18 and 25").
> The same tools are exposed as an MCP server for Claude Desktop or any MCP
> client. Runs locally (Windows-friendly) or on Fly.io. Docs below are in
> Spanish; the code is small and commented.

Acceso a tus datos de Garmin Connect mientras tu PC está encendida:

- **`bot.py`** — bot de Telegram. Le escribís y un LLM (Gemini por defecto)
  responde consultando tus datos reales de Garmin.
- **`mcp_server.py`** — servidor MCP: se conecta a Claude Desktop (por stdio, en
  la misma PC) o se expone por HTTP a otras máquinas/ChatGPT.
- **`garmin_core.py`** — núcleo: wrapper de Garmin + persistencia de token.
- **`charts.py`** — gráficos PNG (matplotlib) que el bot manda por Telegram.
- **`main.py`** — uso rápido por consola (resumen del día + consejo).
- **`start.bat`** — doble clic para arrancar el bot.
- **`run.py`**, **`Dockerfile`**, **`fly.toml`** — sólo si algún día lo querés en
  la nube (ver el final).

## Tools disponibles

`daily_summary` · `sleep` · `activities` · `activity_detail` · `body_battery` ·
`stress` · `hrv` (`day` = `today` / `yesterday` / `YYYY-MM-DD`; `activities`
acepta `limit`; `activity_detail` trae las actividades de una fecha con todas
sus vueltas y acepta `sport`, p. ej. `running`).

El bot además tiene `make_chart`: le pedís un gráfico ("graficame el ritmo de
las 20 cuestas del 18/11 contra el 25/11") y te lo manda como imagen.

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

Para que arranque solo (oculto, sin ventana) cada vez que iniciás sesión, corré
una vez:

```powershell
powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1
```

Eso registra la tarea programada `GarminBot`. Si el bot se cae (p. ej. sin red
al prender la PC) se relanza solo a los 30 s. Los logs quedan en `bot.log`.
No abras `start.bat` a la vez: dos instancias chocan en Telegram.

#### Memoria

El bot recuerda entre conversaciones tus **planes y objetivos** ("en abril
corro un 21k"), tu **progreso**, **lesiones** y **preferencias**. Contáselo
normalmente y lo guarda solo; en cada mensaje lo tiene presente (junto con la
fecha de hoy, para calcular cuánto falta). Se guarda en `bot_memory.json`
(o `BOT_MEMORY_FILE`), separado por usuario de Telegram y fuera de git.

- `/memoria` muestra lo que recuerda, numerado.
- `/olvidar <n>` borra un recuerdo (o pedíselo: "olvidate de lo del 10k").
- `/reset` borra sólo el hilo de la charla, no la memoria.

- Parar ahora: `Stop-ScheduledTask GarminBot` (y cerrar `pythonw.exe` si sigue)
- Arrancar ahora: `Start-ScheduledTask GarminBot`
- Quitar el autoarranque: `Unregister-ScheduledTask GarminBot -Confirm:$false`

### Claude Desktop (MCP por stdio — no necesita token ni servidor)

Editá `%APPDATA%\Claude\claude_desktop_config.json` (reemplazá
`C:\\ruta\\a\\garmin` por la carpeta donde clonaste el repo):

```json
{
  "mcpServers": {
    "garmin": {
      "command": "C:\\ruta\\a\\garmin\\.venv\\Scripts\\python.exe",
      "args": ["C:\\ruta\\a\\garmin\\mcp_server.py", "--stdio"]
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

### Usar tu cuenta de Claude (sin API key)

Si tenés Claude Pro/Max, el bot puede usar tu suscripción en vez de una API key
(consume de tus límites de uso de Claude, no se cobra aparte):

1. Instalá Claude Code y hacé login una vez: corré `claude` en una terminal y
   elegí tu cuenta de Claude (si ya usás Claude Code, ya está).
2. En `.env`: `MODEL_NAME=claude-code` (o `claude-code/sonnet`,
   `claude-code/opus`, `claude-code/haiku`). No hace falta `ANTHROPIC_API_KEY`;
   si está, el bot la ignora en este modo.
3. Reiniciá el bot.

Va por el [Claude Agent SDK](https://pypi.org/project/claude-agent-sdk/)
(`claude_backend.py`): el agente sólo tiene las tools de Garmin y `make_chart`;
las de Claude Code (terminal, archivos, web) quedan deshabilitadas. `/reset`
arranca una conversación nueva (la memoria se mantiene). Es para uso personal con tu propia cuenta.

#### Strava (y otros conectores de claude.ai)

En este modo el bot también puede leer tu Strava si lo tenés conectado en
claude.ai (Configuración → Conectores → Strava). No hace falta ninguna key:
usa el conector de tu cuenta, de sólo lectura. Podés preguntarle por
actividades, segmentos, mejores marcas, equipo o clubes de Strava.

`CLAUDE_CONNECTORS` en `.env` elige qué conectores ve el bot (default:
`Strava`; varios separados por coma, con el nombre tal como aparece en
claude.ai). Los demás conectores de tu cuenta (Gmail, Drive, ...) quedan
ocultos para el bot sin tocar tu configuración de Claude Code. Con Gemini u
otro `MODEL_NAME` vía LiteLLM, Strava no está disponible.

---

## Opcional: correrlo en la nube (PC apagada)

Si más adelante querés que ande sin la PC, están `run.py` (bot + MCP juntos),
`Dockerfile` y `fly.toml` para deploy en Fly.io con volumen persistente para el
token. Resumen: `fly launch --no-deploy` → `fly volumes create garmin_data
--size 1` → `fly secrets set ...` (incluí `MCP_AUTH_TOKEN`) → `fly deploy` →
sembrar `garmin_tokens/garmin_tokens.json` en `/data/garmin_tokens/` con
`fly ssh sftp`. El login con MFA se hace local; en la nube
sólo se refresca el token.

---

## Créditos y aviso

- El acceso a Garmin Connect usa
  [python-garminconnect](https://github.com/cyberjunky/python-garminconnect)
  (MIT), de Ron Klinkien.
- **No es un proyecto oficial de Garmin** ni está afiliado a Garmin. Usa la API
  no oficial de Garmin Connect, que puede cambiar o limitar el acceso sin
  aviso. Usalo sólo con tu propia cuenta.

## Licencia

[MIT](LICENSE).
