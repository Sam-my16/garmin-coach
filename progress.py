"""Evolución de running en dos períodos consecutivos de igual duración."""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections import Counter
from datetime import date, datetime, timedelta
from statistics import median

import charts
import garmin_core
import plan_history
import strength
import training_history as history

log = logging.getLogger(__name__)
_lock = threading.Lock()
DAY = timedelta(days=1)
PROFILE_DAYS = 90
TOOL_SPEC = {
    "type": "function",
    "function": {
        "name": "running_progress",
        "description": (
            "Evolución de running. Compara las últimas N semanas con las N anteriores "
            "en km, ritmo, FC, esfuerzo percibido (RPE), sensaciones, sueño y HRV. Los cambios son reciente "
            "menos anterior. Informá pares, cobertura y límites relevantes."
        ),
        "parameters": {"type": "object", "properties": {
            "weeks": {"type": "integer", "minimum": 2, "maximum": 12, "default": 4}
        }},
    },
}


def _activity(a):
    day = date.fromisoformat(a["startTimeLocal"][:10]).isoformat()
    km = (a.get("distance") or 0) / 1000
    seconds = a.get("movingDuration") or a.get("duration")
    return {
        "date": day, "sport": (a.get("activityType") or {}).get("typeKey") or "",
        "workout_id": a.get("workoutId"), "km": km, "seconds": seconds,
        "pace": seconds / km if km > 0 and seconds else None,
        "hr": a.get("averageHR"), "gain": a.get("elevationGain"),
        "load": a.get("activityTrainingLoad"),
    }


def _refresh(db, start, today, force=False):
    # La cobertura incluye días sin salidas. Una descarga incompleta nunca la amplía.
    previous = history.read(db, "sync", date.min, date.max).get("activities")
    since = start
    if previous and previous["start"] <= str(start) and previous["end"] <= str(today):
        last = date.fromisoformat(previous["end"])
        fresh = datetime.now() - datetime.fromisoformat(previous["updated"]) < timedelta(minutes=10)
        if fresh and last == today and not force:
            return previous
        since = max(start, last - 2 * DAY)
    raw = garmin_core._call(garmin_core.get_client(), "get_activities_by_date", str(since), str(today))
    if not isinstance(raw, list):
        raise garmin_core.GarminDataError("respuesta de actividades incompleta")
    entries = []
    for item in raw:
        if not item.get("activityId") or not item.get("startTimeLocal"):
            raise garmin_core.GarminDataError("actividad sin identificador o fecha")
        activity = _activity(item)
        if str(since) <= activity["date"] <= str(today):
            entries.append((item["activityId"], activity["date"], activity))
    sync = {"start": str(since), "end": str(today), "updated": datetime.now().isoformat(timespec="seconds")}
    if previous and previous["end"] >= str(since - DAY):
        sync["start"] = min(previous["start"], str(since))
    with db:
        db.execute("DELETE FROM history WHERE kind='activity' AND day BETWEEN ? AND ?", (str(since), str(today)))
        history.write(db, "activity", entries)
        history.write(db, "sync", [("activities", str(today), sync)])
    return sync


def enrich_runs(limit):
    """Completar detalles faltantes, con un máximo de consultas por ejecución."""
    today = date.today()
    with history.database() as db:
        runs = history.read(db, "activity", today - 167 * DAY, today)
        weather = history.read(db, "weather", today - 167 * DAY, today)
        laps = history.read(db, "laps", today - 167 * DAY, today)
    client = garmin_core.get_client()
    pending = sorted(reversed(runs.items()), key=lambda item: item[0] in laps)
    for key, run in pending:
        if "running" not in run["sport"] or key in weather and key in laps:
            continue
        if limit <= 0:
            break
        limit -= 1
        day = run["date"]
        if key not in weather:
            conditions = garmin_core._activity_weather(client, key)
            if conditions:
                history.archive("weather", [(key, day, conditions)])
        if key not in laps:
            try:
                result = garmin_core._call(client, "get_activity_splits", key) or {}
            except garmin_core.GarminDataError:
                log.warning("No pude descargar vueltas, reintento en la próxima sincronización")
                break
            splits = [garmin_core._lap(i, lap) for i, lap in enumerate(result.get("lapDTOs") or [], 1)]
            if splits:
                history.archive("laps", [(key, day, splits)])


def sync_feedback(limit, days=168):
    """Importar puntuaciones y la noche previa. Releer días recientes por ediciones."""
    today = date.today()
    start = today - (days - 1) * DAY
    with history.database() as db:
        runs = history.read(db, "activity", start, today)
        ratings = history.read(db, "feedback", start, today)
        nights = history.read(db, "sleep", start, today)
    checked = set()
    for key, run in reversed(runs.items()):
        if limit <= 0:
            break
        day = run["date"]
        if "running" not in run["sport"]:
            continue
        recent = day >= str(today - 2 * DAY)
        if key in ratings and not recent and day in nights:
            continue
        limit -= 1
        client = garmin_core.get_client()
        if key not in ratings or recent:
            garmin_core.activity_feedback(client, key, day)
        if day not in nights and day not in checked:
            checked.add(day)
            try:
                garmin_core.sleep(day, client=client)
            except garmin_core.GarminDataError:
                log.warning("No se pudo leer la noche del %s", day)


def sync_nights(limit=5):
    """Incluir descansos y noches posteriores a entrenamientos, aunque no se corra."""
    today = date.today()
    with history.database() as db:
        nights = history.read(db, "sleep", today - PROFILE_DAYS * DAY, today)
    missing = [today - i * DAY for i in range(2, PROFILE_DAYS + 1)
               if str(today - i * DAY) not in nights]
    for day in missing[:limit]:
        try:
            garmin_core.sleep(str(day))
        except garmin_core.GarminDataError:
            log.warning("No pude completar el histórico de sueño del %s", day)
            break


def daily_sync(force=False):
    today = date.today()
    with _lock, history.database() as db:
        _refresh(db, today - PROFILE_DAYS * DAY, today, force)
        plans = plan_history._load()
        history.write(db, "plan", [(key, item.get("date"), item) for key, item in plans.items()])
        rows = strength._read_log()
        db.execute("DELETE FROM history WHERE kind='strength'")
        history.write(db, "strength", [(r["date"] + "|" + r["exercise"], r["date"], r) for r in rows])
    # Repasar ayer permite recuperar una noche aún incompleta al arrancar el bot.
    for day in (today - DAY, today):
        garmin_core.sleep(str(day))
    enrich_runs(5)
    sync_feedback(10)
    sync_nights()


def _lap_metrics(laps):
    # Un bloque activo puede estar partido en varios autolaps. Unirlos antes
    # de medir la dispersión entre repeticiones de distancia parecida.
    blocks = []
    active = False
    for lap in laps:
        if lap.get("intensity") != "ACTIVE":
            active = False
            continue
        if not active:
            blocks.append([0, 0])
        active = True
        blocks[-1][0] += lap["distance_m"] or 0
        blocks[-1][1] += lap["time_s"] or 0
    if len(blocks) >= 3:
        distances = [d for d, _ in blocks]
        if min(distances) >= 100 and max(distances) <= min(distances) * 1.1 and all(t for _, t in blocks):
            paces = [1000 * t / d for d, t in blocks]
            return {"reps": len(blocks), "rep_m": round(median(distances)),
                    "pace_range_s_km": round(max(paces) - min(paces), 1)}
        return {}
    # Deriva aproximada sólo en rodajes largos y parejos. Ponderar la FC
    # por tiempo, dividiendo proporcionalmente la vuelta que cruza la mitad.
    if len(laps) < 4 or any(not lap["avg_hr"] or not lap["pace_s_per_km"] or
                           lap.get("intensity") in ("REST", "RECOVERY") for lap in laps):
        return {}
    paces = [lap["pace_s_per_km"] for lap in laps]
    total = sum(lap["time_s"] for lap in laps)
    if total < 2400 or max(paces) > 1.1 * min(paces):
        return {}
    remaining = total / 2
    first = second = 0
    for lap in laps:
        seconds = min(remaining, lap["time_s"])
        first += seconds * lap["avg_hr"]
        second += (lap["time_s"] - seconds) * lap["avg_hr"]
        remaining -= seconds
    return {"hr_drift_pct": round(100 * (second / first - 1), 1)}


def _intervals(laps):
    types = {lap.get("intensity") for lap in laps}
    return ("ACTIVE" in types and bool(types & {"REST", "RECOVERY"})) if laps else None


def _same_terrain(a, b):
    if a["sport"] != b["sport"] or a["intervals"] != b["intervals"]:
        return False
    if max(a["km"], b["km"]) > 1.2 * min(a["km"], b["km"]) + 1e-9:
        return False
    return abs(a["gain"] / a["km"] - b["gain"] / b["km"]) <= 3


def _similar(a, b):
    return _same_terrain(a, b) and (
        a["temp"] is None or b["temp"] is None or abs(a["temp"] - b["temp"]) <= 5
    )


def _eligible(run):
    return (run["seconds"] or 0) >= 1200 and run["km"] > 0 and (run["hr"] or 0) > 0 and run["gain"] is not None


def reference(rows, key, minimum=3):
    values = [r[key] for r in rows if r.get(key) is not None and r[key] > 0]
    if len(values) < minimum:
        return None
    return {"median": round(median(values), 1), "n": len(values)}


def session_context(activity):
    try:
        return _session_context(activity)
    except (sqlite3.Error, OSError, TypeError, ValueError, KeyError):
        log.warning("No pude recuperar el contexto histórico", exc_info=True)
        return {}


def _session_context(activity):
    """Última salida de características similares guardada antes de la consultada."""
    day = date.fromisoformat(activity["start"][:10])
    start = day - 168 * DAY
    with history.database() as db:
        runs = history.read(db, "activity", start, day - DAY)
        laps = history.read(db, "laps", start, day - DAY)
        weather = history.read(db, "weather", start, day - DAY)
        feedback = history.read(db, "feedback", start, day - DAY)
        nights = history.read(db, "sleep", start, day)
    result = {"prior_night": nights.get(str(day))}
    if not result["prior_night"]:
        try:
            result["prior_night"] = garmin_core.sleep(str(day))
        except (garmin_core.GarminAuthError, garmin_core.GarminDataError):
            pass
    current = {
        "sport": activity["type"], "km": activity["distance_km"],
        "hr": activity["avg_hr"], "seconds": activity["moving_time_min"] * 60,
        "temp": (activity["weather"] or {}).get("temp_c"), "gain": activity["elevation_gain_m"],
        "intervals": _intervals(activity["laps"]),
    }
    if not _eligible(current):
        return result
    current["pace"] = current["seconds"] / current["km"]
    similar = []
    for key, run in reversed(runs.items()):
        if not _eligible(run):
            continue
        run["temp"] = weather.get(key, {}).get("temp_c")
        run["intervals"] = _intervals(laps.get(key, []))
        if not _similar(current, run):
            continue
        if "previous_similar" not in result:
            result["previous_similar"] = {
                "date": run["date"], "km": round(run["km"], 2), "avg_hr": run["hr"],
                "pace_s_per_km": round(run["pace"], 1), "temp_c": run["temp"],
                "gain_m": run["gain"], **feedback.get(key, {}),
            }
        if run["date"] >= str(day - PROFILE_DAYS * DAY) and current["temp"] is not None and run["temp"] is not None:
            similar.append({**run, **feedback.get(key, {})})
    same_pace = [r for r in similar if abs(r["pace"] - current["pace"]) <= 10]
    same_hr = [r for r in similar if abs(r["hr"] - current["hr"]) <= 3]
    result["personal_reference_90d"] = {
        "hr_at_similar_pace": reference(same_pace, "hr"),
        "rpe_at_similar_pace": reference(same_pace, "rpe"),
        "pace_s_km_at_similar_hr": reference(same_hr, "pace"),
    }
    return result


def _compare(before, after, control, tolerance, measure):
    """Emparejar primero las salidas más similares, sin repetirlas en un indicador."""
    candidates = []
    for i, a in enumerate(before):
        for j, b in enumerate(after):
            if not _similar(a, b) or a.get(measure) is None or b.get(measure) is None:
                continue
            distance = max(a["km"], b["km"]) / min(a["km"], b["km"]) - 1
            gain = abs(a["gain"] / a["km"] - b["gain"] / b["km"])
            difference = abs(a[control] - b[control])
            if difference > tolerance:
                continue
            candidates.append((difference / tolerance + distance / 0.2 + gain / 3, i, j))
    used_before, used_after = set(), set()
    changes = []
    with_weather = 0
    for _, i, j in sorted(candidates):
        if i in used_before or j in used_after:
            continue
        used_before.add(i)
        used_after.add(j)
        a, b = before[i], after[j]
        changes.append(b[measure] - a[measure])
        if a["temp"] is not None and b["temp"] is not None:
            with_weather += 1
    return {"pairs": len(changes), "pairs_with_temperature": with_weather,
            "median_change": round(median(changes), 1) if len(changes) >= 3 else None}


def _ratings(rows):
    values = [r["rpe"] for r in rows if r.get("rpe") is not None]
    feels = Counter(r["feel"] for r in rows if r.get("feel") in garmin_core.FEEL.values())
    return {"rpe_count": len(values), "median_rpe": median(values) if values else None,
            "feel_counts": dict(feels)}


def _recovery(rows, key):
    known = [r for r in rows if r.get(key) and (r.get("rpe") is not None or r.get("feel"))]
    if len(known) < 6:
        return None
    middle = median(r[key] for r in known)
    low = [r for r in known if r[key] < middle]
    high = [r for r in known if r[key] >= middle]
    if min(len(low), len(high)) < 3:
        return None
    return {"median": middle, "below": _ratings(low), "at_or_above": _ratings(high)}


def _report(db, weeks, end, sync, stale):
    start = end - (14 * weeks - 1) * DAY
    if str(start) < sync["start"]:
        return {"error": "El historial local no cubre ese período. Reintentá cuando Garmin esté disponible."}
    split = start + 7 * weeks * DAY
    activities = history.read(db, "activity", start, end)
    weather = history.read(db, "weather", start, end)
    laps = history.read(db, "laps", start, end)
    feedback = history.read(db, "feedback", start, end)
    nights = history.read(db, "sleep", start, end)
    by_week = [[] for _ in range(2 * weeks)]
    sessions = []
    weeks_km = [{"start": str(start + 7 * i * DAY), "km": 0.0, "runs": 0} for i in range(2 * weeks)]
    before, after = [], []
    for key, run in activities.items():
        if "running" not in run["sport"] or run["km"] <= 0:
            continue
        day = date.fromisoformat(run["date"])
        index = (day - start).days // 7
        week = weeks_km[index]
        run.update(feedback.get(key, {}))
        night = nights.get(run["date"], {})
        run["sleep_min"] = night.get("total_sleep_min")
        run["hrv"] = night.get("avg_overnight_hrv")
        by_week[index].append(run)
        week["km"] += run["km"]
        week["runs"] += 1
        splits = laps.get(key, [])
        metrics = _lap_metrics(splits)
        if metrics:
            sessions.append({"date": run["date"], **metrics})
        if not _eligible(run):
            continue
        run["temp"] = weather.get(key, {}).get("temp_c")
        run["intervals"] = _intervals(splits)
        group = before if day < split else after
        group.append(run)
    for week, rows in zip(weeks_km, by_week):
        week["km"] = round(week["km"], 2)
        week.update(_ratings(rows))
        if rows and all(r["load"] is not None for r in rows):
            week["garmin_load"] = round(sum(r["load"] for r in rows), 1)
    all_runs = [r for rows in by_week for r in rows]
    return {
        "from": str(start), "recent_from": str(split), "to": str(end),
        "updated": sync["updated"], "offline": stale, "weekly": weeks_km,
        "lap_metrics": sessions,
        "ratings_before": _ratings([r for r in all_runs if r["date"] < str(split)]),
        "ratings_recent": _ratings([r for r in all_runs if r["date"] >= str(split)]),
        "ratings_by_prior_night": {k: _recovery(all_runs, k) for k in ("sleep_min", "hrv")},
        "rpe_change_at_similar_pace": _compare(before, after, "pace", 10, "rpe"),
        "pace_change_s_km_at_similar_hr": _compare(before, after, "hr", 3, "pace"),
        "hr_change_bpm_at_similar_pace": _compare(before, after, "pace", 10, "hr"),
        "criteria": "Mismo tipo, ≥20 min, sin mezclar series detectadas con rodajes. "
                    "Distancia hasta 20 % de diferencia, ascenso ±3 m/km, "
                    "FC ±3 lpm o ritmo ±10 s/km. Temperatura ±5 °C si ambas están disponibles. "
                    "Mínimo 3 pares por indicador. Comparación orientativa de promedios de sesión.",
    }


def running_progress(weeks=4):
    if not isinstance(weeks, int) or not 2 <= weeks <= 12:
        return {"error": "Elegí entre 2 y 12 semanas por período."}
    today = date.today()
    try:
        with _lock, history.database() as db:
            try:
                previous = history.read(db, "sync", date.min, date.max).get("activities")
                sync = _refresh(db, today - (weeks * 14 - 1) * DAY, today)
            except (garmin_core.GarminAuthError, garmin_core.GarminDataError):
                sync = history.read(db, "sync", date.min, date.max).get("activities")
                if not sync:
                    return {"error": "No pude consultar Garmin y todavía no hay historial local."}
                return _report(db, weeks, date.fromisoformat(sync["end"]), sync, True)
            if sync != previous:
                sync_feedback(5, weeks * 14)
            return _report(db, weeks, today, sync, False)
    except (OSError, sqlite3.Error, KeyError, ValueError, TypeError):
        log.exception("Error al calcular el progreso")
        return {"error": "No pude procesar el historial de entrenamiento."}


def render(weeks):
    report = running_progress(weeks)
    if "error" in report:
        return report["error"], []
    series = report["weekly"]
    lines = [f"Running · {report['from']} al {report['to']}"]
    if report["offline"]:
        lines.append("Garmin sin conexión. Última copia local del " + report["updated"].replace("T", " "))
    for label, period, ratings in [
        ("Antes", series[:weeks], report["ratings_before"]),
        ("Desde " + report["recent_from"], series[weeks:], report["ratings_recent"]),
    ]:
        lines.append(f"{label} · {sum(w['km'] for w in period):.1f} km en {sum(w['runs'] for w in period)} salidas")
        if ratings["rpe_count"]:
            lines.append(f"Esfuerzo mediano {ratings['median_rpe']:g}/10 en {ratings['rpe_count']} salidas.")
        if ratings["feel_counts"]:
            counts = ratings["feel_counts"]
            lines.append("Sensaciones · " + ", ".join(f"{name} ({counts[name]})" for name in garmin_core.FEEL.values() if name in counts))
    for key, label, unit in [
        ("pace_change_s_km_at_similar_hr", "Ritmo a FC similar", "s/km"),
        ("hr_change_bpm_at_similar_pace", "FC a ritmo similar", "lpm"),
        ("rpe_change_at_similar_pace", "Esfuerzo a ritmo similar", "puntos de RPE"),
    ]:
        metric = report[key]
        value = metric["median_change"]
        change = f"{value:+.1f} {unit}" if value is not None else "faltan pares (mínimo 3)"
        lines.append(f"{label} · {change}. Pares comparables: {metric['pairs']}, con temperatura: {metric['pairs_with_temperature']}.")
    for session in reversed(report["lap_metrics"]):
        if "hr_drift_pct" in session:
            lines.append(f"{session['date']} · FC entre mitades a ritmo parejo: {session['hr_drift_pct']:+.1f} %.")
            break
    for session in reversed(report["lap_metrics"]):
        if "reps" in session:
            lines.append(f"{session['date']} · {session['reps']} × {session['rep_m']} m. "
                         f"Diferencia entre la más rápida y la más lenta: {session['pace_range_s_km']} s/km.")
            break
    lines.append("Cada indicador usa sus propios pares. El cambio es la mediana de las diferencias entre salidas recientes y anteriores.")
    lines.append(report["criteria"])
    images = []
    if any(w["km"] for w in series):
        images.append(charts.render_chart(
            title="Kilómetros por semana", kind="bar", y_label="km",
            subtitle="Cada fecha marca el inicio de un bloque de 7 días",
            x_labels=[date.fromisoformat(w["start"]).strftime("%d/%m") for w in series],
            series=[{"name": "Running", "values": [w["km"] for w in series]}],
        ))
    return "\n".join(lines), images
