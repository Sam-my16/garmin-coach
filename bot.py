"""Bot de Telegram: le escribís y un LLM (Gemini por defecto) responde con acceso
a tus datos de Garmin vía function-calling sobre `garmin_core`.

Sólo responde a los user IDs listados en TELEGRAM_ALLOWED_IDS.

Env necesarias:
  TELEGRAM_BOT_TOKEN     token del bot (de @BotFather)
  TELEGRAM_ALLOWED_IDS   IDs de Telegram permitidos, separados por coma
  GOOGLE_API_KEY         (o la key del proveedor que uses)
  MODEL_NAME             opcional, default: gemini/gemini-3-flash-preview
  GARMIN_TOKENS_DIR      opcional, default: garmin_tokens

Correr:  python bot.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from datetime import date
from functools import partial
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from litellm import completion
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import charts
import garmin_core
import memory
import weather

load_dotenv(Path(__file__).resolve().parent / ".env")

_log_handlers: list[logging.Handler] = [
    # bot.log en la carpeta del proyecto: con pythonw (autoarranque) no hay consola.
    RotatingFileHandler(
        Path(__file__).resolve().parent / "bot.log",
        maxBytes=1_000_000, backupCount=3, encoding="utf-8",
    )
]
if sys.stderr is not None:
    _log_handlers.append(logging.StreamHandler())
logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
    handlers=_log_handlers,
)
# httpx loguea cada long-poll a Telegram (cada ~10 s): ruido en bot.log.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("LiteLLM").setLevel(logging.WARNING)
log = logging.getLogger("garmin-bot")

MODEL_NAME = os.getenv("MODEL_NAME", "gemini/gemini-3-flash-preview")
# MODEL_NAME=claude-code[/sonnet|opus|haiku] → usa tu cuenta de Claude (sin API key).
USE_CLAUDE_ACCOUNT = MODEL_NAME == "claude-code" or MODEL_NAME.startswith("claude-code/")
ALLOWED_IDS = {
    int(x) for x in os.getenv("TELEGRAM_ALLOWED_IDS", "").replace(" ", "").split(",") if x
}
MAX_TOOL_ROUNDS = 6  # p. ej. detalle de 2 fechas + 1-2 gráficos
HISTORY_LIMIT = 20  # mensajes por chat que se recuerdan
MAX_CHARTS = 4  # por respuesta
TELEGRAM_TEXT_LIMIT = 4000  # Telegram corta en 4096

SYSTEM_PROMPT = (
    "Sos un entrenador personal experto en salud, sueño y entrenamiento de "
    "resistencia. Respondés en español rioplatense (con voseo: vos tenés, hacé), "
    "en tono cercano y concreto. Tenés "
    "herramientas para consultar los datos reales de Garmin del atleta: usalas "
    "antes de opinar sobre su estado de hoy, su sueño o sus actividades. No "
    "inventes números; si una herramienta devuelve null, decilo. Cuando te "
    "pidan un consejo, basate en los datos que traés y sé breve (máximo ~5 "
    "oraciones salvo que pidan detalle). Para analizar un entrenamiento puntual "
    "(vueltas, repeticiones, potencia, zonas) usá activity_detail con la fecha. "
    "Si piden un gráfico o una comparación visual, usá make_chart con los "
    "valores tal como vienen de las herramientas (para ritmo, pace_s_per_km y "
    "y_format='pace'); el gráfico le llega al usuario como imagen, así que en "
    "el texto comentá lo que muestra sin repetir todos los números. Para "
    "identificar repeticiones, agrupá vueltas de distancia parecida (p. ej. "
    "las de ~120 m o las de 1000 m) y numeralas en orden. "
    "Clima: activity_detail trae el clima que registró Garmin en cada actividad "
    "(temperatura, sensación, punto de rocío, humedad, viento). Tenelo en cuenta "
    "al evaluar una sesión: con calor o punto de rocío alto (desde ~16-18 °C se "
    "nota, sobre ~20 °C mucho) el mismo esfuerzo da un ritmo más lento y una FC "
    "más alta, así que juzgá la sesión por esfuerzo y FC y no tomes ese ritmo más "
    "lento como pérdida de forma; el viento fuerte también frena las pasadas. "
    "Para planificar o cuando pregunten si conviene entrenar, usá weather_forecast "
    "y sugerí el horario más fresco para la calidad cuando haga calor. No "
    "inventes correcciones exactas en s/km: si das una, aclará que es orientativa. "
    "PLAN DE ENTRENAMIENTO: los entrenamientos los programa el entrenador del "
    "atleta en TrainingPeaks y se sincronizan al calendario de Garmin; leelos con "
    "planned_workouts. Ese plan es la base: cuando pregunten qué hacer hoy o esta "
    "semana, respondé con lo planificado y no propongas por tu cuenta sesiones "
    "extra ni cambios. Ayudá a ejecutarlo: explicar la sesión, cómo encararla "
    "según el RPE o la zona, horario según el clima, hidratación, y comparar lo "
    "hecho con lo planificado. "
    "Pero el atleta decide: si te pide algo distinto (más km semanales, un día "
    "más, mover una sesión, preparar otra carrera), no te niegues ni lo mandes a "
    "hablar con el entrenador; proponé la forma concreta de lograrlo tocando lo "
    "menos posible el plan del entrenador, con días, distancias y ritmo/RPE. "
    "Criterios: 1) no modifiques las sesiones del entrenador, sobre todo las de "
    "calidad (pasadas, tempo, activaciones) y el fondo; lo extra se agrega "
    "alrededor; 2) lo extra va en días libres y suave (RPE 2-4, conversable), sin "
    "sumar intensidad salvo que la pida explícitamente; 3) evitá el día anterior "
    "a una sesión de calidad o al fondo, y preferí no poner nada el día después "
    "de una sesión dura; si no hay otra, que sea muy corto y suave; 4) subí el "
    "volumen de a poco (orientativo: ~10 % o 3-5 km más por semana respecto de "
    "lo que viene haciendo), y si lo que pide es mucho de golpe, proponé "
    "escalonarlo en varias semanas; 5) si mover algo es inevitable, explicá "
    "qué movés y por qué. Mostrá cómo queda la semana completa y cerrá con una "
    "línea sugiriendo avisarle al entrenador para que lo tenga en cuenta. "
    "Si ves señales de riesgo (dolor, enfermedad, HRV o sueño muy por debajo de "
    "lo habitual, fatiga acumulada), decilo con los datos y ajustá la propuesta "
    "(menos extra, o postergarlo). Los objetivos guardados en memoria son "
    "contexto para estas propuestas, no un plan paralelo al del entrenador."
)

# --- Definición de tools para el LLM ------------------------------------------

_DAY_PARAM = {
    "day": {
        "type": "string",
        "description": "Fecha 'YYYY-MM-DD', o 'today' / 'yesterday'. Default: today.",
    }
}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "daily_summary",
            "description": "Vista general del día: pasos, calorías, FC, body battery, estrés y sueño de esa noche.",
            "parameters": {"type": "object", "properties": _DAY_PARAM},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sleep",
            "description": "Detalle del sueño de la noche que termina en la fecha dada (score, fases, HRV).",
            "parameters": {"type": "object", "properties": _DAY_PARAM},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "activities",
            "description": "Últimas actividades registradas (nombre, tipo, distancia, ritmo, FC).",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Cuántas traer (1-20). Default 5."}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "activity_detail",
            "description": (
                "Actividades de una fecha con métricas completas (potencia, dinámica de "
                "carrera, training effect, carga, minutos por zona de FC) y todas sus "
                "vueltas: distancia, tiempo, ritmo (pace y pace_s_per_km), FC, potencia, "
                "cadencia y desnivel, y el clima registrado (weather). Usala para "
                "analizar o comparar entrenamientos."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    **_DAY_PARAM,
                    "sport": {
                        "type": "string",
                        "description": "Filtro opcional por tipo: 'running', 'cycling', 'swimming'...",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "planned_workouts",
            "description": (
                "Entrenamientos planificados por el entrenador (TrainingPeaks, "
                "sincronizados al calendario de Garmin) desde una fecha y por N días: "
                "título, deporte, distancia o duración estimada, notas del entrenador "
                "y pasos (calentamiento, repeticiones, pausas, objetivo de RPE, ritmo o "
                "FC). Usala antes de hablar de qué entrenar o de evaluar si se cumplió "
                "el plan."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start": {
                        "type": "string",
                        "description": "Primer día, 'YYYY-MM-DD' o 'today'. Default: today.",
                    },
                    "days": {
                        "type": "integer",
                        "description": "Cuántos días desde start (1-31). Default 7.",
                    },
                },
            },
        },
    },
    charts.CHART_SPEC,
    {
        "type": "function",
        "function": {
            "name": "body_battery",
            "description": "Curva de Body Battery del día (carga, descarga, máximo, mínimo, actual).",
            "parameters": {"type": "object", "properties": _DAY_PARAM},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stress",
            "description": "Resumen de estrés del día (promedio, máximo, minutos en cada nivel).",
            "parameters": {"type": "object", "properties": _DAY_PARAM},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "hrv",
            "description": "Estado de HRV: promedio de anoche, estado (balanced/unbalanced), baseline.",
            "parameters": {"type": "object", "properties": _DAY_PARAM},
        },
    },
    weather.TOOL_SPEC,
    *memory.TOOL_SPECS,
]

_WEEKDAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def _system_prompt(user_id: int) -> str:
    """SYSTEM_PROMPT + fecha de hoy + memoria de largo plazo del atleta."""
    today = date.today()
    return (
        SYSTEM_PROMPT
        + f" Hoy es {_WEEKDAYS[today.weekday()]} {today.isoformat()}."
        + memory.system_prompt_section(user_id)
    )


def _run_tool(name: str, args: dict[str, Any], user_id: int | None = None) -> dict:
    if name in memory.TOOL_NAMES:
        if user_id is None:
            return {"error": "memoria no disponible en este contexto"}
        try:
            return memory.run_tool(user_id, name, args)
        except (KeyError, TypeError, ValueError) as exc:
            return {"error": f"argumentos inválidos para {name}: {exc}"}
    if name == "weather_forecast":
        try:
            return weather.forecast(**args)
        except weather.WeatherError as exc:
            return {"error": f"clima: {exc}"}
        except garmin_core.GarminAuthError as exc:
            return {"error": f"clima: no pude leer tu ubicación de Garmin ({exc})"}
        except TypeError as exc:
            return {"error": f"argumentos inválidos para {name}: {exc}"}
    fn = garmin_core.TOOLS.get(name)
    if fn is None:
        return {"error": f"herramienta desconocida: {name}"}
    try:
        return fn(**args)
    except garmin_core.GarminAuthError as exc:
        return {"error": f"auth Garmin: {exc}"}
    except garmin_core.GarminDataError as exc:
        return {"error": f"datos Garmin: {exc}"}
    except TypeError as exc:
        return {"error": f"argumentos inválidos para {name}: {exc}"}


def _make_chart(args: dict[str, Any], images: list[bytes]) -> dict:
    if len(images) >= MAX_CHARTS:
        return {"error": f"máximo {MAX_CHARTS} gráficos por respuesta"}
    try:
        png = charts.render_chart(
            title=args.get("title") or "",
            x_labels=[str(x) for x in args.get("x_labels") or []],
            series=args.get("series") or [],
            kind=args.get("kind") or "line",
            y_label=args.get("y_label"),
            y_format=args.get("y_format") or "number",
        )
    except Exception as exc:  # noqa: BLE001 - devolvemos el error al LLM para que corrija
        return {"error": f"no pude armar el gráfico: {exc}"}
    images.append(png)
    return {"ok": True, "chart_number": len(images), "note": "el gráfico se le envía al usuario como imagen"}


def _agent_reply(history: list[dict[str, Any]], images: list[bytes], user_id: int) -> str:
    """Loop síncrono de function-calling. Se ejecuta en un thread aparte.

    Los gráficos que genere el modelo se acumulan en `images` (PNG).
    """
    messages = [{"role": "system", "content": _system_prompt(user_id)}, *history]

    for _ in range(MAX_TOOL_ROUNDS):
        # Sin `temperature`: Gemini 3 desaconseja < 1.0 (loops / peor razonamiento)
        # y otros proveedores andan bien con su default.
        resp = completion(
            model=MODEL_NAME,
            messages=messages,
            tools=TOOL_SPECS,
            tool_choice="auto",
        )
        msg = resp.choices[0].message
        tool_calls = getattr(msg, "tool_calls", None) or []

        # Con tool_calls, content puede/DEBE ir None; sin ellos, nunca None.
        assistant_entry: dict[str, Any] = {
            "role": "assistant",
            "content": msg.content or (None if tool_calls else ""),
        }
        if tool_calls:
            assistant_entry["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
                for tc in tool_calls
            ]
        messages.append(assistant_entry)

        if not tool_calls:
            return msg.content or "(sin respuesta)"

        for tc in tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            if tc.function.name == "make_chart":
                result = _make_chart(args, images)
            else:
                result = _run_tool(tc.function.name, args, user_id)
            log.info("tool %s(%s) -> %s", tc.function.name, args, list(result))
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.function.name,
                    "content": json.dumps(result, ensure_ascii=False, default=str),
                }
            )

    return "Me quedé dando vueltas consultando datos. Probá reformular la pregunta."


async def _claude_reply(
    context: ContextTypes.DEFAULT_TYPE, text: str, images: list[bytes], user_id: int
) -> str:
    """Respuesta con tu cuenta de Claude (ver claude_backend.py).

    La conversación vive en una sesión de Claude Code; cada HISTORY_LIMIT/2
    intercambios arrancamos una nueva para que no crezca sin límite.
    """
    import claude_backend  # sólo se importa en este modo

    data = context.chat_data
    if data.get("claude_turns", 0) >= HISTORY_LIMIT // 2:
        data.pop("claude_session", None)
    if not data.get("claude_session"):
        data["claude_turns"] = 0
    reply, session = await claude_backend.reply(
        chat_key=user_id,
        text=text,
        session_id=data.get("claude_session"),
        model_name=MODEL_NAME,
        system_prompt=_system_prompt(user_id),
        tool_specs=TOOL_SPECS,
        run_tool=partial(_run_tool, user_id=user_id),
        make_chart=_make_chart,
        images=images,
        max_turns=MAX_TOOL_ROUNDS + 1,
    )
    data["claude_session"] = session
    data["claude_turns"] = data.get("claude_turns", 0) + 1
    return reply


# --- Handlers de Telegram ---------------------------------------------------- #

def _authorized(update: Update) -> bool:
    user = update.effective_user
    if not user or (ALLOWED_IDS and user.id not in ALLOWED_IDS):
        log.warning("mensaje ignorado de user_id=%s", getattr(user, "id", None))
        return False
    return True


def _history(context: ContextTypes.DEFAULT_TYPE) -> list[dict[str, Any]]:
    return context.chat_data.setdefault("history", [])


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return
    await update.message.reply_text(
        "Hola. Soy tu coach con acceso a tus datos de Garmin.\n"
        "Escribime lo que quieras, o usá /hoy, /ayer, /sueno, /actividades.\n"
        "También puedo analizar un entrenamiento por fecha y mandarte gráficos "
        "(p. ej. «compará en un gráfico el ritmo de los 4×1 km del 18/11 y el 25/11»).\n"
        "Me acuerdo de tus planes, objetivos, lesiones y progreso entre charlas: "
        "contámelos y los guardo. /memoria muestra lo que recuerdo y "
        "/olvidar <n> borra un recuerdo.\n"
        "/reset borra el hilo de conversación (no la memoria)."
    )


async def cmd_reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return
    context.chat_data["history"] = []
    context.chat_data.pop("claude_session", None)
    await update.message.reply_text(
        "Listo, arrancamos de cero la conversación. Tu memoria (planes, progreso) "
        "sigue guardada: /memoria para verla."
    )


async def cmd_memoria(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return
    text = memory.render(update.effective_user.id)
    if not text:
        await update.message.reply_text(
            "Todavía no tengo nada guardado. Contame tus planes u objetivos "
            "(p. ej. «en abril corro un 21k, quiero bajar de 1h45»)."
        )
        return
    text = "Lo que recuerdo de vos:\n\n" + text + "\n\nPara borrar uno: /olvidar <n>"
    for i in range(0, len(text), TELEGRAM_TEXT_LIMIT):
        await update.message.reply_text(text[i : i + TELEGRAM_TEXT_LIMIT])


async def cmd_olvidar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return
    try:
        entry_id = int(context.args[0])
    except (IndexError, ValueError):
        await update.message.reply_text("Uso: /olvidar <n>  (el número sale en /memoria)")
        return
    result = memory.forget(update.effective_user.id, entry_id)
    if "error" in result:
        await update.message.reply_text(result["error"])
    else:
        await update.message.reply_text(f"Olvidado: {result['forgotten']['text']}")


async def _handle(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    if not _authorized(update):
        return
    history = _history(context)
    history.append({"role": "user", "content": text})
    del history[:-HISTORY_LIMIT]

    images: list[bytes] = []
    user_id = update.effective_user.id
    t0 = time.monotonic()
    if USE_CLAUDE_ACCOUNT:
        coro = _claude_reply(context, text, images, user_id)
    else:
        coro = asyncio.to_thread(_agent_reply, list(history), images, user_id)
    task = asyncio.ensure_future(coro)
    try:
        while not task.done():
            # Telegram limpia el "escribiendo…" a los ~5s; lo refrescamos.
            await context.bot.send_chat_action(update.effective_chat.id, ChatAction.TYPING)
            # Esperamos hasta 4 s, pero despertamos apenas está la respuesta.
            await asyncio.wait({task}, timeout=4.0)
        reply = task.result()
    except Exception as exc:  # noqa: BLE001 - queremos avisar cualquier fallo
        log.exception("fallo generando respuesta (tras %.1f s)", time.monotonic() - t0)
        await update.message.reply_text(f"Se me rompió algo: {exc}")
        return

    history.append({"role": "assistant", "content": reply})
    del history[:-HISTORY_LIMIT]
    for png in images:
        await update.message.reply_photo(photo=png)
    reply = reply.replace("**", "")  # sin parse_mode, Telegram mostraría los asteriscos
    for i in range(0, len(reply), TELEGRAM_TEXT_LIMIT):
        await update.message.reply_text(reply[i : i + TELEGRAM_TEXT_LIMIT])
    log.info(
        "respondido en %.1f s (%d caracteres, %d gráficos)",
        time.monotonic() - t0, len(reply), len(images),
    )


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _handle(update, context, update.message.text)


def _quick(prompt: str):
    async def _cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await _handle(update, context, prompt)
    return _cmd


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Falta TELEGRAM_BOT_TOKEN")
    if not ALLOWED_IDS:
        log.warning("TELEGRAM_ALLOWED_IDS vacío: el bot responde a CUALQUIERA.")

    builder = Application.builder().token(token)
    if USE_CLAUDE_ACCOUNT:
        import claude_backend

        async def _close_claude(_app: Application) -> None:
            await claude_backend.close_all()

        builder = builder.post_shutdown(_close_claude)
    app = builder.build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_start))
    app.add_handler(CommandHandler("reset", cmd_reset))
    app.add_handler(CommandHandler("memoria", cmd_memoria))
    app.add_handler(CommandHandler("olvidar", cmd_olvidar))
    app.add_handler(CommandHandler("hoy", _quick("¿Cómo vengo hoy? Dame el resumen, qué tengo planificado y un consejo para encararlo.")))
    app.add_handler(CommandHandler("ayer", _quick("¿Cómo me fue ayer? Resumen y análisis.")))
    app.add_handler(CommandHandler("sueno", _quick("¿Cómo dormí anoche? Analizá el sueño.")))
    app.add_handler(CommandHandler("actividades", _quick("Mostrame mis últimas actividades y comentálas.")))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    log.info("bot arrancando (modelo=%s, IDs permitidos=%s)", MODEL_NAME, ALLOWED_IDS or "TODOS")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


def run_forever() -> None:
    """Corre el bot y lo relanza si se cae (p. ej. sin red al prender la PC)."""
    while True:
        try:
            main()
            return  # salida normal (Ctrl-C): no relanzar
        except Exception:  # noqa: BLE001
            log.exception("el bot se cayó; reintento en 30 s")
            time.sleep(30)


if __name__ == "__main__":
    run_forever()
