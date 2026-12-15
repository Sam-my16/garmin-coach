"""Fuerza: la rutina del gimnasio y las sesiones registradas en Garmin.

La rutina vive en strength_routine.json y la evolución en strength_log.md (datos
personales: en .gitignore). Se leen en cada consulta: se pueden editar a mano sin
reiniciar el bot.
"""

from __future__ import annotations

import json
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import garmin_core

FILE = Path(__file__).resolve().parent / "strength_routine.json"
LOG_FILE = Path(__file__).resolve().parent / "strength_log.md"
LOG_HEADER = """# Registro de fuerza

Una fila por ejercicio y sesión. Lo completa el bot; se puede editar a mano.
En mancuernas, el peso es el de cada una. Esfuerzo: 1-10 (8 = quedaban 2 repeticiones).

| Fecha | Ejercicio | Peso (kg) | Series | Completó | Esfuerzo | Rodilla (0-10) | Nota |
|---|---|---|---|---|---|---|---|
"""
MAX_OK_EFFORT = 8  # con 8 o menos quedan al menos 2 repeticiones en reserva
DELOAD_RATIO = 0.8  # km esperados / promedio de 4 semanas: por debajo, descarga
HIGH_RATIO = 1.15


def strength_routine() -> dict:
    try:
        routine = json.loads(FILE.read_text(encoding="utf-8"))
        current = _current_weights(_read_log())
        if current:
            routine["current_weights_kg"] = current
            routine["weights_note"] = "current_weights_kg (del registro) manda sobre los pesos de days"
        return routine
    except FileNotFoundError:
        return {"error": "no hay rutina de fuerza cargada (falta strength_routine.json)"}
    except (OSError, ValueError) as exc:
        return {"error": f"no pude leer strength_routine.json: {exc}"}


def is_strength(a: dict) -> bool:
    return garmin_core._dig(a, "activityType", "typeKey") == "strength_training"


def exercises(client: Any, activity_id: Any) -> list[dict]:
    """Ejercicios que detectó el reloj: series, repeticiones y peso si lo cargaste."""
    try:
        data = client.get_activity_exercise_sets(activity_id) or {}
    except Exception:  # noqa: BLE001 - el detalle es opcional
        return []
    out: dict[str, dict] = {}
    for s in data.get("exerciseSets") or []:
        if s.get("setType") != "ACTIVE":
            continue
        ex = (s.get("exercises") or [{}])[0]
        name = ex.get("name") or ex.get("category") or "UNKNOWN"
        e = out.setdefault(name, {"exercise": name, "sets": 0, "reps": [], "max_weight_kg": None})
        e["sets"] += 1
        e["reps"].append(s.get("repetitionCount"))
        if s.get("weight"):  # gramos
            e["max_weight_kg"] = max(e["max_weight_kg"] or 0, round(s["weight"] / 1000, 1))
    return list(out.values())


def strength_sessions(days: int = 14, *, client: Any = None) -> dict:
    client = client or garmin_core.get_client()
    days = max(1, min(int(days), 60))
    start = date.today() - timedelta(days=days - 1)
    raw = garmin_core._call(client, "get_activities_by_date", start.isoformat(),
                            date.today().isoformat()) or []
    acts = [a for a in raw if is_strength(a)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        details = list(pool.map(lambda a: exercises(client, a["activityId"]), acts))
    return {
        "from": start.isoformat(),
        "count": len(acts),
        "sessions": [
            {
                "start": a.get("startTimeLocal"),
                "duration_min": garmin_core._round((a.get("duration") or 0) / 60, 0),
                "avg_hr": a.get("averageHR"),
                "training_load": garmin_core._round(a.get("activityTrainingLoad"), 0),
                "exercises": d,
            }
            for a, d in zip(acts, details)
        ],
        "note": "ejercicios y repeticiones detectados por el reloj: pueden estar mal",
    }


# --- Registro de evolución (strength_log.md) ---------------------------------- #

_LEGS = ("sentadilla", "peso muerto", "podio", "thruster", "estocada")


_ALIASES = {"barra": "br", "mancuerna": "kb", "mancuernas": "kb", "kettlebell": "kb",
            "maquina": "mq", "una": "1", "un": "1", "con": "", "en": ""}


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower())
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", "".join(c for c in text if not unicodedata.combining(c))).split())


def _routine_names() -> list[str]:
    try:
        days = json.loads(FILE.read_text(encoding="utf-8")).get("days") or []
    except (OSError, ValueError):
        return []
    return [re.split(r"\s+\d+x\d+", e)[0] for d in days for b in d["blocks"] for e in b]


def _match(name: str) -> str | None:
    """El nombre de la rutina que corresponde a `name`, si hay uno solo."""
    words = {_ALIASES.get(w, w) for w in _norm(name).split()} - {""}
    names = _routine_names()
    for n in names:
        if _norm(n) == _norm(name):
            return n
    hits = [n for n in names if words and words <= set(_norm(n).split())]
    return hits[0] if len(hits) == 1 else None


def _num(text: str) -> float | None:
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def _read_log() -> list[dict]:
    try:
        lines = LOG_FILE.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    rows = []
    for i, line in enumerate(lines):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 8 or not re.fullmatch(r"\d{4}-\d\d-\d\d", cells[0]):
            continue
        rows.append({
            "line": i, "date": cells[0], "exercise": cells[1], "weight_kg": _num(cells[2]),
            "sets": cells[3] or None,
            "completed": {"si": True, "no": False}.get(_norm(cells[4])),
            "effort": _num(cells[5]), "knee_pain": _num(cells[6]), "note": cells[7] or None,
        })
    return sorted(rows, key=lambda r: (r["date"], r["line"]))


def _current_weights(rows: list[dict]) -> dict[str, float]:
    return {r["exercise"]: r["weight_kg"] for r in rows if r["weight_kg"] is not None}


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "sí" if value else "no"
    if isinstance(value, float):
        return f"{value:g}"
    return " ".join(str(value).replace("|", "/").split())


def log_strength(entries: list[dict], day: str = "today", knee_pain: float | None = None) -> dict:
    """Anota una sesión. Repetir fecha y ejercicio corrige la fila anterior."""
    d = date.today() if day in ("", "today", "hoy") else date.fromisoformat(day)
    if d > date.today():
        raise ValueError("la fecha es futura")
    if not entries:
        raise ValueError("falta al menos un ejercicio")
    if knee_pain is not None and not 0 <= float(knee_pain) <= 10:
        raise ValueError("knee_pain va de 0 a 10")
    rows = _read_log()
    # El peso vigente ese día; si es anterior al primer registro, el primero conocido.
    current = _current_weights(rows[::-1])
    current.update(_current_weights([r for r in rows if r["date"] <= d.isoformat()]))
    new: dict[str, str] = {}
    for e in entries:
        name = _match(str(e.get("exercise") or ""))
        if name is None:
            raise ValueError(f"no reconozco el ejercicio {e.get('exercise')!r}; usá uno de: {_routine_names()}")
        effort = e.get("effort")
        if effort is not None and not 1 <= float(effort) <= 10:
            raise ValueError("effort va de 1 a 10")
        weight = e.get("weight_kg")
        if weight is not None and not 0 <= float(weight) <= 500:
            raise ValueError("weight_kg fuera de rango")
        weight = float(weight) if weight is not None else current.get(name)
        values = [d.isoformat(), name, weight, e.get("sets"), e.get("completed"),
                  float(effort) if effort is not None else None,
                  float(knee_pain) if knee_pain is not None else None, e.get("note")]
        new[name] = "| " + " | ".join(_cell(v) for v in values) + " |"

    text = LOG_FILE.read_text(encoding="utf-8") if LOG_FILE.exists() else LOG_HEADER
    lines = text.splitlines()
    saved = list(new.values())
    for r in rows:  # corregir en el lugar
        if r["date"] == d.isoformat() and r["exercise"] in new:
            lines[r["line"]] = new.pop(r["exercise"])
    if new:
        last = max(i for i, l in enumerate(lines) if l.lstrip().startswith("|"))
        lines[last + 1:last + 1] = list(new.values())
    tmp = LOG_FILE.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(LOG_FILE)
    return {"ok": True, "saved": saved, "columns": "fecha, ejercicio, peso, series, completó, esfuerzo, rodilla, nota"}


def _week_context(client: Any) -> dict:
    """¿Semana de descarga, normal o cargada? Km esperados (hechos + plan) contra
    el promedio de las 4 anteriores, más la recuperación de estos días."""
    import weekly  # weekly importa este módulo

    w = weekly.week_review("this", client=client)
    done, prev = w["totals"], [p["run_km"] for p in w["previous_weeks"] if p["run_km"]]
    expected = done["run_km"] or 0
    unknown = 0
    for s in w["plan_sessions_pending"]:
        if s.get("est_distance_km"):
            expected += s["est_distance_km"]
        elif s.get("est_duration_min"):
            expected += s["est_duration_min"] / 6  # ~6:00 min/km, suave
        else:
            unknown += 1
    avg = sum(prev) / len(prev) if prev else None
    ratio = round(expected / avg, 2) if avg else None
    if ratio is None or unknown:
        kind = "desconocida"
    else:
        kind = "descarga" if ratio < DELOAD_RATIO else "cargada" if ratio > HIGH_RATIO else "normal"
    rec = w["recovery"]
    flags = []
    if rec["avg_sleep_h"] is not None and rec["avg_sleep_h"] < 5.5:
        flags.append(f"sueño promedio de la semana {rec['avg_sleep_h']} h")
    if rec["hrv_status"] in ("UNBALANCED", "LOW", "POOR"):
        flags.append(f"HRV {rec['hrv_status']}")
    return {
        "week_type": kind, "expected_run_km": round(expected, 1),
        "avg_run_km_prev_4w": round(avg, 1) if avg else None, "ratio": ratio,
        "recovery_flags": flags,
        "note": "estimado por km de running (sesiones por tiempo a ~6:00/km); el entrenador puede haber marcado otra cosa",
    }


def _signal(name: str, rows: list[dict], week: dict) -> tuple[str, str]:
    """(acción, motivo) para un ejercicio, con sus sesiones de la más vieja a la última."""
    real = [r for r in rows if r["completed"] is not None]
    last2 = real[-2:]
    weight = next((r["weight_kg"] for r in reversed(rows) if r["weight_kg"] is not None), None)
    if not real:
        return "registrar", "todavía no hay sesiones anotadas, sólo el peso inicial"
    last = real[-1]
    legs = any(k in _norm(name) for k in _LEGS)
    if legs and (last["knee_pain"] or 0) >= 4:
        return "bajar", f"rodilla {last['knee_pain']:g}/10 en la última sesión: menos peso o recorrido, u omitirlo"
    if len(last2) == 2 and not any(r["completed"] for r in last2) and len({r["weight_kg"] for r in last2}) == 1:
        return "bajar", "dos sesiones seguidas sin completar con ese peso: ~5-10 % menos"
    if week["week_type"] == "descarga":
        return "descargar", "semana de descarga: ~10 % menos de peso o una ronda menos, y no subir"
    if legs and (last["knee_pain"] or 0) >= 2:
        return "mantener", f"rodilla {last['knee_pain']:g}/10: no subir hasta que esté en 0-1"
    if not last["completed"]:
        return "mantener", "no completó la última sesión"
    ready = len(last2) == 2 and all(
        r["completed"] and r["weight_kg"] == weight and r["effort"] is not None
        and r["effort"] <= MAX_OK_EFFORT for r in last2
    )
    if not ready:
        return "mantener", f"hacen falta 2 sesiones seguidas completas con {weight} kg y esfuerzo anotado de {MAX_OK_EFFORT} o menos"
    if week["recovery_flags"]:
        return "esperar", "está para subir, pero la recuperación viene floja: " + ", ".join(week["recovery_flags"])
    if legs and week["week_type"] == "cargada":
        return "esperar", "está para subir, pero la semana de running viene más cargada que lo habitual"
    return "subir", "2 sesiones seguidas completas con margen"


def strength_progress(exercise: str | None = None, *, client: Any = None) -> dict:
    rows = _read_log()
    if not rows:
        return {"error": "el registro de fuerza está vacío: anotá sesiones con log_strength"}
    if exercise:
        name = _match(exercise)
        rows = [r for r in rows if r["exercise"] == name]
        if not rows:
            return {"error": f"no hay registros de {exercise!r}; hay rutina para: {_routine_names()}"}
    week = _week_context(client or garmin_core.get_client())
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["exercise"], []).append(r)
    out = []
    for name, rs in by.items():
        action, reason = _signal(name, rs, week)
        weights = [r for r in rs if r["weight_kg"] is not None]
        out.append({
            "exercise": name,
            "current_kg": weights[-1]["weight_kg"] if weights else None,
            "first_kg": weights[0]["weight_kg"] if weights else None,
            "first_date": rs[0]["date"],
            "signal": action, "reason": reason,
            "history": [{k: v for k, v in r.items() if k not in ("line", "exercise") and v is not None}
                        for r in rs[-(12 if exercise else 3):]],
        })
    return {
        "week": week, "exercises": out,
        "how_to_increase": (
            "el salto más chico disponible: barra y máquina +2,5 kg (hasta 5 en sentadilla y peso "
            "muerto si va muy sobrado); mancuernas, el par siguiente. Si ese salto supera ~10 %, "
            "primero subir a 10 repeticiones por ronda. Subir 1 o 2 ejercicios por sesión, no todos"
        ),
    }


TOOLS = {
    "strength_routine": strength_routine,
    "strength_sessions": strength_sessions,
    "log_strength": log_strength,
    "strength_progress": strength_progress,
}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "strength_routine",
            "description": (
                "Rutina de fuerza del gimnasio del atleta: entrada en calor y 3 días con "
                "sus bloques, series, repeticiones y pausas. Usala antes de hablar de qué "
                "fuerza hacer o de dónde ubicarla en la semana."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "strength_sessions",
            "description": (
                "Sesiones de fuerza registradas en Garmin en los últimos N días: hora, "
                "duración, carga y ejercicios detectados por el reloj (aproximados)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "description": "Cuántos días hacia atrás (1-60). Default 14."}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "log_strength",
            "description": (
                "Anota en el registro de fuerza lo que el atleta dice que hizo: ejercicios, "
                "peso, si completó y qué tan exigente fue. Sólo lo que él contó, sin "
                "completar datos por tu cuenta. Repetir fecha y ejercicio corrige la fila."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "day": {"type": "string", "description": "'today' o 'YYYY-MM-DD'. Default today."},
                    "knee_pain": {"type": "number", "description": "Molestia de rodilla 0-10, sólo si la dijo."},
                    "entries": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "exercise": {"type": "string", "description": "Nombre como figura en strength_routine."},
                                "weight_kg": {"type": "number", "description": "Por mancuerna si usa mancuernas. Si no lo dijo, omitilo: queda el actual."},
                                "sets": {"type": "string", "description": "Lo que hizo, p. ej. '4x8' o '8,8,7,6'."},
                                "completed": {"type": "boolean", "description": "Si completó todas las series y repeticiones. Omitilo si no se sabe."},
                                "effort": {"type": "number", "description": "Esfuerzo 1-10 (8 = le quedaban 2 repeticiones)."},
                                "note": {"type": "string"},
                            },
                            "required": ["exercise"],
                        },
                    },
                },
                "required": ["entries"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "strength_progress",
            "description": (
                "Evolución de fuerza por ejercicio y señal para cada uno: subir, mantener, "
                "esperar, descargar o bajar, con el motivo, según sus sesiones anotadas, la "
                "rodilla, si la semana es de descarga o cargada y la recuperación."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "exercise": {"type": "string", "description": "Uno solo, con más historial. Omitir para todos."}
                },
            },
        },
    },
]
