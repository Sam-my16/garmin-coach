"""Memoria de largo plazo del bot: planes, objetivos, progreso, lesiones y
preferencias del atleta que el coach tiene que recordar entre conversaciones.

Se guarda en un JSON (BOT_MEMORY_FILE, default <proyecto>/bot_memory.json),
separado por user ID de Telegram. A diferencia del historial del chat, sobrevive
a /reset y a reinicios del bot.

El modelo la maneja con las tools remember / update_memory / forget, y en cada
mensaje se le inyecta en el system prompt (ver `render`).
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import date
from pathlib import Path
from typing import Any

MEMORY_FILE = Path(
    os.getenv("BOT_MEMORY_FILE") or Path(__file__).resolve().parent / "bot_memory.json"
)
MAX_ENTRIES = 60  # por usuario; pasado eso hay que consolidar o borrar
MAX_TEXT = 500  # caracteres por recuerdo

CATEGORIES = {
    "plan": "Planes y objetivos a futuro",
    "progreso": "Progreso e hitos",
    "salud": "Salud y lesiones",
    "preferencia": "Preferencias y contexto",
}

_lock = threading.RLock()


def _load() -> dict[str, Any]:
    try:
        return json.loads(MEMORY_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _save(data: dict[str, Any]) -> None:
    """Escritura atómica: si matan el proceso a mitad, no queda el JSON roto."""
    MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=MEMORY_FILE.parent, prefix=".bot_memory.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, MEMORY_FILE)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _user(data: dict[str, Any], user_id: int) -> dict[str, Any]:
    return data.setdefault(str(user_id), {"next_id": 1, "entries": []})


def entries(user_id: int) -> list[dict[str, Any]]:
    with _lock:
        return list(_load().get(str(user_id), {}).get("entries", []))


def remember(user_id: int, category: str, text: str) -> dict:
    text = (text or "").strip()
    if category not in CATEGORIES:
        return {"error": f"categoría inválida; usá una de {sorted(CATEGORIES)}"}
    if not text:
        return {"error": "el texto está vacío"}
    if len(text) > MAX_TEXT:
        return {"error": f"máximo {MAX_TEXT} caracteres; resumilo"}
    with _lock:
        data = _load()
        user = _user(data, user_id)
        if len(user["entries"]) >= MAX_ENTRIES:
            return {
                "error": f"la memoria está llena ({MAX_ENTRIES}); consolidá con "
                "update_memory o borrá lo viejo con forget"
            }
        today = date.today().isoformat()
        entry = {
            "id": user["next_id"],
            "category": category,
            "text": text,
            "created": today,
            "updated": today,
        }
        user["next_id"] += 1
        user["entries"].append(entry)
        _save(data)
    return {"ok": True, "saved": entry}


def save_race(user_id: int, category: str, prefix: str, text: str) -> dict:
    """Una meta por distancia y una marca por distancia y día."""
    with _lock:
        for entry in entries(user_id):
            if entry["category"] == category and entry["text"].startswith(prefix):
                return update(user_id, entry["id"], text)
        return remember(user_id, category, text)


def update(user_id: int, id: int, text: str, category: str | None = None) -> dict:
    text = (text or "").strip()
    if not text:
        return {"error": "el texto está vacío; para borrar usá forget"}
    if len(text) > MAX_TEXT:
        return {"error": f"máximo {MAX_TEXT} caracteres; resumilo"}
    if category is not None and category not in CATEGORIES:
        return {"error": f"categoría inválida; usá una de {sorted(CATEGORIES)}"}
    with _lock:
        data = _load()
        for entry in _user(data, user_id)["entries"]:
            if entry["id"] == int(id):
                entry["text"] = text
                if category:
                    entry["category"] = category
                entry["updated"] = date.today().isoformat()
                _save(data)
                return {"ok": True, "updated": entry}
    return {"error": f"no hay un recuerdo con id {id}"}


def forget(user_id: int, id: int) -> dict:
    with _lock:
        data = _load()
        user = _user(data, user_id)
        for i, entry in enumerate(user["entries"]):
            if entry["id"] == int(id):
                del user["entries"][i]
                _save(data)
                return {"ok": True, "forgotten": entry}
    return {"error": f"no hay un recuerdo con id {id}"}


def render(user_id: int) -> str:
    """Texto legible de la memoria, agrupado por categoría ('' si está vacía)."""
    items = entries(user_id)
    if not items:
        return ""
    lines: list[str] = []
    for cat, title in CATEGORIES.items():
        group = [e for e in items if e["category"] == cat]
        if not group:
            continue
        lines.append(f"{title}:")
        for e in group:
            stamp = e["created"] if e["created"] == e["updated"] else f"{e['created']}, act. {e['updated']}"
            lines.append(f"  [{e['id']}] ({stamp}) {e['text']}")
    return "\n".join(lines)


# --- Specs para el LLM (formato OpenAI, como TOOL_SPECS de bot.py) ------------

_CATEGORY_PARAM = {
    "type": "string",
    "enum": list(CATEGORIES),
    "description": (
        "plan = planes y objetivos a futuro (carreras, fechas, metas); "
        "progreso = hitos y avances (marcas, semanas cumplidas, cambios notables); "
        "salud = lesiones, molestias, enfermedades; "
        "preferencia = horarios, gustos, restricciones, contexto personal."
    ),
}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "remember",
            "description": (
                "Guarda en la memoria de largo plazo algo que el atleta te contó y que "
                "vas a necesitar en futuras conversaciones: planes, objetivos, progreso, "
                "lesiones o preferencias. Escribilo autocontenido y con fechas absolutas."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "category": _CATEGORY_PARAM,
                    "text": {"type": "string", "description": "El recuerdo, breve y concreto."},
                },
                "required": ["category", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_memory",
            "description": (
                "Reescribe un recuerdo existente (por su id) cuando cambió: un plan que "
                "se movió de fecha, un progreso nuevo sobre el mismo objetivo, una lesión "
                "que mejoró. Preferí esto a crear un recuerdo duplicado."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer", "description": "id del recuerdo."},
                    "text": {"type": "string", "description": "Texto nuevo completo."},
                    "category": _CATEGORY_PARAM,
                },
                "required": ["id", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "forget",
            "description": (
                "Borra un recuerdo (por su id) que ya no vale: un plan cancelado o ya "
                "cumplido (si vale la pena, guardá el resultado como progreso), algo que "
                "el atleta pidió olvidar o que resultó incorrecto."
            ),
            "parameters": {
                "type": "object",
                "properties": {"id": {"type": "integer", "description": "id del recuerdo."}},
                "required": ["id"],
            },
        },
    },
]

TOOL_NAMES = {spec["function"]["name"] for spec in TOOL_SPECS}


def run_tool(user_id: int, name: str, args: dict[str, Any]) -> dict:
    if name == "remember":
        return remember(user_id, args.get("category", ""), args.get("text", ""))
    if name == "update_memory":
        return update(user_id, args["id"], args.get("text", ""), args.get("category"))
    if name == "forget":
        return forget(user_id, args["id"])
    return {"error": f"herramienta de memoria desconocida: {name}"}


PROMPT_RULES = (
    "\n\nMEMORIA DE LARGO PLAZO: tenés una memoria que persiste entre "
    "conversaciones (abajo). Usala para personalizar: tené en cuenta sus planes, "
    "objetivos, lesiones y progreso al aconsejar (p. ej. cuántas semanas faltan "
    "para su carrera). Cuando el atleta te cuente un plan u objetivo a futuro, un "
    "avance o hito, una lesión, o una preferencia que importe para entrenarlo, "
    "guardalo con remember sin preguntar (con fechas absolutas, no 'el sábado'). "
    "Para metas de carrera con tiempo y marcas a fondo usá exclusivamente race_plan "
    "al guardar o corregir. No guardes simulaciones. "
    "Si algo ya guardado cambió, usá update_memory en vez de duplicar; si ya no "
    "vale (plan cumplido o cancelado, lesión curada), forget. No guardes números "
    "de Garmin que podés volver a consultar ni charla trivial. Mencioná brevemente "
    "cuando guardes o cambies algo."
)


def system_prompt_section(user_id: int) -> str:
    body = render(user_id) or "(vacía: todavía no guardaste nada)"
    return PROMPT_RULES + "\n\nLo que recordás del atleta:\n" + body
