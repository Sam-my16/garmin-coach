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
- **`panel.py`** — [panel visual](#panel-visual) con tu descanso, entrenamientos y plan.
- **`main.py`** — uso rápido por consola (resumen del día + consejo).
- **`start.bat`** — doble clic para arrancar el bot.
- **`run.py`**, **`Dockerfile`**, **`fly.toml`** — sólo si algún día lo querés en
  la nube (ver el final).

## Panel visual

Una página para ver de un vistazo el descanso, los entrenamientos y el plan.
Las capturas usan un **atleta ficticio**: ningún dato corresponde a una persona real.

![Inicio del panel: descanso, kilómetros de la semana, última salida, próxima carrera y carga semanal](docs/img/panel-inicio.jpg)

| Salud | Entrenamientos |
| --- | --- |
| ![Salud: sueño, HRV nocturna, puntuación de sueño y FC en reposo](docs/img/panel-salud.jpg) | ![Entrenamientos: lista de sesiones y detalle de la elegida](docs/img/panel-entrenamientos.jpg) |

| Plan | Celular |
| --- | --- |
| ![Plan: camino a la próxima carrera, sesiones de la semana y kilómetros por semana](docs/img/panel-plan.jpg) | <img src="docs/img/panel-movil.jpg" alt="Inicio del panel en una pantalla angosta" width="260"> |

Para probarlo sin cuenta de Garmin, cloná el repo y abrí `docs/index.html` en el navegador.

Con el bot activo, tu panel está en `http://localhost:8770` y se regenera cada tres
horas. También podés actualizarlo a mano y abrir `data/panel.html`:

```powershell
.venv\Scripts\python panel.py --actualizar
```

Tus datos quedan en `data/`, fuera de Git. La [guía de uso](ESTADO.md#panel-visual)
explica cómo verlo desde el teléfono.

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

La [guía de prueba y estado actual](ESTADO.md) resume la configuración de Windows,
qué probar en Telegram y cómo revisar las métricas privadas y las evaluaciones.

### Bot de Telegram

Doble clic en **`start.bat`** (o `.venv\Scripts\python bot.py`). Mientras esa
ventana esté abierta, escribile al bot desde el celular. Cerrá la ventana para apagarlo.

Podés hablarle directamente. Probá con «¿qué me toca hoy?», «¿cómo vengo de
fatiga?» o «compará mis últimas seis semanas con las anteriores». Si le decís
«quiero bajar de 40 minutos en 10 km en marzo», después podés seguir con
«¿y si apunto a 43?» para simular o «ya tengo fecha, es el 21 de marzo» para
actualizar la meta. «Arranquemos de cero» reinicia la charla y conserva los recuerdos.
Los comandos de abajo son atajos opcionales.

Si Claude agota su cupo, el bot responde en modo local a las consultas habituales
en español. Podés pedir sueño, HRV, estrés, Body Battery, resumen diario, plan,
actividades, semana, rutina de fuerza, perfil, fatiga, progreso con gráfico,
recuerdos y parciales de carrera. Por ejemplo, «¿cómo dormí?» y después «¿y ayer?».
Este modo usa reglas de lectura y los datos locales o de Garmin. Las consultas
abiertas y los cambios de registros por conversación requieren que vuelva Claude.
El bot retoma Claude con la primera pregunta posterior a la renovación indicada
por el servicio. Si falta ese dato, vuelve a probar al recibir una consulta
después de cinco minutos.

Para que arranque solo (oculto, sin ventana) cada vez que iniciás sesión, corré
una vez:

```powershell
powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1
```

La tarea `GarminBot` arranca al iniciar sesión y funciona con la pantalla bloqueada.
Windows vuelve a iniciarla cada dos minutos si el proceso se cerró. El bot reintenta
la conexión si arranca sin Internet y reinicia el servicio tras 30 segundos si falla.
Los logs quedan en `bot.log`. El archivo `data/bot.lock` evita dos instancias en Windows.

#### Preparación de carreras

- `/objetivo 10K sub-40:00 2027-03` guarda una meta por distancia. Si sabés
  el día, usá una fecha completa como `2027-03-21`. Al omitirla se conserva
  la fecha vigente.
- `/marca 5K 22:30 2026-12-01` registra el tiempo total de una carrera o test
  a fondo. Repetir distancia y día corrige la marca.
- `/carrera` muestra tu objetivo o lista las distancias si tenés varias metas.
  `/carrera 10K` consulta una distancia. `/carrera 10K 45:00` simula otro tiempo
  sin guardarlo. Podés usar 5K, 10K, 21K (media maratón) y 42K (maratón).

El bot usa la marca confirmada más reciente de los últimos 90 días y calcula
equivalencias entre distancias con Daniels-Gilbert. Las marcas antiguas quedan
como historial. Los parciales simulan un inicio controlado y un cierre progresivo
en llano. Para metas estrictas como `sub-40:00` se reserva aproximadamente un
segundo por kilómetro. Los datos se guardan por usuario en `/memoria` y se pueden
quitar con `/olvidar`.

#### Fatiga bajo pedido

`/fatiga` funciona sin Claude. Compara los últimos 7 días, incluido hoy, con los
83 previos. Si Garmin falla, muestra la fecha de la copia local. La carga suma
todas las actividades de los últimos 7, 28 y 90 días y aporta contexto.

Los umbrales son criterios orientativos del bot. Para señalar posible fatiga
tienen que coincidir al menos dos grupos de los siguientes cuatro.

- **Cardíaco.** HRV por debajo del cuartil inferior o FC de reposo por encima
  del superior en al menos cuatro noches para el mismo indicador.
- **Sueño.** Duración o puntuación por debajo del cuartil inferior en al menos
  cuatro noches. Cada indicador nocturno requiere cinco mediciones recientes y
  catorce anteriores.
- **Percepción.** Más de la mitad de las sensaciones por debajo de tu mediana
  (mínimo tres registros recientes y seis previos), o una suba mediana de al
  menos un punto de esfuerzo a ritmo similar.
- **Rendimiento.** Al menos diez segundos más por km de diferencia mediana
  a frecuencia cardíaca similar.

Las comparaciones de ritmo y esfuerzo requieren tres pares de salidas con
vueltas y temperatura disponibles, según los criterios de `/progreso`.

#### Perfil personal

`/perfil` calcula las medianas de los 90 días completos anteriores a hoy con los
datos locales. Funciona sin Claude. Los valores habituales de sueño, HRV y FC
en reposo requieren 14 noches por indicador. Para el día posterior a un esfuerzo
de 7/10 o más se necesitan tres mañanas. El volumen usa bloques completos de
siete días, incluidas las semanas sin salidas. Se comparan las medianas semanales
del esfuerzo por debajo y a partir del volumen habitual.

Las franjas de ritmo y FC requieren tres rodajes de al menos 20 minutos, con
vueltas disponibles y sin series detectadas, del tipo de running más frecuente.
Para comparar temperaturas se buscan tres pares independientes con al menos
5 °C de diferencia, FC similar (±3 lpm), distancia y ascenso por km similares.
Al analizar una salida, las referencias usan los 90 días anteriores a esa fecha,
con temperatura similar (±5 °C) y al menos tres salidas por indicador.

#### Evolución de running

`/progreso` compara los últimos 28 días, incluido hoy, con los 28 anteriores.
`/progreso 6` compara dos períodos de seis semanas (admite de 2 a 12).
El comando genera un gráfico de kilómetros por semana sin usar el modelo.
En el chat también podés preguntar «¿cómo evolucioné en las últimas cuatro semanas?».

Para comparar ritmo y frecuencia cardíaca se emparejan salidas del mismo tipo
de al menos 20 minutos, con distancia similar (hasta 20 % de diferencia),
ascenso por km similar (±3 m) y temperatura similar (±5 °C cuando está disponible).
Se separan las series detectadas mediante vueltas de trabajo y descanso.
Cada indicador requiere al menos tres pares y usa la mediana del cambio.
La comparación de ritmo admite ±3 lpm y la de FC admite ±10 s/km.
Los grupos pueden ser distintos. Los promedios de sesión son orientativos.

El historial de una cuenta se guarda en `data/training.sqlite3` (configurable con
`TRAINING_DB`). Usá un archivo distinto si cambiás de cuenta. La primera sincronización
diaria busca los 90 días anteriores y hoy. Luego actualiza desde dos días antes de la
última sincronización. Un período más largo se descarga al pedirlo.
El comando reutiliza los datos durante diez minutos y, si falla Garmin, indica
la fecha de la última copia que cubre el período solicitado.

Cada día se importan el plan guardado y el registro de fuerza, se revisa el sueño
de hoy y ayer y se completan vueltas y clima de hasta cinco salidas. También se
guardan sueño, HRV, vueltas, clima y valoraciones de esfuerzo según se consultan.

El bot importa en silencio el esfuerzo percibido y las sensaciones de Garmin.
Pedile «analizá mi última salida» para revisar el plan, las vueltas, el descanso
y la última salida similar disponible. Con `/progreso` ves la mediana de esfuerzo
y el recuento de sensaciones por período, más el cambio de esfuerzo a ritmo similar.
En el chat podés preguntar cómo varían las sensaciones según el sueño, la HRV
o la carga semanal. Las noches se agrupan respecto de tu mediana en días de carrera.
El informe semanal se pide con `/semana`. El envío de los domingos es opcional
con `WEEKLY_REPORT=1`.

#### Memoria

El bot recuerda entre conversaciones tus **planes y objetivos** ("en abril
corro un 21k"), tu **progreso**, **lesiones** y **preferencias**. Contáselo
normalmente y lo guarda solo; en cada mensaje lo tiene presente (junto con la
fecha de hoy, para calcular cuánto falta). Se guarda en `bot_memory.json`
(o `BOT_MEMORY_FILE`), separado por usuario de Telegram y fuera de git.

- `/memoria` muestra lo que recuerda, numerado.
- `/olvidar <n>` borra un recuerdo (o pedíselo: "olvidate de lo del 10k").
- `/reset` borra sólo el hilo de la charla, no la memoria.

- Para pausarlo, ejecutá `Disable-ScheduledTask GarminBot` y luego `Stop-ScheduledTask GarminBot`.
- Para reanudarlo, ejecutá `Enable-ScheduledTask GarminBot` y luego `Start-ScheduledTask GarminBot`.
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
