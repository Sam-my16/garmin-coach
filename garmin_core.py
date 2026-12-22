"""Núcleo compartido: envuelve Garmin Connect, persiste el token y expone
funciones tipadas que devuelven dicts limpios.

Lo usan tanto el bot de Telegram (`bot.py`) como el servidor MCP (`mcp_server.py`).

Login:
  - En un host desatendido NO se hace login con usuario/contraseña: se lee el
    token guardado en `GARMIN_TOKENS_DIR`. Si no existe o expiró, se lanza
    `GarminAuthError` con instrucciones.
  - El primer login (que puede pedir MFA) se hace una sola vez, localmente:
        python -m garmin_core --login
    y después se copia la carpeta de tokens al host.

CLI:
  python -m garmin_core --login      # login inicial interactivo (resuelve MFA)
  python -m garmin_core --selftest   # imprime resumen + sueño de hoy y ayer
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from dotenv import load_dotenv
from garminconnect import Garmin

import long_run
import plan_history
import training_history

# Rutas ancladas a la carpeta del proyecto: así funciona sin importar desde
# dónde se lance (p. ej. Claude Desktop arranca el MCP con un cwd cualquiera).
_HERE = Path(__file__).resolve().parent
load_dotenv(_HERE / ".env")

DEFAULT_TOKENS_DIR = str(_HERE / "garmin_tokens")


class GarminAuthError(RuntimeError):
    """El token no existe, es inválido o expiró y no se puede refrescar."""


class GarminDataError(RuntimeError):
    """Falló una llamada de datos a Garmin (no es un problema de auth)."""


# --------------------------------------------------------------------------- #
# Cliente / autenticación
# --------------------------------------------------------------------------- #

_CLIENT: Optional[Garmin] = None


def tokens_dir() -> str:
    return os.getenv("GARMIN_TOKENS_DIR", DEFAULT_TOKENS_DIR)


def _prompt_mfa() -> str:
    return input("Código MFA de Garmin (Enter si tu cuenta no usa MFA): ").strip()


TOKEN_FILE = "garmin_tokens.json"  # formato de garminconnect >= 0.3


def _has_token(path: str) -> bool:
    return (Path(path) / TOKEN_FILE).is_file()


def _resume_from_tokens(path: str) -> Garmin:
    # Sin credenciales a propósito: si el token no sirve, garminconnect falla
    # en vez de intentar un login con contraseña en un host desatendido.
    client = Garmin()
    client.login(path)  # carga el token y lo refresca si está por vencer
    return client


def _fresh_login(path: str, prompt_mfa: Callable[[], str]) -> Garmin:
    email = os.getenv("GARMIN_EMAIL")
    password = os.getenv("GARMIN_PASSWORD")
    if not email or not password:
        raise GarminAuthError(
            "No hay token guardado y faltan GARMIN_EMAIL / GARMIN_PASSWORD en el "
            "entorno para hacer el login inicial."
        )
    os.makedirs(path, exist_ok=True)
    client = Garmin(email, password, prompt_mfa=prompt_mfa)
    # Con tokenstore, garminconnect hace el login (con MFA) y guarda el token.
    client.login(path)
    if not _has_token(path):
        raise GarminAuthError(f"El login terminó pero no se guardó el token en '{path}'.")
    print(f"Token de Garmin guardado en '{path}'.")
    return client


def get_client(*, force: bool = False, allow_interactive_login: bool = False) -> Garmin:
    """Devuelve un cliente Garmin autenticado, cacheado a nivel módulo.

    - `force=True` descarta el cache y reintenta (útil tras un error de auth).
    - `allow_interactive_login=True` habilita el login con credenciales + MFA;
      sólo debe usarse desde el CLI local, nunca en el host.
    """
    global _CLIENT
    if _CLIENT is not None and not force:
        return _CLIENT

    path = tokens_dir()
    if _has_token(path):
        try:
            _CLIENT = _resume_from_tokens(path)
            return _CLIENT
        except Exception as exc:  # token corrupto / expirado / sin refresh
            if not allow_interactive_login:
                raise GarminAuthError(
                    f"El token en '{path}' no sirve ({exc}). Re-generalo localmente "
                    f"con:  python -m garmin_core --login   y copiá la carpeta al host."
                ) from exc
    elif not allow_interactive_login:
        raise GarminAuthError(
            f"No hay token en '{path}'. Generalo localmente con:  "
            f"python -m garmin_core --login   y copiá la carpeta al host."
        )

    _CLIENT = _fresh_login(path, _prompt_mfa)
    return _CLIENT


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _cdate(day: Optional[str | int] = None) -> str:
    """Normaliza `day` a 'YYYY-MM-DD'.

    Acepta: None/"today" -> hoy, "yesterday" -> ayer, un entero N -> hace N días,
    o directamente 'YYYY-MM-DD'.
    """
    if day is None or day == "today":
        return date.today().isoformat()
    if day == "yesterday":
        return (date.today() - timedelta(days=1)).isoformat()
    if isinstance(day, int):
        return (date.today() - timedelta(days=day)).isoformat()
    return str(day)


def _dig(obj: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def _call(client: Garmin, method: str, *args: Any) -> Any:
    try:
        return getattr(client, method)(*args)
    except Exception as exc:
        raise GarminDataError(f"{method}{args} falló: {exc}") from exc


def _round(value: Any, digits: int = 1) -> Any:
    return round(value, digits) if isinstance(value, (int, float)) else value


# --------------------------------------------------------------------------- #
# Funciones de datos (devuelven dicts JSON-serializables)
# --------------------------------------------------------------------------- #

def sleep(day: Optional[str | int] = None, *, client: Optional[Garmin] = None) -> dict:
    """Resumen de sueño de la noche que termina en `day` (default: hoy)."""
    client = client or get_client()
    cdate = _cdate(day)
    data = _call(client, "get_sleep_data", cdate) or {}
    dto = data.get("dailySleepDTO") or {}

    # El score real de Garmin está anidado; el 'sleepScore' plano casi nunca existe.
    score = (
        _dig(dto, "sleepScores", "overall", "value")
        or dto.get("sleepScore")
    )
    qualifier = _dig(dto, "sleepScores", "overall", "qualifierKey")

    def _min(seconds: Any) -> Any:
        return round(seconds / 60) if isinstance(seconds, (int, float)) else None

    result = {
        "date": cdate,
        "sleep_score": score,
        "quality": qualifier,
        "total_sleep_min": _min(dto.get("sleepTimeSeconds")),
        "deep_min": _min(dto.get("deepSleepSeconds")),
        "light_min": _min(dto.get("lightSleepSeconds")),
        "rem_min": _min(dto.get("remSleepSeconds")),
        "awake_min": _min(dto.get("awakeSleepSeconds")),
        "resting_hr": data.get("restingHeartRate"),
        "avg_overnight_hrv": data.get("avgOvernightHrv"),
        "body_battery_change": data.get("bodyBatteryChange"),
    }
    if dto:
        training_history.archive("sleep", [(cdate, cdate, result)])
    return result


def daily_summary(day: Optional[str | int] = None, *, client: Optional[Garmin] = None) -> dict:
    """Vista general del día: actividad, corazón, energía, y sueño de esa noche."""
    client = client or get_client()
    cdate = _cdate(day)
    stats = _call(client, "get_stats", cdate) or {}

    intense = None
    mod, vig = stats.get("moderateIntensityMinutes"), stats.get("vigorousIntensityMinutes")
    if isinstance(mod, (int, float)) or isinstance(vig, (int, float)):
        intense = (mod or 0) + (vig or 0)

    summary = {
        "date": cdate,
        "steps": stats.get("totalSteps"),
        "step_goal": stats.get("dailyStepGoal"),
        "distance_km": _round((stats.get("totalDistanceMeters") or 0) / 1000, 2),
        "floors_climbed": stats.get("floorsAscended"),
        "intense_minutes": intense,
        "calories_total": stats.get("totalKilocalories"),
        "calories_active": stats.get("activeKilocalories"),
        "resting_hr": stats.get("restingHeartRate"),
        "min_hr": stats.get("minHeartRate"),
        "max_hr": stats.get("maxHeartRate"),
        "body_battery_high": stats.get("bodyBatteryHighestValue"),
        "body_battery_low": stats.get("bodyBatteryLowestValue"),
        "avg_stress": stats.get("averageStressLevel"),
        "spo2_avg": stats.get("averageSpo2"),
    }

    try:
        s = sleep(day, client=client)
        summary["sleep_score"] = s.get("sleep_score")
        summary["total_sleep_min"] = s.get("total_sleep_min")
    except GarminDataError:
        summary["sleep_score"] = None
        summary["total_sleep_min"] = None

    return summary


def activities(limit: int = 5, *, client: Optional[Garmin] = None) -> dict:
    """Últimas `limit` actividades registradas."""
    client = client or get_client()
    limit = max(1, min(int(limit), 20))
    raw = _call(client, "get_activities", 0, limit) or []

    out = []
    for a in raw:
        dur_s = a.get("duration") or 0
        dist_m = a.get("distance") or 0
        pace = None
        if dist_m and dur_s:
            pace_s_per_km = dur_s / (dist_m / 1000)
            pace = f"{int(pace_s_per_km // 60)}:{int(pace_s_per_km % 60):02d}/km"
        out.append({
            "name": a.get("activityName"),
            "type": _dig(a, "activityType", "typeKey"),
            "start": a.get("startTimeLocal"),
            "distance_km": _round(dist_m / 1000, 2),
            "duration_min": _round(dur_s / 60, 1),
            "avg_hr": a.get("averageHR"),
            "max_hr": a.get("maxHR"),
            "calories": a.get("calories"),
            "avg_pace": pace,
            "elevation_gain_m": _round(a.get("elevationGain")),
        })
    return {"count": len(out), "activities": out}


def _pace(seconds: Any, meters: Any) -> tuple[Any, Any]:
    """(segundos por km, 'm:ss') o (None, None) si no hay datos."""
    if not seconds or not meters:
        return None, None
    s_km = seconds / (meters / 1000)
    return round(s_km, 1), f"{int(s_km // 60)}:{int(round(s_km % 60)) % 60:02d}"


def _lap(i: int, lap: dict) -> dict:
    dist = lap.get("distance") or 0
    secs = lap.get("movingDuration") or lap.get("duration") or 0
    pace_s, pace = _pace(secs, dist)
    return {
        "n": i,
        "intensity": lap.get("intensityType"),
        "distance_m": _round(dist, 0),
        "time_s": _round(secs, 1),
        "pace": pace,
        "pace_s_per_km": pace_s,
        "avg_hr": lap.get("averageHR"),
        "max_hr": lap.get("maxHR"),
        "avg_power_w": _round(lap.get("averagePower"), 0),
        "cadence_spm": _round(lap.get("averageRunCadence"), 0),
        "elev_gain_m": _round(lap.get("elevationGain")),
        "elev_loss_m": _round(lap.get("elevationLoss")),
        "ground_contact_ms": _round(lap.get("groundContactTime"), 0),
        "stride_cm": _round(lap.get("strideLength"), 0),
    }


def _activity_weather(client: Garmin, activity_id: Any) -> Optional[dict]:
    """Clima que Garmin registró para la actividad (viene en °F y mph)."""
    try:
        w = client.get_activity_weather(activity_id) or {}
    except Exception:  # noqa: BLE001 - el clima es opcional
        return None

    def c(f: Any) -> Any:
        return round((f - 32) * 5 / 9, 1) if isinstance(f, (int, float)) else None

    def kmh(mph: Any) -> Any:
        return round(mph * 1.609, 1) if isinstance(mph, (int, float)) else None

    if w.get("temp") is None:
        return None
    return {
        "temp_c": c(w.get("temp")),
        "feels_like_c": c(w.get("apparentTemp")),
        "dew_point_c": c(w.get("dewPoint")),
        "humidity_pct": w.get("relativeHumidity"),
        "wind_kmh": kmh(w.get("windSpeed")),
        "gusts_kmh": kmh(w.get("windGust")),
        "wind_from": w.get("windDirectionCompassPoint"),
        "sky": _dig(w, "weatherTypeDTO", "desc"),
    }


FEEL = {0: "muy mal", 25: "mal", 50: "normal", 75: "bien", 100: "muy bien"}


def activity_feedback(client: Garmin, activity_id: Any, day: str) -> dict:
    """La API da el esfuerzo en décimas y la sensación en cinco categorías."""
    try:
        activity = _call(client, "get_activity", activity_id)
        summary = activity.get("summaryDTO")
    except (GarminDataError, AttributeError):
        return {}
    if not isinstance(summary, dict) or not summary:
        return {}
    result = {}
    rpe = summary.get("directWorkoutRpe")
    if isinstance(rpe, (int, float)) and 0 < rpe <= 100:
        result["rpe"] = round(rpe / 10, 1)
    feel = summary.get("directWorkoutFeel")
    if feel in FEEL:
        result["feel"] = FEEL[feel]
    if summary.get("directWorkoutComplianceScore") is not None:
        result["garmin_compliance"] = summary["directWorkoutComplianceScore"]
    if isinstance(activity.get("description"), str) and activity["description"].strip():
        result["note"] = activity["description"].strip()
    training_history.archive("feedback", [(activity_id, day, result)])
    return result


def activity_detail(
    day: Optional[str | int] = None,
    sport: Optional[str] = None,
    *,
    client: Optional[Garmin] = None,
) -> dict:
    """Actividades de un día con métricas completas y vueltas (laps).

    `sport` filtra por tipo de Garmin (substring: 'running', 'cycling', ...).
    """
    client = client or get_client()
    d = _cdate(day)
    raw = _call(client, "get_activities_by_date", d, d) or []
    if sport:
        raw = [a for a in raw if sport.lower() in (_dig(a, "activityType", "typeKey") or "")]

    out = []
    for a in raw:
        aid = a.get("activityId")
        dist = a.get("distance") or 0
        moving = a.get("movingDuration") or a.get("duration") or 0
        _, pace = _pace(moving, dist)
        gap_speed = a.get("avgGradeAdjustedSpeed")
        _, gap = _pace(1000 / gap_speed, 1000) if gap_speed else (None, None)
        try:
            laps = (client.get_activity_splits(aid) or {}).get("lapDTOs") or []
        except Exception:  # noqa: BLE001 - las vueltas son opcionales
            laps = []
        out.append({
            "activity_id": aid,
            **activity_feedback(client, aid, d),
            "planned_workout": plan_history.get(a.get("workoutId")),
            "name": a.get("activityName"),
            "type": _dig(a, "activityType", "typeKey"),
            "start": a.get("startTimeLocal"),
            "distance_km": _round(dist / 1000, 2),
            "moving_time_min": _round(moving / 60, 1),
            "avg_pace": pace,
            "grade_adjusted_pace": gap,
            "avg_hr": a.get("averageHR"),
            "max_hr": a.get("maxHR"),
            "avg_power_w": a.get("avgPower"),
            "norm_power_w": a.get("normPower"),
            "cadence_spm": _round(a.get("averageRunningCadenceInStepsPerMinute"), 0),
            "stride_cm": _round(a.get("avgStrideLength"), 0),
            "ground_contact_ms": _round(a.get("avgGroundContactTime"), 0),
            "vertical_ratio_pct": _round(a.get("avgVerticalRatio")),
            "elevation_gain_m": _round(a.get("elevationGain")),
            "calories": a.get("calories"),
            "aerobic_te": _round(a.get("aerobicTrainingEffect")),
            "anaerobic_te": _round(a.get("anaerobicTrainingEffect")),
            "te_label": a.get("trainingEffectLabel"),
            "training_load": _round(a.get("activityTrainingLoad"), 0),
            "hr_zone_min": {
                f"z{z}": _round((a.get(f"hrTimeInZone_{z}") or 0) / 60)
                for z in range(1, 6)
            },
            "weather": _activity_weather(client, aid),
            "laps": [_lap(i, lap) for i, lap in enumerate(laps, 1)],
        })
    if out:
        training_history.archive("laps", [(a["activity_id"], d, a["laps"]) for a in out if a["laps"]])
        training_history.archive("weather", [(a["activity_id"], d, a["weather"]) for a in out if a["weather"]])
    return {"date": d, "count": len(out), "activities": out}


def _fmt_secs(secs: float) -> str:
    secs = int(round(secs))
    if secs >= 3600:
        return f"{secs // 3600}h{secs % 3600 // 60:02d}'"
    if secs % 60 == 0:
        return f"{secs // 60}'"
    if secs < 60:
        return f"{secs}''"
    return f"{secs // 60}'{secs % 60:02d}''"


def _fmt_speed_as_pace(mps: Any) -> Optional[str]:
    if not isinstance(mps, (int, float)) or mps <= 0:
        return None
    s_km = 1000 / mps
    return f"{int(s_km // 60)}:{int(round(s_km % 60)) % 60:02d}"


def _step_target(s: dict) -> Optional[str]:
    key = _dig(s, "targetType", "workoutTargetTypeKey")
    lo, hi, zone = s.get("targetValueOne"), s.get("targetValueTwo"), s.get("zoneNumber")
    if not key or key == "no.target":
        return None
    if key == "pace.zone":
        # Garmin guarda velocidades (m/s): la más alta es el ritmo más rápido.
        a, b = _fmt_speed_as_pace(hi), _fmt_speed_as_pace(lo)
        if a and b:
            return f"ritmo {a}-{b}/km" if a != b else f"ritmo {a}/km"
    if key == "speed.zone" and isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
        return f"velocidad {lo * 3.6:.1f}-{hi * 3.6:.1f} km/h"
    label = {"heart.rate.zone": "FC", "power.zone": "potencia", "cadence": "cadencia"}.get(key, key)
    unit = {"heart.rate.zone": " lpm", "power.zone": " W", "cadence": " ppm"}.get(key, "")
    if zone and not (lo or hi):
        return f"{label} zona {zone}"
    if lo is not None and hi is not None:
        return f"{label} {lo:g}-{hi:g}{unit}"
    return label


def _step_text(s: dict) -> str:
    kind = _dig(s, "stepType", "stepTypeKey") or "paso"
    kind = {"warmup": "calentamiento", "cooldown": "vuelta a la calma", "interval": "trabajo",
            "recovery": "recuperación", "rest": "pausa", "other": "otro"}.get(kind, kind)
    cond = _dig(s, "endCondition", "conditionTypeKey")
    val = s.get("endConditionValue")
    if cond == "distance" and isinstance(val, (int, float)):
        amount = f"{val / 1000:g} km" if val >= 1000 else f"{val:g} m"
    elif cond == "time" and isinstance(val, (int, float)):
        amount = _fmt_secs(val)
    elif cond == "lap.button":
        amount = "hasta apretar vuelta"
    elif cond == "heart.rate" and val is not None:
        amount = f"hasta FC {val:g} lpm"
    else:
        amount = cond or ""
    parts = [kind, amount]
    target = _step_target(s)
    if target:
        parts.append(target)
    if s.get("description"):
        parts.append(f"({s['description'].strip()})")
    return " · ".join(p for p in parts if p)


def _steps(steps: list[dict], out: list[str], indent: str = "") -> None:
    for s in sorted(steps, key=lambda x: x.get("stepOrder") or 0):
        if s.get("type") == "RepeatGroupDTO" or s.get("workoutSteps"):
            n = s.get("numberOfIterations") or 1
            if n == 1:
                _steps(s.get("workoutSteps") or [], out, indent)
            else:
                out.append(f"{indent}{n} veces:")
                _steps(s.get("workoutSteps") or [], out, indent + "  ")
        else:
            out.append(indent + _step_text(s))


def planned_workouts(
    start: Optional[str | int] = None,
    days: int = 7,
    *,
    client: Optional[Garmin] = None,
) -> dict:
    """Entrenamientos agendados en el calendario de Garmin (p. ej. los que el
    entrenador programa en TrainingPeaks y se sincronizan), con sus pasos."""
    client = client or get_client()
    first = date.fromisoformat(_cdate(start))
    days = max(1, min(int(days), 31))
    last = first + timedelta(days=days - 1)

    items: list[dict] = []
    y, m = first.year, first.month
    while (y, m) <= (last.year, last.month):
        cal = _call(client, "get_scheduled_workouts", y, m) or {}
        items += [
            i for i in cal.get("calendarItems") or []
            if i.get("itemType") == "workout"
            and first.isoformat() <= (i.get("date") or "") <= last.isoformat()
        ]
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)

    # Lo ya hecho en el rango. `workoutId` dice si la actividad era una sesión del
    # entrenador (al completarla, TrainingPeaks borra el agendado del calendario).
    # Se piden también los 30 días previos, para comparar con la salida más larga.
    today = date.today()
    since = min(first, today) - timedelta(days=long_run.WINDOW_DAYS)
    acts = _call(client, "get_activities_by_date", since.isoformat(), today.isoformat()) or []
    runs = long_run.runs(acts)
    done: list[dict] = []
    for a in acts:
        if first.isoformat() <= (a.get("startTimeLocal") or "")[:10] <= last.isoformat():
            done.append({
                "date": (a.get("startTimeLocal") or "")[:10],
                "name": a.get("activityName"),
                "type": _dig(a, "activityType", "typeKey"),
                "distance_km": _round((a.get("distance") or 0) / 1000, 2),
                "duration_min": _round((a.get("duration") or 0) / 60, 0),
                "from_coach_plan": bool(a.get("workoutId")),
            })

    out = []
    for i in sorted(items, key=lambda x: x.get("date") or ""):
        entry: dict[str, Any] = {
            "workout_id": i.get("workoutId"),
            "date": i.get("date"),
            "weekday": long_run.WEEKDAYS[date.fromisoformat(i["date"]).weekday()],
            "title": i.get("title"),
            "sport": i.get("sportTypeKey"),
        }
        try:
            w = client.get_workout_by_id(i["workoutId"]) or {}
        except Exception:  # noqa: BLE001 - sin detalle igual sirve el título
            w = {}
        if w:
            entry["source"] = w.get("workoutProvider")
            if w.get("description"):
                entry["coach_notes"] = w["description"].strip()
            if w.get("estimatedDistanceInMeters"):
                entry["est_distance_km"] = _round(w["estimatedDistanceInMeters"] / 1000)
            if w.get("estimatedDurationInSecs"):
                entry["est_duration_min"] = _round(w["estimatedDurationInSecs"] / 60, 0)
            lines: list[str] = []
            for seg in w.get("workoutSegments") or []:
                _steps(seg.get("workoutSteps") or [], lines)
            entry["steps"] = lines
        if "running" in (entry["sport"] or "") and (entry["date"] or "") >= today.isoformat():
            warning = long_run.jump(
                runs, date.fromisoformat(entry["date"]),
                entry.get("est_distance_km"), entry.get("est_duration_min"),
            )
            if warning:
                entry["long_run_warning"] = warning
        out.append(entry)
    reference = long_run.longest(runs, today + timedelta(days=1))
    # TrainingPeaks borra la sesión al completarla: guardamos el detalle para
    # poder evaluar después lo hecho contra lo planificado.
    plan_history.save([e for e in out if e.get("steps") is not None])
    return {
        "from": first.isoformat(),
        "to": last.isoformat(),
        "count": len(out),
        "workouts": out,
        "completed_activities": sorted(done, key=lambda x: x["date"] or ""),
        "longest_run_30d_km": _round(reference),
        "single_run_caution_above_km": _round(reference * long_run.LIMIT) if reference else None,
        "long_run_max_steps_km": long_run.steps(reference) if reference else None,
        "note": (
            "Al completar una sesión del entrenador, el agendado desaparece del "
            "calendario y queda en completed_activities con from_coach_plan=true "
            "(el nombre suele llevar el título de la sesión). from_coach_plan=false "
            "es una actividad extra del atleta. Un día sin sesión agendada ni "
            "actividad = descanso o libre."
        ),
    }


def body_battery(day: Optional[str | int] = None, *, client: Optional[Garmin] = None) -> dict:
    """Curva de Body Battery del día."""
    client = client or get_client()
    cdate = _cdate(day)
    raw = _call(client, "get_body_battery", cdate, cdate) or []
    day0 = raw[0] if raw else {}
    levels = day0.get("bodyBatteryValuesArray") or []
    nums = [v[1] for v in levels if isinstance(v, list) and len(v) > 1 and isinstance(v[1], (int, float))]
    return {
        "date": cdate,
        "charged": day0.get("charged"),
        "drained": day0.get("drained"),
        "highest": max(nums) if nums else None,
        "lowest": min(nums) if nums else None,
        "current": nums[-1] if nums else None,
    }


def stress(day: Optional[str | int] = None, *, client: Optional[Garmin] = None) -> dict:
    """Resumen de estrés del día."""
    client = client or get_client()
    cdate = _cdate(day)
    data = _call(client, "get_stress_data", cdate) or {}
    return {
        "date": cdate,
        "avg_stress": data.get("avgStressLevel"),
        "max_stress": data.get("maxStressLevel"),
        "rest_minutes": _round((data.get("restStressDuration") or 0) / 60),
        "low_minutes": _round((data.get("lowStressDuration") or 0) / 60),
        "medium_minutes": _round((data.get("mediumStressDuration") or 0) / 60),
        "high_minutes": _round((data.get("highStressDuration") or 0) / 60),
    }


def hrv(day: Optional[str | int] = None, *, client: Optional[Garmin] = None) -> dict:
    """Estado de HRV (variabilidad de la frecuencia cardíaca)."""
    client = client or get_client()
    cdate = _cdate(day)
    data = _call(client, "get_hrv_data", cdate) or {}
    summary = data.get("hrvSummary") or {}
    result = {
        "date": cdate,
        "last_night_avg": summary.get("lastNightAvg"),
        "last_night_high": summary.get("lastNight5MinHigh"),
        "status": summary.get("status"),
        "weekly_avg": summary.get("weeklyAvg"),
        "baseline_low": _dig(summary, "baseline", "lowUpper"),
        "baseline_high": _dig(summary, "baseline", "balancedUpper"),
    }
    if summary:
        training_history.archive("hrv", [(cdate, cdate, result)])
    return result


# Mapa nombre -> (función, descripción) para exponer como tools MCP / function-calling.
TOOLS: dict[str, Callable[..., dict]] = {
    "daily_summary": daily_summary,
    "sleep": sleep,
    "activities": activities,
    "activity_detail": activity_detail,
    "planned_workouts": planned_workouts,
    "body_battery": body_battery,
    "stress": stress,
    "hrv": hrv,
}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _selftest() -> None:
    client = get_client()
    for label, day in (("HOY", "today"), ("AYER", "yesterday")):
        print(f"\n===== {label} =====")
        print("daily_summary:", json.dumps(daily_summary(day, client=client), ensure_ascii=False, indent=2))
        print("sleep:", json.dumps(sleep(day, client=client), ensure_ascii=False, indent=2))
    # Vuelco crudo del sueño para confirmar la ruta de la clave del score.
    raw = client.get_sleep_data(_cdate("yesterday")) or {}
    dto = raw.get("dailySleepDTO") or {}
    print("\n----- sleep_data.dailySleepDTO.sleepScores (crudo) -----")
    print(json.dumps(dto.get("sleepScores"), ensure_ascii=False, indent=2))


def _login() -> None:
    get_client(force=True, allow_interactive_login=True)
    print("\nOK. Copiá la carpeta de tokens al host (Fly volume / VPS).")
    print(f"Carpeta: {os.path.abspath(tokens_dir())}")


def main(argv: list[str]) -> int:
    if "--login" in argv:
        _login()
        return 0
    if "--selftest" in argv:
        _selftest()
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
