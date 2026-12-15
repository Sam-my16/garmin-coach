"""Consultas de lectura en español cuando se agota el cupo de Claude."""

import logging
import re
import unicodedata
from datetime import date, timedelta

import fatigue
import garmin_core as garmin
import memory
import personal_profile
import progress
import races
import strength
import weekly

HELP = (
    "Puedo consultar tu día, sueño, HRV, plan, últimas actividades, semana, "
    "perfil, fatiga, progreso, rutina de fuerza y parciales de carrera. "
    "Probá con «¿qué me toca mañana?» o «¿cómo dormí anoche?»."
)


def _normalize(text):
    plain = unicodedata.normalize("NFD", text.casefold())
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in plain if not unicodedata.combining(c))))


def _topic(text, previous):
    if previous in {"day", "plan", "sleep", "hrv", "battery", "stress", "activities"} and re.fullmatch(
        r"(?:y )?(?:hoy|ayer|anteayer|manana|anoche)", text
    ):
        return previous
    if previous == "week" and text in ("y la anterior", "y la pasada"):
        return "week"
    if previous == "race" and re.search(r"\b(apunto|si corro|si intento)\b", text):
        return "race"
    if text.startswith("evalua mi semana"):
        return "week"
    if text.startswith("como vengo hoy dame el resumen"):
        return "day"
    patterns = [
        ("memory", r"que (?:recordas|sabes) de mi|mi memoria"),
        ("profile", r"perfil|referencias personales|valores habituales"),
        ("fatigue", r"fatiga\w*|cansad\w*|cansancio|asimil\w*|recuperacion|sobreentren\w*"),
        ("progress", r"progres\w*|evolucion\w*|mejorando|mejore|ultimas (?:\d+|dos|cuatro|seis|ocho) semanas"),
        ("race", r"parciales|mi carrera|mi objetivo|mis metas|sub \d+|ritmo (?:para|de carrera)|como voy para|(?:5|10|21|42)k"),
        ("strength", r"rutina|gimnasio|fuerza"),
        ("plan", r"toca\w*|plan\w*|agenda\w*|programad\w*|que entreno|que tengo|que hago|entrenamiento de manana"),
        ("week", r"semana\w*|semanal"),
        ("sleep", r"dorm\w*|sueno|descanse"),
        ("hrv", r"hrv|vfc|variabilidad"),
        ("battery", r"body battery|bateria"),
        ("stress", r"estres"),
        ("activities", r"actividad\w*|salida\w*|entrenamientos?|ultimo entren\w*|corri|corrida\w*|como me fue"),
        ("day", r"mi dia|resumen|pasos|como (?:estoy|vengo|ando|estuve)|calorias|fc en reposo"),
    ]
    for topic, pattern in patterns:
        if re.search(r"\b(?:" + pattern + r")\b", text):
            return topic
    return None


def _day(text):
    match = re.search(r"\b(\d{4}) (\d{2}) (\d{2})\b", text)
    if match:
        return date(*map(int, match.groups()))
    for word, delta in (("anteayer", -2), ("ayer", -1), ("pasado manana", 2), ("manana", 1)):
        if re.search(r"\b" + word + r"\b", text):
            return date.today() + timedelta(days=delta)
    return date.today()


def _metrics(title, rows):
    lines = [f"{label} · {value} {unit}".strip() for label, value, unit in rows if value is not None]
    return title + "\n" + ("\n".join(lines) or "Garmin todavía no tiene mediciones para ese día.")


def _sleep(day):
    data = garmin.sleep(str(day))
    minutes = data.get("total_sleep_min")
    duration = f"{minutes // 60} h {minutes % 60:02d} min" if minutes is not None else None
    return _metrics(f"Sueño · {day}", [
        ("Duración", duration, ""), ("Puntuación", data.get("sleep_score"), "/100"),
        ("Profundo", data.get("deep_min"), "min"), ("REM", data.get("rem_min"), "min"),
        ("HRV", data.get("avg_overnight_hrv"), "ms"), ("FC en reposo", data.get("resting_hr"), "lpm"),
    ])


def _plan(day, text):
    days = 1
    if "semana" in text:
        day -= timedelta(days=day.weekday())
        if "proxima" in text or "que viene" in text:
            day += timedelta(days=7)
        elif "pasada" in text or "anterior" in text:
            day -= timedelta(days=7)
        days = 7
    plan = garmin.planned_workouts(str(day), days)
    lines = [f"Plan · {day}"]
    for item in plan["workouts"]:
        lines.append(f"{item['date']} · {item.get('title') or item.get('sport') or 'Entrenamiento'}")
        if days == 1:
            lines.extend(item.get("steps") or [])
    for item in plan["completed_activities"]:
        lines.append(f"{item['date']} · Hecho · {item['name']} ({item['distance_km']} km)")
    if len(lines) == 1:
        lines.append("No hay sesiones registradas para ese período.")
    return "\n".join(lines)


def _activities(day, text):
    latest_run = "ultima salida" in text or "ultima corrida" in text
    if latest_run or not re.search(r"\b(hoy|ayer|anteayer|\d{4})\b", text):
        rows = garmin.activities(20 if latest_run else 5)["activities"]
        if latest_run:
            rows = [a for a in rows if "running" in (a["type"] or "")][:1]
        if rows and (latest_run or "ultimo entrenamiento" in text):
            day = date.fromisoformat(rows[0]["start"][:10])
            details = garmin.activity_detail(str(day))["activities"]
            rows = [a for a in details if a["start"] == rows[0]["start"]] or rows[:1]
    else:
        rows = garmin.activity_detail(str(day))["activities"]
    if not rows:
        return "No encontré actividades para esa consulta."
    lines = []
    for a in rows:
        details = [f"{(a.get('start') or '')[:10]} · {a.get('name') or a.get('type')}"]
        if a.get("distance_km"):
            details.append(f"{a['distance_km']} km")
        if a.get("avg_pace") and "running" in (a.get("type") or ""):
            details.append(a["avg_pace"].removesuffix("/km") + "/km")
        if a.get("avg_hr"):
            details.append(f"{a['avg_hr']} lpm")
        if a.get("rpe") is not None:
            details.append(f"RPE {a['rpe']:g}/10")
        if a.get("feel"):
            details.append(a["feel"])
        lines.append(" · ".join(details))
    return "\n".join(lines)


def _week(text):
    week = "last" if "pasada" in text or "anterior" in text else "this"
    data = weekly.week_review(week)
    plan, totals = data["compliance"], data["totals"]
    return _metrics(f"Semana del {data['week']['from']} al {data['week']['to']}", [
        ("Plan completado", f"{plan['done']}/{plan['planned_sessions']}", "sesiones"),
        ("Pendientes", plan["pending"], ""), ("Salidas", totals["runs"], ""),
        ("Running", totals["run_km"], "km"), ("Carga", totals["training_load"], ""),
        ("Sueño promedio", data["recovery"]["avg_sleep_h"], "h"),
    ])


def _race(text, user_id):
    distance = re.search(r"\b(5|10|21|42) ?k(?:m)?\b", text)
    label = distance[1] + "K" if distance else None
    target = re.search(r"\b(sub|apunto a|en|para|si intento) (\d{2,3})(?: (\d{2}))?\b(?! ?k)", text)
    time = None
    if target:
        prefix = "sub-" if target[1] == "sub" else ""
        time = f"{prefix}{target[2]}:{target[3] or '00'}"
        if prefix:
            goals, _ = races._saved(user_id)
            matches = [key for key, (_, goal) in goals.items() if goal == time and label in (None, key)]
            if len(matches) == 1:
                label, time = matches[0], None
    elif re.search(r"\b(simula\w*|apunto|si corro|si intento)\b", text):
        return "¿Qué distancia y tiempo querés simular? Por ejemplo, «parciales para 10 km en 43 minutos»."
    return races.race_plan(user_id, distance=label, time=time)["report"]


def _report(topic, text, user_id, images):
    if topic == "profile":
        return personal_profile.render()
    if topic == "fatigue":
        return fatigue.render()
    if topic == "progress":
        match = re.search(r"\b(\d+|dos|cuatro|seis|ocho) semanas", text)
        period = match[1] if match else "4"
        weeks = int(period) if period.isdigit() else {"dos": 2, "cuatro": 4, "seis": 6, "ocho": 8}[period]
        reply, charts = progress.render(weeks)
        if not images:
            images.extend(charts)
        return reply
    if topic == "race":
        return _race(text, user_id)
    if topic == "memory":
        return memory.render(user_id) or "Todavía no hay recuerdos guardados."
    if topic == "strength":
        routine = strength.strength_routine()
        if "error" in routine:
            return routine["error"]
        lines = ["Rutina de fuerza · pesos originales de la rutina"]
        for item in routine["days"]:
            lines.append(item["name"])
            lines.extend(" + ".join(block) for block in item["blocks"])
        if routine.get("current_weights_kg"):
            lines.append("Últimos pesos registrados")
            lines.extend(f"{k} · {v} kg" for k, v in routine["current_weights_kg"].items())
        return "\n".join(lines)
    if topic == "week":
        return _week(text)
    day = _day(text)
    if topic == "plan":
        return _plan(day, text)
    if day > date.today():
        return "Para fechas futuras puedo consultar el plan de tu entrenador."
    if topic == "activities":
        return _activities(day, text)
    if topic == "sleep":
        return _sleep(day)
    if topic == "hrv":
        data = garmin.hrv(str(day))
        return _metrics(f"HRV · {day}", [("Última noche", data.get("last_night_avg"), "ms"),
                                         ("Promedio semanal", data.get("weekly_avg"), "ms")])
    if topic == "battery":
        data = garmin.body_battery(str(day))
        return _metrics(f"Body Battery · {day}", [("Último valor", data.get("current"), ""),
                                                  ("Máximo", data.get("highest"), "")])
    if topic == "stress":
        data = garmin.stress(str(day))
        return _metrics(f"Estrés · {day}", [("Promedio", data.get("avg_stress"), ""),
                                            ("Máximo", data.get("max_stress"), "")])
    data = garmin.daily_summary(str(day))
    summary = _metrics(f"Resumen · {day}", [
        ("Pasos", data.get("steps"), ""), ("Sueño", data.get("total_sleep_min"), "min"),
        ("Puntuación", data.get("sleep_score"), "/100"), ("FC en reposo", data.get("resting_hr"), "lpm"),
        ("Calorías", data.get("calories_total"), "kcal"),
        ("Estrés medio", data.get("avg_stress"), ""), ("Minutos de intensidad", data.get("intense_minutes"), ""),
    ])
    if "planificado" in text:
        try:
            summary += "\n\n" + _plan(day, text)
        except (garmin.GarminAuthError, garmin.GarminDataError):
            summary += "\nNo pude consultar el plan."
    return summary


def answer(message, user_id, images, previous=None):
    text = _normalize(message)
    topic = _topic(text, previous)
    if re.search(r"\b(guarda|anota|registra|olvida|borra|cambia|actualiza|recorda)\b", text):
        return "El modo local es de consulta. Volvé a pedirme el cambio cuando se renueve el cupo.", None
    if not topic:
        return HELP, None
    try:
        return _report(topic, text, user_id, images), topic
    except (garmin.GarminAuthError, garmin.GarminDataError):
        return "No pude consultar Garmin. Podés pedirme tu perfil o tus parciales guardados.", topic
    except (ValueError, TypeError, KeyError, OSError, IndexError):
        logging.getLogger(__name__).exception("Consulta local fallida (%s)", topic)
        return "No pude interpretar esos datos. " + HELP, None
