"""Referencias personales calculadas al consultar el historial local."""

import logging
import sqlite3
from collections import Counter, defaultdict
from datetime import date
from math import ceil
from statistics import median

import progress
from progress import DAY, PROFILE_DAYS, reference
import training_history as history

TOOL_SPEC = {
    "type": "function",
    "function": {
        "name": "personal_profile",
        "description": (
            "Referencias personales de los 90 días completos anteriores a hoy. "
            "Medianas por rango de FC y ritmo, sueño, HRV, reposo, recuperación "
            "tras correr con RPE ≥7, volumen semanal, sensaciones y temperatura. "
            "Datos descriptivos, sin inferir causas. Null indica muestra insuficiente."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}


def _bands(runs, key, width, measure):
    groups = defaultdict(list)
    for run in runs:
        groups[int(run[key] // width) * width].append(run)
    return [
        {"from_inclusive": low, "to_exclusive": low + width, **reference(rows, measure)}
        for low, rows in sorted(groups.items()) if len(rows) >= 3
    ]


def _temperature(runs):
    """Comparar días con al menos 5 °C de diferencia a FC similar, sin reutilizar salidas."""
    candidates = []
    known = sorted((r for r in runs if r["temp"] is not None), key=lambda r: r["temp"])
    for i, cool in enumerate(known):
        for j in range(i + 1, len(known)):
            warm = known[j]
            delta_hr = abs(warm["hr"] - cool["hr"])
            if warm["temp"] - cool["temp"] >= 5 and delta_hr <= 3 and progress._same_terrain(cool, warm):
                candidates.append((delta_hr, abs(warm["km"] - cool["km"]), i, j))
    used = set()
    changes = []
    for _, _, i, j in sorted(candidates):
        if i in used or j in used:
            continue
        used.update((i, j))
        changes.append(known[j]["pace"] - known[i]["pace"])
    return {"pairs": len(changes), "warmer_minus_cooler_s_km": round(median(changes), 1) if len(changes) >= 3 else None}


def _volume(runs, end, sync):
    weeks = []
    for offset in range(PROFILE_DAYS // 7):
        last = end - offset * 7 * DAY
        first = last - 6 * DAY
        if sync and sync["start"] <= str(first) and str(last) <= sync["end"]:
            rows = [r for r in runs if str(first) <= r["date"] <= str(last)]
            weeks.append({"km": sum(r["km"] for r in rows), "rpe": progress._ratings(rows)["median_rpe"]})
    if len(weeks) < 4:
        return None
    km = median(w["km"] for w in weeks)
    return {"weeks": len(weeks), "median_km": round(km, 1),
            "weekly_rpe_below": reference([w for w in weeks if w["km"] < km], "rpe"),
            "weekly_rpe_at_or_above": reference([w for w in weeks if w["km"] >= km], "rpe")}


def _build(end):
    start = end - (PROFILE_DAYS - 1) * DAY
    with history.database() as db:
        sync = history.read(db, "sync", date.min, date.max).get("activities")
        activities = history.read(db, "activity", start, end)
        nights = history.read(db, "sleep", start, end)
        feedback = history.read(db, "feedback", start, end)
        weather = history.read(db, "weather", start, end)
        laps = history.read(db, "laps", start, end)
    runs, steady = [], []
    hard_days = set()
    for key, run in activities.items():
        if "running" not in run["sport"] or run["km"] <= 0:
            continue
        run.update(feedback.get(key, {}))
        run["sleep_min"] = nights.get(run["date"], {}).get("total_sleep_min")
        runs.append(run)
        if (run.get("rpe") or 0) >= 7:
            hard_days.add(date.fromisoformat(run["date"]))
        run["intervals"] = progress._intervals(laps.get(key, []))
        if run["intervals"] is False and progress._eligible(run):
            run["temp"] = weather.get(key, {}).get("temp_c")
            steady.append(run)
    sports = Counter(r["sport"] for r in steady)
    sport = max(sports, key=sports.get) if sports else None
    typical = [r for r in steady if r["sport"] == sport]
    after = [nights[str(day + DAY)] for day in hard_days if str(day + DAY) in nights]
    return {
        "from": str(start), "to": str(end), "activity_sync": sync and sync["end"],
        "runs": len(runs), "sport": sport, "steady_runs": len(typical),
        "resting_hr": reference(nights.values(), "resting_hr", 14),
        "hrv_ms": reference(nights.values(), "avg_overnight_hrv", 14),
        "sleep_min": reference(nights.values(), "total_sleep_min", 14),
        "morning_after_rpe_7_plus": {
            "resting_hr": reference(after, "resting_hr"),
            "hrv_ms": reference(after, "avg_overnight_hrv"),
        },
        "feel_by_sleep_min": progress._recovery(runs, "sleep_min"),
        "volume": _volume(runs, end, sync),
        "pace_s_km_by_hr": _bands(typical, "hr", 10, "pace"),
        "hr_by_pace_s_km": _bands(typical, "pace", 20, "hr"),
        "temperature_at_similar_hr": _temperature(typical),
    }


def personal_profile():
    try:
        return _build(date.today() - DAY)
    except (OSError, sqlite3.Error, KeyError, ValueError, TypeError):
        logging.getLogger(__name__).exception("Perfil personal no disponible")
        return {"error": "No pude leer el historial para calcular tu perfil."}


def _pace(seconds):
    minutes, seconds = divmod(round(seconds), 60)
    return f"{minutes}:{seconds:02d}"


def _duration(minutes):
    hours, minutes = divmod(ceil(minutes), 60)
    return f"{hours} h {minutes:02d} min"


def render():
    data = personal_profile()
    if "error" in data:
        return data["error"]
    lines = [f"Tu perfil · {data['from']} al {data['to']}", f"{data['runs']} salidas registradas · Medianas"]
    if not data["activity_sync"] or data["activity_sync"] < data["to"]:
        lines.append("Faltan actividades por sincronizar.")
    for key, label, unit in [("resting_hr", "FC en reposo", "lpm"), ("hrv_ms", "HRV", "ms"),
                             ("sleep_min", "Sueño", "min")]:
        ref = data[key]
        if ref:
            value = _duration(ref["median"]) if key == "sleep_min" else f"{ref['median']:g} {unit}"
            lines.append(f"{label} · {value} ({ref['n']} noches)")
    lines.append(f"\nRodajes de al menos 20 min sin series detectadas · {data['steady_runs']}")
    for b in data["pace_s_km_by_hr"]:
        lines.append(f"{b['from_inclusive']}–{b['to_exclusive']-1} lpm → {_pace(b['median'])}/km ({b['n']} salidas)")
    for b in data["hr_by_pace_s_km"]:
        lines.append(f"{_pace(b['from_inclusive'])}–{_pace(b['to_exclusive']-1)}/km → {b['median']:g} lpm ({b['n']} salidas)")
    volume = data["volume"]
    if volume:
        lines.append(f"\nVolumen · {volume['median_km']:g} km por semana ({volume['weeks']} semanas)")
        low, high = volume["weekly_rpe_below"], volume["weekly_rpe_at_or_above"]
        if low and high:
            lines.append(f"Esfuerzo semanal · {low['median']:g}/10 por debajo de ese volumen y {high['median']:g}/10 desde ese volumen.")
    recovery = data["morning_after_rpe_7_plus"]
    for key, label, unit in [("resting_hr", "FC en reposo", "lpm"), ("hrv_ms", "HRV", "ms")]:
        ref = recovery[key]
        if ref:
            lines.append(f"{label} tras esfuerzos ≥7/10 · {ref['median']:g} {unit} ({ref['n']} mañanas)")
    sleep = data["feel_by_sleep_min"]
    if sleep:
        for key, label in [("below", "Menos de"), ("at_or_above", "Desde")]:
            counts = sleep[key]["feel_counts"]
            if counts:
                good = counts.get("bien", 0) + counts.get("muy bien", 0)
                lines.append(f"{label} {_duration(sleep['median'])} de sueño · sensación buena o muy buena en {good}/{sum(counts.values())} salidas.")
    temp = data["temperature_at_similar_hr"]
    change = temp["warmer_minus_cooler_s_km"]
    if change is not None:
        lines.append(f"Con al menos 5 °C más a FC similar · {change:+.1f} s/km ({temp['pairs']} pares)")
    else:
        lines.append(f"Temperatura · {temp['pairs']} pares comparables, se necesitan 3.")
    lines.append("\nSon asociaciones. Cada franja requiere 3 salidas y cada referencia de descanso habitual, 14 noches.")
    return "\n".join(lines)
