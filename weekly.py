"""Evaluación semanal: lo planificado por el entrenador contra lo hecho.

`week_review` junta en una sola llamada (consultas a Garmin en paralelo):
- cumplimiento: sesiones del plan hechas (actividad con `workoutId`), no
  hechas (siguen agendadas en un día pasado), pendientes y extras;
- cada actividad con sus métricas, el RPE y la sensación que cargó el atleta,
  y lo que pedía el plan (de plan_history, porque TrainingPeaks borra de
  Garmin la sesión al completarla);
- carga: km, tiempo por zonas de FC y carga de la semana contra las 4 anteriores;
- recuperación: sueño, FC en reposo y HRV de cada día.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any, Optional

import garmin_core
import plan_history
import strength

TREND_WEEKS = 4
_FEEL = {0: "muy mal", 25: "mal", 50: "normal", 75: "bien", 100: "muy bien"}


def _monday(week: Optional[str]) -> date:
    today = date.today()
    if week in (None, "", "this", "current", "actual"):
        d = today
    elif week in ("last", "previous", "pasada", "anterior"):
        d = today - timedelta(days=7)
    else:
        try:
            d = date.fromisoformat(str(week))
        except ValueError as exc:
            raise ValueError(f"semana inválida: {week!r} (usá 'this', 'last' o 'YYYY-MM-DD')") from exc
    return d - timedelta(days=d.weekday())


def _is_run(a: dict) -> bool:
    return "running" in (garmin_core._dig(a, "activityType", "typeKey") or "")


def _day(a: dict) -> str:
    return (a.get("startTimeLocal") or "")[:10]


def _pace(a: dict) -> Optional[str]:
    secs = a.get("movingDuration") or a.get("duration")
    return garmin_core._pace(secs, a.get("distance"))[1] if _is_run(a) else None


def _title_from_name(name: str) -> str:
    # "Buenos Aires City - 6 x 600mts" -> "6 x 600mts"
    return name.split(" - ", 1)[1] if " - " in name else name


def _summary(a: dict) -> dict:
    zones = {f"z{z}": garmin_core._round((a.get(f"hrTimeInZone_{z}") or 0) / 60) for z in range(1, 6)}
    return {
        "date": _day(a),
        "name": a.get("activityName"),
        "type": garmin_core._dig(a, "activityType", "typeKey"),
        "distance_km": garmin_core._round((a.get("distance") or 0) / 1000, 2),
        "time_min": garmin_core._round((a.get("movingDuration") or a.get("duration") or 0) / 60, 0),
        "avg_pace": _pace(a),
        "avg_hr": a.get("averageHR"),
        "max_hr": a.get("maxHR"),
        "training_load": garmin_core._round(a.get("activityTrainingLoad"), 0),
        "aerobic_te": garmin_core._round(a.get("aerobicTrainingEffect")),
        "anaerobic_te": garmin_core._round(a.get("anaerobicTrainingEffect")),
        "hr_zone_min": zones if any(zones.values()) else None,
    }


def _feedback(client: Any, activity_id: Any) -> dict:
    """RPE y sensación que carga el atleta al terminar (y el cumplimiento de Garmin)."""
    try:
        s = (client.get_activity(activity_id) or {}).get("summaryDTO") or {}
    except Exception:  # noqa: BLE001 - es un dato opcional
        return {}
    out: dict[str, Any] = {}
    if isinstance(s.get("directWorkoutRpe"), (int, float)):
        out["rpe"] = round(s["directWorkoutRpe"] / 10, 1)
    if isinstance(s.get("directWorkoutFeel"), (int, float)):
        out["feel"] = _FEEL.get(s["directWorkoutFeel"], s["directWorkoutFeel"])
    if s.get("directWorkoutComplianceScore") is not None:
        out["garmin_compliance"] = s["directWorkoutComplianceScore"]
    return out


def _recovery_day(client: Any, day: str) -> dict:
    try:
        s = garmin_core.sleep(day, client=client)
    except garmin_core.GarminDataError:
        return {"date": day}
    mins = s.get("total_sleep_min")
    return {
        "date": day,
        "sleep_score": s.get("sleep_score"),
        "sleep_h": round(mins / 60, 1) if isinstance(mins, (int, float)) else None,
        "resting_hr": s.get("resting_hr"),
        "hrv": s.get("avg_overnight_hrv"),
    }


def _avg(values: list[Any]) -> Any:
    nums = [v for v in values if isinstance(v, (int, float))]
    return round(sum(nums) / len(nums), 1) if nums else None


def week_review(week: Optional[str] = None, *, client: Any = None) -> dict:
    client = client or garmin_core.get_client()
    mon = _monday(week)
    sun = mon + timedelta(days=6)
    today = date.today()
    last_day = min(sun, today)
    if mon > today:
        raise ValueError("esa semana todavía no empezó")
    days = [(mon + timedelta(days=i)).isoformat() for i in range((last_day - mon).days + 1)]
    trend_start = mon - timedelta(days=7 * TREND_WEEKS)

    with ThreadPoolExecutor(max_workers=8) as pool:
        f_acts = pool.submit(garmin_core._call, client, "get_activities_by_date",
                             trend_start.isoformat(), sun.isoformat())
        # Lee lo que sigue agendado en la semana (y lo guarda en plan_history).
        f_plan = pool.submit(garmin_core.planned_workouts, mon.isoformat(), 7, client=client)
        f_rec = [pool.submit(_recovery_day, client, d) for d in days]
        f_hrv = pool.submit(garmin_core.hrv, last_day.isoformat(), client=client)

        acts = f_acts.result() or []
        week_acts = [a for a in acts if mon.isoformat() <= _day(a) <= sun.isoformat()]
        week_acts.sort(key=lambda a: a.get("startTimeLocal") or "")
        f_fb = {
            a["activityId"]: pool.submit(_feedback, client, a["activityId"])
            for a in week_acts if a.get("workoutId") or _is_run(a)
        }
        f_str = {
            a["activityId"]: pool.submit(strength.exercises, client, a["activityId"])
            for a in week_acts if strength.is_strength(a)
        }
        plan = f_plan.result()
        recovery = [f.result() for f in f_rec]
        try:
            hrv_now = f_hrv.result()
        except garmin_core.GarminDataError:
            hrv_now = {}
        feedback = {aid: f.result() for aid, f in f_fb.items()}
        lifts = {aid: f.result() for aid, f in f_str.items()}

    # --- Sesiones del plan hechas, y extras --------------------------------
    done, extras = [], []
    for a in week_acts:
        s = _summary(a)
        s.update(feedback.get(a.get("activityId"), {}))
        if a.get("activityId") in lifts:
            s["exercises_detected"] = lifts[a["activityId"]]
        wid = a.get("workoutId")
        if wid:
            planned = plan_history.get(wid) or {}
            done.append({
                "planned_title": planned.get("title") or _title_from_name(a.get("activityName") or ""),
                "planned_steps": planned.get("steps"),
                "planned_km": planned.get("est_distance_km"),
                "planned_min": planned.get("est_duration_min"),
                "planned_detail": "guardado" if planned else "solo el título (TrainingPeaks borró el detalle)",
                "done": s,
            })
        else:
            extras.append(s)

    # --- Agendadas que siguen en el calendario ------------------------------
    missed, pending = [], []
    for w in plan.get("workouts", []):
        item = {k: w.get(k) for k in ("date", "title", "est_distance_km", "est_duration_min", "steps")}
        if (w.get("date") or "") < today.isoformat():
            # ¿La hizo otro día sin vincularla? Extras de ese día o de los vecinos.
            wd = date.fromisoformat(w["date"])
            near = {(wd + timedelta(days=k)).isoformat() for k in (-1, 0, 1)}
            item["unlinked_activities_near"] = [
                f"{e['date']} {e['type']} {e['distance_km']} km" for e in extras if e["date"] in near
            ]
            missed.append(item)
        else:
            pending.append(item)

    # --- Totales y tendencia ------------------------------------------------
    def totals(items: list[dict]) -> dict:
        runs = [a for a in items if _is_run(a)]
        zone = {z: sum((a.get(f"hrTimeInZone_{z}") or 0) for a in runs) / 60 for z in range(1, 6)}
        ztot = sum(zone.values())
        return {
            "run_km": garmin_core._round(sum((a.get("distance") or 0) for a in runs) / 1000, 1),
            "runs": len(runs),
            "run_time_min": garmin_core._round(sum((a.get("movingDuration") or a.get("duration") or 0) for a in runs) / 60, 0),
            "all_activities": len(items),
            "training_load": garmin_core._round(sum((a.get("activityTrainingLoad") or 0) for a in items), 0),
            "run_zone_pct": {
                "easy_z1_z2": round(100 * (zone[1] + zone[2]) / ztot) if ztot else None,
                "moderate_z3": round(100 * zone[3] / ztot) if ztot else None,
                "hard_z4_z5": round(100 * (zone[4] + zone[5]) / ztot) if ztot else None,
            },
        }

    trend = []
    for k in range(TREND_WEEKS, 0, -1):
        ws = mon - timedelta(days=7 * k)
        we = ws + timedelta(days=6)
        t = totals([a for a in acts if ws.isoformat() <= _day(a) <= we.isoformat()])
        trend.append({"week_start": ws.isoformat(), "run_km": t["run_km"], "runs": t["runs"],
                      "training_load": t["training_load"]})

    planned_km_known = [x["planned_km"] for x in done if x.get("planned_km")] + \
        [x["est_distance_km"] for x in missed + pending if x.get("est_distance_km")]

    return {
        "week": {
            "from": mon.isoformat(),
            "to": sun.isoformat(),
            "status": "completa" if sun < today else f"en curso (hasta hoy {today.isoformat()})",
        },
        "compliance": {
            "planned_sessions": len(done) + len(missed) + len(pending),
            "done": len(done),
            "missed": len(missed),
            "pending": len(pending),
            "extra_activities": len(extras),
            "planned_km_known": round(sum(planned_km_known), 1) if planned_km_known else None,
            "note": (
                "planned_km_known suma sólo las sesiones con distancia estimada; las "
                "definidas por tiempo (p. ej. Carrera Lenta 50') no suman."
            ),
        },
        "plan_sessions_done": done,
        "plan_sessions_missed": missed,
        "plan_sessions_pending": pending,
        "extra_activities": extras,
        "totals": totals(week_acts),
        "previous_weeks": trend,
        "recovery": {
            "days": recovery,
            "avg_sleep_h": _avg([r.get("sleep_h") for r in recovery]),
            "avg_sleep_score": _avg([r.get("sleep_score") for r in recovery]),
            "avg_resting_hr": _avg([r.get("resting_hr") for r in recovery]),
            "avg_hrv": _avg([r.get("hrv") for r in recovery]),
            "hrv_baseline": [hrv_now.get("baseline_low"), hrv_now.get("baseline_high")],
            "hrv_status": hrv_now.get("status"),
        },
        "generated_at": datetime.now().isoformat(timespec="minutes"),
    }


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "week_review",
        "description": (
            "Evaluación de una semana (lunes a domingo) en una sola llamada: "
            "cumplimiento del plan del entrenador (sesiones hechas, no hechas, "
            "pendientes y actividades extra), cada sesión con lo que pedía el plan, "
            "métricas, RPE y sensación que cargó el atleta; totales (km, carga, "
            "% de tiempo por zonas de FC), las 4 semanas anteriores y la "
            "recuperación diaria (sueño, FC en reposo, HRV). Usala para evaluar "
            "una semana o el cumplimiento del plan; para el detalle por vueltas de "
            "una sesión clave usá además activity_detail."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "week": {
                    "type": "string",
                    "description": "'this' (en curso), 'last' (la pasada) o cualquier fecha 'YYYY-MM-DD' de esa semana. Default: this.",
                }
            },
        },
    },
}
