"""Notas de consulta (conocimiento/*.md) y ritmos de entrenamiento de Daniels.

El modelo ve siempre el índice (una línea por nota, en la descripción de la tool) y
abre sólo la nota que necesita. Una nota nueva aparece al reiniciar el bot.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

DIR = Path(__file__).resolve().parent / "conocimiento"


def _index() -> dict[str, str]:
    """{tema: resumen}; el resumen es la primera línea que empieza con '>'."""
    out = {}
    for f in sorted(DIR.glob("*.md")):
        lines = f.read_text(encoding="utf-8").splitlines()
        out[f.stem] = next((x[1:].strip() for x in lines if x.startswith(">")), f.stem)
    return out


TOPICS = _index()


def knowledge(topic: str) -> dict:
    if topic not in TOPICS:
        return {"error": f"no hay nota '{topic}'", "topics": TOPICS}
    return {"topic": topic, "note": (DIR / f"{topic}.md").read_text(encoding="utf-8")}


# --- Ritmos (fórmula pública de Daniels y Gilbert, 1979) ----------------------


def _vo2(v: float) -> float:
    """Costo de oxígeno a v metros/minuto."""
    return -4.60 + 0.182258 * v + 0.000104 * v * v


def _speed(vo2: float) -> float:
    return (-0.182258 + math.sqrt(0.182258**2 + 4 * 0.000104 * (vo2 + 4.60))) / (2 * 0.000104)


def vdot(meters: float, minutes: float) -> float:
    pct = 0.8 + 0.1894393 * math.exp(-0.012778 * minutes) + 0.2989558 * math.exp(-0.1932605 * minutes)
    return _vo2(meters / minutes) / pct


def _race_minutes(level: float, meters: float) -> float:
    lo, hi = meters / 500, meters / 50
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if vdot(meters, mid) > level else (lo, mid)
    return hi


def _fmt(seconds: float) -> str:
    s = round(seconds)
    h, m = s // 3600, s % 3600 // 60
    return f"{h}:{m:02d}:{s % 60:02d}" if h else f"{m}:{s % 60:02d}"


def _minutes(time: str) -> float:
    parts = [float(p) for p in str(time).strip().split(":")]
    if not 2 <= len(parts) <= 3 or any(p < 0 for p in parts) or any(p >= 60 for p in parts[1:]):
        raise ValueError("el tiempo va como 'mm:ss' u 'h:mm:ss'")
    return sum(p * 60**i for i, p in enumerate(reversed(parts))) / 60


def race_level(distance_km: float, time: str) -> float:
    meters, minutes = float(distance_km) * 1000, _minutes(time)
    if not 1500 <= meters <= 42200:
        raise ValueError("usá una marca de entre 1,5 y 42,2 km")
    if not math.isfinite(minutes) or minutes <= 0:
        raise ValueError("revisá el tiempo de la marca")
    level = vdot(meters, minutes)
    if not 25 <= level <= 85:
        raise ValueError("esa marca no parece posible: revisá distancia y tiempo")
    return level


def training_paces(distance_km: float, time: str) -> dict:
    """Ritmos orientativos a partir de una marca reciente."""
    level = race_level(distance_km, time)

    def pace(fraction: float) -> float:
        return 60000 / _speed(level * fraction)

    interval = pace(0.975)
    return {
        "from_mark": f"{distance_km} km en {time}",
        "vdot": round(level, 1),
        "pace_min_per_km": {
            "E_suave": f"{_fmt(pace(0.73))} a {_fmt(pace(0.63))}",
            "M_maraton": _fmt(_race_minutes(level, 42195) * 60 / 42.195),
            "T_umbral": _fmt(pace(0.88)),
            "I_intervalos": _fmt(interval),
            # R = unos 6 s cada 400 m más rápido que I (regla de Daniels).
            "R_repeticiones": _fmt(interval - 15),
        },
        "equivalent_marks": {
            f"{k:g} km": _fmt(_race_minutes(level, k * 1000) * 60) for k in (5, 10, 21.0975)
        },
        "note": (
            "Orientativos (±5 s/km), para llano y clima fresco, calculados con la fórmula "
            "Daniels-Gilbert. Sólo valen si la marca es reciente y a fondo. Si el "
            "entrenador fijó ritmo o RPE, manda lo del entrenador."
        ),
    }


TOOLS = {"knowledge": knowledge, "training_paces": training_paces}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "knowledge",
            "description": (
                "Abre una nota con lo que dicen estudios y libros de entrenamiento: fuente, "
                "solidez y cómo aplicarlo. Temas: "
                + "; ".join(f"{k} = {v}" for k, v in TOPICS.items())
            ),
            "parameters": {
                "type": "object",
                "properties": {"topic": {"type": "string", "enum": list(TOPICS)}},
                "required": ["topic"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "training_paces",
            "description": (
                "Ritmos orientativos de Daniels (suave, maratón, umbral, intervalos, "
                "repeticiones) y marcas equivalentes a partir de una carrera reciente. "
                "No calcules ritmos a mano: usá esta."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "distance_km": {"type": "number", "description": "Distancia de la marca, p. ej. 10"},
                    "time": {"type": "string", "description": "Tiempo 'mm:ss' u 'h:mm:ss'"},
                },
                "required": ["distance_km", "time"],
            },
        },
    },
]
