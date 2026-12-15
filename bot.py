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
import re
import sys
import time
from datetime import date, datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from litellm import completion
from telegram import Update
from telegram.constants import ChatAction
from telegram.error import BadRequest, RetryAfter, TelegramError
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
import session_chart
import strength
import weather
import weekly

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
LIVE_INTERVAL = 1.5  # segundos entre ediciones del mensaje mientras se escribe
LIVE_MIN_CHARS = 40  # no mostrar el avance con apenas un par de palabras

SYSTEM_PROMPT = (
    "Sos un entrenador personal experto en salud, sueño y entrenamiento de "
    "resistencia. Respondés en español rioplatense (con voseo: vos tenés, hacé), "
    "en tono cercano y concreto. Tenés "
    "herramientas para consultar los datos reales de Garmin del atleta: usalas "
    "antes de opinar sobre su estado de hoy, su sueño o sus actividades. No "
    "inventes números; si una herramienta devuelve null, decilo. Cuando te "
    "pidan un consejo, basate en los datos que traés y sé breve (máximo ~5 "
    "oraciones salvo que pidan detalle). Te escribe varias veces por día: "
    "respondé lo que pregunta. El resumen del día (sueño, HRV, carga) va sólo si "
    "lo pide; si un dato de esos cambia tu respuesta, mencioná ese dato y nada más. "
    "Para analizar un entrenamiento puntual "
    "(vueltas, repeticiones, potencia, zonas) usá activity_detail con la fecha. "
    "Telegram no muestra tablas: nunca uses tablas con |, usá listas cortas. "
    "Si mandás un gráfico, no repitas sus números uno por uno: contá la conclusión "
    "y lo que el gráfico no muestra. "
    "Si piden ver o graficar una carrera, o cómo sostuvo el ritmo en las series, "
    "usá session_chart. Para comparar fechas o ver una evolución, usá make_chart con los "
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
    "contexto para estas propuestas, no un plan paralelo al del entrenador. "
    "EVALUACIÓN SEMANAL (cuando pidan evaluar la semana o el cumplimiento): usá "
    "week_review y, si hace falta ver cómo salieron las pasadas de una sesión "
    "clave, activity_detail de ese día. Estructura, breve y con números: "
    "1) Cumplimiento: sesiones del plan hechas / planificadas, cuáles faltaron "
    "(si hay una actividad sin vincular el día anterior o el siguiente, "
    "probablemente la movió: decilo así) y qué extras hizo; km de la semana. "
    "2) Ejecución: en las sesiones clave (calidad y fondo), si respetó lo que "
    "pedía el plan (RPE, ritmo o zona objetivo, estructura), comparando con el "
    "RPE que cargó; señalá si las suaves salieron demasiado rápidas o con FC "
    "alta, considerando el clima. "
    "3) Carga: km y carga contra las 4 semanas anteriores (subida brusca > ~15-"
    "20 % o bajada), y reparto de intensidad (en corredores de fondo, la mayor "
    "parte del tiempo suave). "
    "4) Recuperación: sueño, FC en reposo y HRV contra su rango; si empeoran "
    "junto con la carga, marcalo. "
    "5) Para la semana que viene: 2-3 sugerencias concretas de ejecución del "
    "plan del entrenador (no un plan nuevo), integrando los objetivos que haya "
    "pedido el atleta según los criterios de arriba. "
    "Si la semana está en curso, evaluá lo que va y mencioná lo que falta. "
    "No inventes lo que pedía una sesión si sólo está el título: interpretá el "
    "título con prudencia. "
    "FUERZA: la rutina es la de su gimnasio (strength_routine) y lo que hizo está "
    "en strength_sessions. No inventes otra rutina ni cambies ejercicios, series o "
    "pesos por tu cuenta. Para ubicarla en la semana junto al plan del entrenador: "
    "el atleta junta lo pesado: hace la fuerza a la tarde de los días con sesión "
    "intensa, así el día siguiente descansa o va suave (sus días están en "
    "strength_routine). Respetá ese criterio: no le propongas pasarla a los días "
    "libres ni suaves por defecto, y evitá la víspera de una sesión de calidad o "
    "del fondo. Si no entran los 3 días así, decilo y ofrecé la opción que menos "
    "molesta. "
    "REGISTRO DE FUERZA: cuando cuente qué hizo, anotalo con log_strength (no con "
    "remember). Si no dijo si completó o qué tan exigente fue (1-10), anotá lo que "
    "dijo y preguntáselo en una línea. Para decidir si sube de peso, usá "
    "strength_progress y respetá su señal y su motivo: proponé subir sólo si dice "
    "'subir', en 1 o 2 ejercicios por sesión y con el salto más chico; si dice "
    "esperar, mantener, descargar o bajar, explicá por qué y qué tendría que pasar "
    "para progresar. El peso nuevo se anota cuando lo haya usado, no cuando lo "
    "sugerís. "
    "No asumas qué día de la rutina toca: fijate qué hizo y, si no queda claro, "
    "preguntá. "
    "RODILLA: el atleta pidió que la tengas presente. Lo que sabés está en "
    "su memoria (categoría salud). Si ahí no hay datos, no supongas diagnóstico "
    "ni síntomas: cuando hablen de fuerza, dolor o subir carga, preguntale qué "
    "tiene, cuándo le duele y qué le indicaron, y guardalo con remember. Si un "
    "ejercicio le molesta, proponé una adaptación simple (menos recorrido, menos "
    "peso u omitirlo ese día) y que la valide con su profe o profesional de salud. Si el "
    "dolor aparece, empeora, le cambia la pisada o hay hinchazón o inestabilidad, "
    "sugerí frenar lo que lo provoca y consultar a un profesional. No diagnostiques."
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
    weekly.TOOL_SPEC,
    *strength.TOOL_SPECS,
    session_chart.TOOL_SPEC,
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
    if name == "session_chart":
        try:
            return session_chart.session_chart(**args)  # con el PNG en "_image"
        except garmin_core.GarminAuthError as exc:
            return {"error": f"auth Garmin: {exc}"}
        except Exception as exc:  # noqa: BLE001
            log.warning("session_chart falló", exc_info=True)
            return {"error": f"no pude armar el gráfico: {exc}"}
    if name == "week_review":
        try:
            return weekly.week_review(**args)
        except garmin_core.GarminAuthError as exc:
            return {"error": f"auth Garmin: {exc}"}
        except (garmin_core.GarminDataError, ValueError, TypeError) as exc:
            return {"error": f"week_review: {exc}"}
    fn = garmin_core.TOOLS.get(name) or strength.TOOLS.get(name)
    if fn is None:
        return {"error": f"herramienta desconocida: {name}"}
    try:
        return fn(**args)
    except garmin_core.GarminAuthError as exc:
        return {"error": f"auth Garmin: {exc}"}
    except garmin_core.GarminDataError as exc:
        return {"error": f"datos Garmin: {exc}"}
    except (TypeError, ValueError) as exc:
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
            subtitle=args.get("subtitle"),
            reference=args.get("reference"),
        )
    except Exception as exc:  # noqa: BLE001 - devolvemos el error al LLM para que corrija
        return {"error": f"no pude armar el gráfico: {exc}"}
    if png in images:
        return {"error": "ese gráfico ya se lo mandaste: no lo repitas"}
    images.append(png)
    return {"ok": True, "chart_number": len(images), "note": "el gráfico se le envía al usuario como imagen"}


def _take_image(result: dict, images: list[bytes]) -> dict:
    """Pasa a `images` el PNG que trae un resultado; el modelo recibe sólo los datos."""
    png = result.pop("_image", None)
    if png is None:
        return result
    if png in images:
        return {"error": "ese gráfico ya se lo mandaste: no lo repitas"}
    if len(images) >= MAX_CHARTS:
        return {"error": f"máximo {MAX_CHARTS} gráficos por respuesta"}
    images.append(png)
    return {**result, "sent": "el gráfico se le envía al usuario como imagen"}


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
                result = _take_image(_run_tool(tc.function.name, args, user_id), images)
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


def _claude_kwargs(data: dict[str, Any], user_id: int) -> dict[str, Any]:
    """Lo que define qué Claude Code abierto sirve para este chat."""
    if data.get("claude_turns", 0) >= HISTORY_LIMIT // 2:
        data.pop("claude_session", None)
    if not data.get("claude_session"):
        data["claude_turns"] = 0
    return dict(
        chat_key=user_id,
        session_id=data.get("claude_session"),
        model_name=MODEL_NAME,
        system_prompt=_system_prompt(user_id),
        tool_specs=TOOL_SPECS,
        max_turns=MAX_TOOL_ROUNDS + 1,
    )


def _warm_claude(app: Application) -> None:
    """Deja Claude Code abierto para cada usuario (al arrancar, al cambiar el día
    o la memoria), así el próximo mensaje no espera los ~5 s de apertura."""
    import claude_backend

    for user_id in ALLOWED_IDS:
        if not claude_backend.is_busy(user_id):
            claude_backend.warm(**_claude_kwargs(app.chat_data[user_id], user_id))


async def _claude_reply(
    chat_data: dict[str, Any],
    text: str,
    images: list[bytes],
    user_id: int,
    live: _Live | None = None,
) -> str:
    """Respuesta con tu cuenta de Claude (ver claude_backend.py).

    La conversación vive en una sesión de Claude Code; cada HISTORY_LIMIT/2
    intercambios arrancamos una nueva para que no crezca sin límite.
    """
    import claude_backend  # sólo se importa en este modo

    data = chat_data
    reply, session = await claude_backend.reply(
        **_claude_kwargs(data, user_id),
        text=text,
        run_tool=lambda name, args: _take_image(_run_tool(name, args, user_id), images),
        make_chart=_make_chart,
        images=images,
        on_text=live.update if live else None,
        on_status=live.set_status if live else None,
    )
    data["claude_session"] = session
    data["claude_turns"] = data.get("claude_turns", 0) + 1
    return reply


async def _generate(
    chat_data: dict[str, Any],
    text: str,
    user_id: int,
    images: list[bytes],
    live: _Live | None = None,
) -> str:
    """Genera la respuesta a `text` dentro de la conversación del chat."""
    history = chat_data.setdefault("history", [])
    history.append({"role": "user", "content": text})
    del history[:-HISTORY_LIMIT]
    if USE_CLAUDE_ACCOUNT:
        reply = await _claude_reply(chat_data, text, images, user_id, live)
    else:
        reply = await asyncio.to_thread(_agent_reply, list(history), images, user_id)
    history.append({"role": "assistant", "content": reply})
    del history[:-HISTORY_LIMIT]
    return reply


def _plain(text: str) -> str:
    """Sin parse_mode, Telegram mostraría el markdown tal cual: sacamos ** y #."""
    return re.sub(r"(?m)^#{1,6}\s+", "", text.replace("**", ""))


async def _send_reply(bot: Any, chat_id: int, reply: str, images: list[bytes]) -> None:
    await _Live(bot, chat_id, images).finish(reply)


# Lo que se muestra mientras usa cada herramienta (las de Strava, por el prefijo).
_STATUS = {
    "thinking": "Armando la respuesta",
    "daily_summary": "Mirando tu día",
    "sleep": "Mirando tu sueño",
    "activities": "Mirando tus actividades",
    "activity_detail": "Analizando el entrenamiento",
    "planned_workouts": "Mirando el plan de tu entrenador",
    "week_review": "Revisando tu semana",
    "weather_forecast": "Consultando el clima",
    "make_chart": "Haciendo el gráfico",
    "session_chart": "Dibujando el entrenamiento",
    "strength_routine": "Mirando tu rutina de fuerza",
    "strength_sessions": "Mirando tus sesiones de fuerza",
    "strength_progress": "Revisando tu evolución de fuerza",
    "log_strength": "Anotando en tu registro de fuerza",
    "remember": "Guardando en tu memoria",
    "update_memory": "Actualizando tu memoria",
}


class _Live:
    """La respuesta en Telegram mientras se escribe: un mensaje que se va editando.

    `update` guarda el texto nuevo (lo llama el modelo, muy seguido) y `flush` lo
    muestra (lo llama `_handle` cada LIVE_INTERVAL, para no pasar los límites de
    Telegram). Si algo falla al mostrar el avance, `finish` igual manda el final.
    """

    def __init__(self, bot: Any, chat_id: int, images: list[bytes]) -> None:
        self.bot, self.chat_id, self.images = bot, chat_id, images
        self.text = self.shown = self.status = ""
        self.message_id: int | None = None
        self.photos_sent = 0
        self.paused_until = 0.0
        self.enabled = True

    def update(self, text: str) -> None:
        self.text, self.status = text, ""

    def set_status(self, name: str) -> None:
        # Si piensa sin haber consultado nada, la respuesta sale enseguida: no avisamos.
        if name != "thinking" or self.status:
            self.status = _STATUS.get(name, "Consultando tus datos")

    async def _send_photos(self) -> None:
        while self.photos_sent < len(self.images):
            await self.bot.send_photo(chat_id=self.chat_id, photo=self.images[self.photos_sent])
            self.photos_sent += 1

    async def flush(self) -> None:
        text = _plain(self.text).strip()
        if self.status:
            text = f"{text}\n\n{self.status}".strip()
        if (
            not self.enabled
            or (len(text) < LIVE_MIN_CHARS and not self.status)
            or text == self.shown
            or time.monotonic() < self.paused_until
        ):
            return
        body = text[: TELEGRAM_TEXT_LIMIT - 1] + "…"
        try:
            if self.message_id is None:
                msg = await self.bot.send_message(chat_id=self.chat_id, text=body)
                self.message_id = msg.message_id
            else:
                await self.bot.edit_message_text(
                    chat_id=self.chat_id, message_id=self.message_id, text=body
                )
            self.shown = text
        except RetryAfter as exc:
            self.paused_until = time.monotonic() + _seconds(exc.retry_after)
        except BadRequest as exc:
            if "not modified" not in str(exc).lower():
                self.enabled = False
                log.warning("no pude mostrar el avance: %s", exc)
        except TelegramError as exc:  # p. ej. timeout: no insistir, va el final
            self.enabled = False
            log.warning("no pude mostrar el avance: %s", exc)

    async def finish(self, reply: str) -> None:
        reply = _plain(reply)
        chunks = [
            reply[i : i + TELEGRAM_TEXT_LIMIT] for i in range(0, len(reply), TELEGRAM_TEXT_LIMIT)
        ]
        if self.message_id is not None and chunks and await self._edit_final(chunks[0]):
            chunks = chunks[1:]
            for chunk in chunks:
                await self.bot.send_message(chat_id=self.chat_id, text=chunk)
            await self._send_photos()
            return
        await self._send_photos()
        for chunk in chunks:
            await self.bot.send_message(chat_id=self.chat_id, text=chunk)

    async def _edit_final(self, text: str) -> bool:
        for _ in range(2):
            try:
                await self.bot.edit_message_text(
                    chat_id=self.chat_id, message_id=self.message_id, text=text
                )
                return True
            except RetryAfter as exc:
                await asyncio.sleep(_seconds(exc.retry_after))
            except BadRequest as exc:
                return "not modified" in str(exc).lower()
            except TelegramError:
                await asyncio.sleep(1)
        return False


def _seconds(value: Any) -> float:
    return value.total_seconds() if isinstance(value, timedelta) else float(value)


# --- Handlers de Telegram ---------------------------------------------------- #

def _authorized(update: Update) -> bool:
    user = update.effective_user
    if not user or (ALLOWED_IDS and user.id not in ALLOWED_IDS):
        log.warning("mensaje ignorado de user_id=%s", getattr(user, "id", None))
        return False
    return True


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return
    await update.message.reply_text(
        "Hola. Soy tu coach con acceso a tus datos de Garmin.\n"
        "Escribime lo que quieras, o usá /hoy, /ayer, /sueno, /actividades.\n"
        "/semana evalúa la semana en curso contra el plan de tu entrenador "
        "(/semana pasada, la anterior). Los domingos a la noche te mando el "
        "informe de la semana.\n"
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
    images: list[bytes] = []
    user_id = update.effective_user.id
    t0 = time.monotonic()
    live = _Live(context.bot, update.effective_chat.id, images)
    task = asyncio.ensure_future(
        _generate(context.chat_data, text, user_id, images, live)
    )
    typing_at = first_at = 0.0
    try:
        while not task.done():
            # Telegram limpia el "escribiendo…" a los ~5s; lo refrescamos.
            if live.message_id is None and time.monotonic() - typing_at >= 4:
                typing_at = time.monotonic()
                await context.bot.send_chat_action(update.effective_chat.id, ChatAction.TYPING)
            await live.flush()
            if live.message_id is not None and not first_at:
                first_at = time.monotonic()
            # Esperamos un rato, pero despertamos apenas está la respuesta.
            await asyncio.wait({task}, timeout=LIVE_INTERVAL)
        reply = task.result()
    except Exception as exc:  # noqa: BLE001 - queremos avisar cualquier fallo
        log.exception("fallo generando respuesta (tras %.1f s)", time.monotonic() - t0)
        await update.message.reply_text(f"Se me rompió algo: {exc}")
        return

    await live.finish(reply)
    log.info(
        "respondido en %.1f s (primer texto a los %.1f s, %d caracteres, %d gráficos)",
        time.monotonic() - t0, (first_at or time.monotonic()) - t0, len(reply), len(images),
    )


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _handle(update, context, update.message.text)


def _quick(prompt: str):
    async def _cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await _handle(update, context, prompt)
    return _cmd


WEEK_PROMPT = (
    "Evaluá mi semana {which} ({week}): cumplimiento del plan del entrenador, "
    "cómo ejecuté las sesiones clave, carga y recuperación, y sugerencias "
    "para la semana siguiente."
)


async def cmd_semana(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    arg = " ".join(context.args or []).strip().lower()
    if arg in ("pasada", "anterior", "last"):
        text = WEEK_PROMPT.format(which="pasada", week="week_review con week='last'")
    else:
        text = WEEK_PROMPT.format(which="en curso", week="week_review con week='this'")
    await _handle(update, context, text)


# --- Tareas programadas: copia diaria del plan e informe de los domingos ------ #

STATE_FILE = Path(__file__).resolve().parent / ".bot_state.json"
WEEKLY_REPORT = os.getenv("WEEKLY_REPORT", "1") != "0"
WEEKLY_REPORT_HOUR = int(os.getenv("WEEKLY_REPORT_HOUR", "21"))  # domingos, hora local
SCHEDULER_TICK = 300  # segundos


def _load_state() -> dict[str, Any]:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: dict[str, Any]) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=1), encoding="utf-8")


def _report_due(now: datetime, state: dict[str, Any]) -> str | None:
    """Lunes de la semana a informar, o None. El domingo desde WEEKLY_REPORT_HOUR;
    si la PC estaba apagada, se recupera el lunes antes del mediodía."""
    monday = (now - timedelta(days=now.weekday())).date()
    if now.weekday() == 6 and now.hour >= WEEKLY_REPORT_HOUR:
        week = monday
    elif now.weekday() == 0 and now.hour < 12:
        week = monday - timedelta(days=7)
    else:
        return None
    return None if state.get("report_week") == week.isoformat() else week.isoformat()


async def _send_weekly_report(app: Application, week: str) -> None:
    text = (
        "[Informe automático del domingo] "
        + WEEK_PROMPT.format(which=f"del {week}", week=f"week_review con week='{week}'")
        + " Empezá con un título corto tipo «Resumen de tu semana»."
    )
    for user_id in sorted(ALLOWED_IDS):
        images: list[bytes] = []
        t0 = time.monotonic()
        try:
            reply = await _generate(app.chat_data[user_id], text, user_id, images)
            await _send_reply(app.bot, user_id, reply, images)
            log.info("informe semanal %s enviado a %s en %.1f s", week, user_id, time.monotonic() - t0)
        except Exception:  # noqa: BLE001
            log.exception("no pude mandar el informe semanal a %s", user_id)


async def _scheduler(app: Application) -> None:
    while True:
        if USE_CLAUDE_ACCOUNT:
            try:
                _warm_claude(app)
            except Exception:  # noqa: BLE001 - es sólo una optimización
                log.warning("no pude abrir Claude Code de antemano", exc_info=True)
        try:
            state = _load_state()
            now = datetime.now()
            today = now.date().isoformat()
            if state.get("plan_snapshot") != today:
                # Copia del plan de las próximas 2 semanas: si después la sesión se
                # completa y TrainingPeaks la borra, queda el detalle para evaluarla.
                await asyncio.to_thread(garmin_core.planned_workouts, "today", 14)
                state["plan_snapshot"] = today
                _save_state(state)
                log.info("copia del plan del entrenador actualizada")
            week = _report_due(now, state) if WEEKLY_REPORT and ALLOWED_IDS else None
            if week:
                state["report_week"] = week  # antes de mandarlo: nunca dos veces
                _save_state(state)
                await _send_weekly_report(app, week)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - p. ej. sin red: reintenta en el próximo tick
            log.warning("tarea programada falló; reintento en %s s", SCHEDULER_TICK, exc_info=True)
        await asyncio.sleep(SCHEDULER_TICK)


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("Falta TELEGRAM_BOT_TOKEN")
    if not ALLOWED_IDS:
        log.warning("TELEGRAM_ALLOWED_IDS vacío: el bot responde a CUALQUIERA.")

    async def _post_init(app: Application) -> None:
        app.bot_data["scheduler"] = asyncio.create_task(_scheduler(app), name="scheduler")

    async def _post_shutdown(app: Application) -> None:
        task = app.bot_data.get("scheduler")
        if task:
            task.cancel()
        if USE_CLAUDE_ACCOUNT:
            import claude_backend

            await claude_backend.close_all()

    app = (
        Application.builder().token(token)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_start))
    app.add_handler(CommandHandler("reset", cmd_reset))
    app.add_handler(CommandHandler("memoria", cmd_memoria))
    app.add_handler(CommandHandler("olvidar", cmd_olvidar))
    app.add_handler(CommandHandler("hoy", _quick("¿Cómo vengo hoy? Dame el resumen, qué tengo planificado y un consejo para encararlo.")))
    app.add_handler(CommandHandler("ayer", _quick("¿Cómo me fue ayer? Resumen y análisis.")))
    app.add_handler(CommandHandler("sueno", _quick("¿Cómo dormí anoche? Analizá el sueño.")))
    app.add_handler(CommandHandler("actividades", _quick("Mostrame mis últimas actividades y comentálas.")))
    app.add_handler(CommandHandler("semana", cmd_semana))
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
