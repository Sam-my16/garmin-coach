"""Salto de una salida respecto de la más larga de los 30 días anteriores.

Criterio de Frandsen y col. 2025 (ver conocimiento/aumento_de_carga.md): más de
10 % en UNA salida se asoció con más lesiones. Es un aviso, no una prohibición.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any, Optional

WINDOW_DAYS = 30
LIMIT = 1.10
WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
MERGE_GAP_S = 15 * 60  # el estudio junta tramos con menos de 15 min de pausa


def runs(activities: list[dict]) -> list[dict[str, Any]]:
    """Salidas corriendo {day, km, min}, juntando tramos seguidos."""
    items = []
    for a in activities:
        if "running" not in ((a.get("activityType") or {}).get("typeKey") or ""):
            continue
        try:
            start = datetime.fromisoformat(a["startTimeLocal"])
        except (KeyError, TypeError, ValueError):
            continue
        items.append((start, a))
    items.sort(key=lambda x: x[0])
    out: list[dict[str, Any]] = []
    for start, a in items:
        km, secs = (a.get("distance") or 0) / 1000, a.get("duration") or 0
        end = start + timedelta(seconds=a.get("elapsedDuration") or secs)
        if out and (start - out[-1]["end"]).total_seconds() < MERGE_GAP_S:
            out[-1]["km"] += km
            out[-1]["min"] += secs / 60
            out[-1]["end"] = max(end, out[-1]["end"])
        else:
            out.append({"day": start.date(), "km": km, "min": secs / 60, "end": end})
    return out


def longest(items: list[dict], before: date, key: str = "km") -> Optional[float]:
    """Máximo de los 30 días anteriores a `before` (sin incluirlo)."""
    first = before - timedelta(days=WINDOW_DAYS)
    values = [r[key] for r in items if first <= r["day"] < before and r[key]]
    return max(values) if values else None


def steps(reference: float, count: int = 4) -> list[float]:
    """Salidas largas sucesivas, cada una hasta 10 % más que la anterior."""
    out = []
    for _ in range(count):
        reference = math.floor(reference * LIMIT * 10 + 1e-6) / 10
        out.append(reference)
    return out


def jump(items: list[dict], day: date, km: Any = None, minutes: Any = None) -> Optional[dict]:
    """Aviso si la salida supera en más de 10 % a la más larga; si no, None."""
    for value, key, unit in ((km, "km", "km"), (minutes, "min", "min")):
        if not value:
            continue
        ref = longest(items, day, key)
        if ref is None or value <= ref * LIMIT:
            return None
        return {
            "this_run": f"{value:.1f} {unit}",
            "longest_previous_30d": f"{ref:.1f} {unit}",
            "increase_pct": round(100 * (value / ref - 1)),
            "by": "distancia" if key == "km" else "tiempo (la sesión no trae distancia; aproximado)",
        }
    return None
