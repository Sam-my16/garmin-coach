"""Indicadores descriptivos de fatiga bajo pedido, sobre el historial personal."""

import logging
import sqlite3
from datetime import date
from statistics import median, quantiles

import garmin_core
import progress
from progress import DAY
import training_history as history

TOOL_SPEC = {
    "type": "function",
    "function": {
        "name": "fatigue_review",
        "description": (
            "Señales de fatiga en los últimos 7 días frente a los 83 previos. "
            "Incluye carga de todos los deportes, sueño, HRV, FC, RPE, ritmo y sensaciones. "
            "Explicá las señales y los datos faltantes. Es una referencia orientativa."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}

NIGHT_METRICS = {
    "avg_overnight_hrv": ("HRV", "ms", "cardíaco"),
    "resting_hr": ("FC en reposo", "lpm", "cardíaco"),
    "total_sleep_min": ("Duración del sueño", "min", "sueño"),
    "sleep_score": ("Puntuación de sueño", "/100", "sueño"),
}


def _night_trend(nights, key, end):
    split = str(end - 6 * DAY)
    valid = {day: row[key] for day, row in nights.items() if (row.get(key) or 0) > 0}
    base = [value for day, value in valid.items() if day < split]
    recent = [value for day, value in valid.items() if day >= split]
    result = {"n": len(recent), "baseline_n": len(base), "today": valid.get(str(end))}
    if len(base) < 14 or len(recent) < 5:
        return result
    low, _, high = quantiles(base, n=4, method="inclusive")
    adverse = [day for day, value in valid.items() if day >= split and
               (value > high if key == "resting_hr" else value < low)]
    return {**result, "recent": median(recent), "baseline": median(base),
            "adverse_nights": len(adverse), "today_adverse": str(end) in adverse,
            "threshold": high if key == "resting_hr" else low}


def _load(activities, end, sync):
    loads = {}
    for days in (7, 28, 90):
        start = str(end - (days - 1) * DAY)
        rows = [a["load"] for a in activities.values() if a["date"] >= start]
        if sync["start"] > start or None in rows:
            loads[days] = None
        else:
            loads[days] = round(sum(rows), 1)
    return loads


def _running(db, activities, start, end):
    ratings = history.read(db, "feedback", start, end)
    weather = history.read(db, "weather", start, end)
    laps = history.read(db, "laps", start, end)
    scores = {label: value for value, label in garmin_core.FEEL.items()}
    before, after = [], []
    usual, recent = [], []
    for key, run in activities.items():
        if "running" not in run["sport"] or run["km"] <= 0:
            continue
        this_week = run["date"] >= str(end - 6 * DAY)
        run.update(ratings.get(key, {}))
        if run.get("feel") in scores:
            group = recent if this_week else usual
            group.append(scores[run["feel"]])
        if not progress._eligible(run) or not laps.get(key):
            continue
        run["intervals"] = progress._intervals(laps[key])
        run["temp"] = weather.get(key, {}).get("temp_c")
        if run["temp"] is not None:
            group = after if this_week else before
            group.append(run)
    feel = {"n": len(recent), "baseline_n": len(usual)}
    if len(recent) >= 3 and len(usual) >= 6:
        typical = median(usual)
        feel.update(recent=median(recent), baseline=typical, below=sum(v < typical for v in recent))
    return {
        "feel": feel,
        "rpe_at_similar_pace": progress._compare(before, after, "pace", 10, "rpe"),
        "pace_s_km_at_similar_hr": progress._compare(before, after, "hr", 3, "pace"),
    }


def _assessment(nights, running):
    # Evitar contar dos veces señales relacionadas, p. ej. duración y score de sueño.
    sustained, available, today = set(), set(), []
    for key, trend in nights.items():
        label, _, group = NIGHT_METRICS[key]
        if "recent" not in trend:
            continue
        available.add(group)
        if trend["adverse_nights"] >= 4:
            sustained.add(group)
        if trend["today_adverse"]:
            today.append(label)
    feel = running["feel"]
    if "recent" in feel:
        available.add("percepción")
        if feel["below"] > feel["n"] / 2:
            sustained.add("percepción")
    for key, group, threshold in [("rpe_at_similar_pace", "percepción", 1),
                                  ("pace_s_km_at_similar_hr", "rendimiento", 10)]:
        change = running[key]["median_change"]
        if change is not None:
            available.add(group)
            if change >= threshold:
                sustained.add(group)
    if len(sustained) >= 2:
        status = "Varias señales sostenidas compatibles con fatiga"
    elif len(available) < 2:
        status = "Datos insuficientes para evaluar la tendencia"
    elif sustained:
        status = "Cambio sostenido en un solo grupo de indicadores"
    elif today:
        status = "Cambios el último día sin una tendencia sostenida"
    else:
        status = "Sin señales sostenidas en los indicadores disponibles"
    return {"status": status, "sustained": sorted(sustained), "today_changes": today}


def _report(db, end, sync):
    start = end - 89 * DAY
    activities = history.read(db, "activity", start, end)
    nights = history.read(db, "sleep", start, end)
    trends = {key: _night_trend(nights, key, end) for key in NIGHT_METRICS}
    running = _running(db, activities, start, end)
    return {
        "from": str(end - 6 * DAY), "to": str(end), "updated": sync["updated"],
        "nights": trends, "load_totals": _load(activities, end, sync),
        **running, **_assessment(trends, running),
    }


def fatigue_review():
    today = date.today()
    try:
        with progress._lock, history.database() as db:
            previous = history.read(db, "sync", date.min, date.max).get("activities")
            try:
                sync = progress._refresh(db, today - 89 * DAY, today)
            except (garmin_core.GarminAuthError, garmin_core.GarminDataError):
                if not previous:
                    return {"error": "No pude consultar Garmin y aún no hay historial local."}
                return {**_report(db, date.fromisoformat(previous["end"]), previous), "offline": True}
            if sync != previous:
                progress.sync_feedback(5, 90)
                progress.enrich_runs(3)
            if not history.read(db, "sleep", today, today):
                try:
                    garmin_core.sleep(str(today))
                except (garmin_core.GarminAuthError, garmin_core.GarminDataError):
                    pass
            return _report(db, today, sync)
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, garmin_core.GarminAuthError):
        logging.getLogger(__name__).exception("Error al evaluar la fatiga")
        return {"error": "No pude leer los indicadores de fatiga."}


def render():
    report = fatigue_review()
    if "error" in report:
        return report["error"]
    lines = [report["status"], f"{report['from']} al {report['to']}"]
    if report.get("offline"):
        lines.append("Sin conexión a Garmin. Copia del " + report["updated"].replace("T", " "))
    if report["sustained"]:
        lines.append("Cambios sostenidos · " + ", ".join(report["sustained"]))
    if report["today_changes"]:
        lines.append("Fuera de lo habitual el último día · " + ", ".join(report["today_changes"]))
    lines.append("\nMediana de 7 días vs. los 83 previos")
    for key, trend in report["nights"].items():
        label, unit, _ = NIGHT_METRICS[key]
        if "recent" not in trend:
            lines.append(f"{label} · faltan mediciones ({trend['n']}/5 recientes, {trend['baseline_n']}/14 previas como mínimo)")
            continue
        direction = "altas" if key == "resting_hr" else "bajas"
        lines.append(f"{label} · {trend['recent']:g} vs. {trend['baseline']:g} {unit} "
                     f"({trend['adverse_nights']}/{trend['n']} noches {direction})")
    loads = report["load_totals"]
    lines.append("\nCarga Garmin de todos los deportes")
    for days, total in loads.items():
        value = f"{total:g} puntos" if total is not None else "datos incompletos"
        lines.append(f"{days} días · {value}")
    if loads[28] and loads[7] is not None:
        lines.append(f"Últimos 7 días frente al promedio semanal de 28 días · {100 * (4 * loads[7] / loads[28] - 1):+.0f} %")
    lines.append("\nRunning · últimos 7 días frente a los 83 previos")
    for key, label, unit in [("rpe_at_similar_pace", "Esfuerzo a ritmo similar", "puntos"),
                             ("pace_s_km_at_similar_hr", "Ritmo a FC similar", "s/km")]:
        metric = report[key]
        change = metric["median_change"]
        value = f"{change:+g} {unit}" if change is not None else "se necesitan 3 pares"
        lines.append(f"{label} · {value} ({metric['pairs']} pares)")
    feel = report["feel"]
    if "below" in feel:
        lines.append(f"Sensaciones por debajo de tu mediana habitual en {feel['below']} de {feel['n']} salidas.")
    else:
        lines.append("Sensaciones · faltan puntuaciones para comparar.")
    lines.append("\nLas noches bajas o altas se cuentan fuera de tus cuartiles habituales. "
                 "Se necesitan 4 noches para marcar una tendencia y dos grupos con cambios "
                 "para señalar posible fatiga. Criterio orientativo del bot.")
    return "\n".join(lines)
