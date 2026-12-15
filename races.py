"""Metas y parciales basados en marcas confirmadas por el corredor."""

import re
from datetime import date, timedelta

import knowledge
import memory

DISTANCES = {"5K": 5, "10K": 10, "21K": 21.0975, "42K": 42.195}
MAX_AGE = 90
HELP = (
    "¿Qué carrera tenés en mente? Podés decirme «quiero bajar de 40 minutos "
    "en 10 km en marzo» o preguntarme «¿cómo serían los parciales para 45 minutos?». "
    "Si ya corriste una carrera o un test a fondo, contame cuándo, qué distancia "
    "y en cuánto tiempo."
)
TOOL_SPEC = {
    "type": "function",
    "function": {
        "name": "race_plan",
        "description": (
            "Preparación de carreras, marcas, objetivos y parciales. Consultar o simular "
            "con action=consultar. Guardar sólo metas explícitas o marcas reales confirmadas "
            "de carrera o test a fondo. Para una marca se requiere día exacto y tiempo total. "
            "Cada objetivo reemplaza al de su distancia. Usá sub- para menos de un tiempo."
        ),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["consultar", "objetivo", "marca"]},
            "distance": {"type": "string", "description": "5K, 10K, 21K, 42K. Para marcas también otra distancia en km."},
            "time": {"type": "string", "description": "mm:ss, h:mm:ss o sub-40:00"},
            "day": {"type": "string", "description": "AAAA-MM-DD o sólo AAAA-MM para metas sin día exacto"},
        }},
    },
}


def _distance(value, mark=False):
    text = str(value).strip().upper().removesuffix("K").replace(",", ".")
    try:
        km = float(text)
    except ValueError:
        raise ValueError("Indicá la distancia en km.") from None
    for label, official in DISTANCES.items():
        if km in (int(label[:-1]), official, round(official, 1)):
            return label
    if mark and 1.5 <= km <= 42.2:
        return f"{km:g}K"
    raise ValueError("Elegí 5K, 10K, 21K o 42K.")


def _km(label):
    return DISTANCES[label] if label in DISTANCES else float(label[:-1])


def _seconds(text):
    if not re.fullmatch(r"\d{1,3}(:\d{2}){1,2}", text):
        raise ValueError("¿Cuánto tiempo en total? Podés decírmelo en minutos y segundos.")
    seconds = round(knowledge._minutes(text) * 60)
    if seconds <= 0:
        raise ValueError("El tiempo debe ser positivo.")
    return seconds


def _date(text, month_allowed):
    if month_allowed and re.fullmatch(r"\d{4}-\d{2}", text):
        return date.fromisoformat(text + "-01")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ValueError("Indicá una fecha válida.")
    return date.fromisoformat(text)


def _saved(user_id):
    goals, marks = {}, []
    for entry in memory.entries(user_id):
        parts = entry["text"].split(" · ")
        if len(parts) != 3:
            continue
        title, day, time = parts
        try:
            if title.startswith("Meta de carrera ") and entry["category"] == "plan":
                label = _distance(title.split()[-1])
                if day != "sin fecha":
                    _date(day, True)
                _seconds(time.removeprefix("sub-"))
                goals[label] = (day, time)
            elif title.startswith("Marca de carrera ") and entry["category"] == "progreso":
                label = _distance(title.split()[-1], True)
                when = _date(day, False)
                km = _km(label)
                if when <= date.today():
                    marks.append((when, label, _seconds(time), knowledge.race_level(km, time)))
        except ValueError:
            continue
    return goals, sorted(marks, reverse=True)


def _splits(label, seconds):
    km = DISTANCES[label]
    pace = seconds / km
    step = 1 if km <= 10 else 5
    checks = list(range(step, int(km) + 1, step))
    if checks[-1] != km:
        checks.append(km)
    # Primer y último quinto simétricos. Redondear sólo los acumulados.
    lines = [f"Ritmo medio {knowledge._fmt(pace)}/km. Primer 20 % a {knowledge._fmt(pace * 1.02)}/km, "
             f"centro a {knowledge._fmt(pace)}/km y último 20 % a {knowledge._fmt(pace * .98)}/km si queda margen."]
    splits = []
    for point in checks:
        extra = min(point, km / 5, km - point) * 0.02
        name = "Meta" if point == km else f"Km {point}"
        splits.append(f"{name} · {knowledge._fmt((point + extra) * pace)}")
    lines.append("Acumulados\n" + "\n".join(splits))
    return "\n".join(lines)


def _report(label, day, time, marks):
    today = date.today()
    km = DISTANCES[label]
    lines = [label + (" · " + day if day else "")]
    if day and day != "sin fecha":
        when = _date(day, True)
        if len(day) == 7:
            lines.append("Día pendiente de confirmar." if day >= str(today)[:7] else "Mes de carrera pasado.")
        else:
            days = (when - today).days
            if days > 0:
                lines.append(f"Faltan {days} días.")
            else:
                lines.append("Carrera hoy." if days == 0 else "Fecha de carrera pasada.")
    target = None
    if time:
        strict = time.startswith("sub-")
        limit = _seconds(time.removeprefix("sub-"))
        target = limit - int(strict)
        lines.append(f"Objetivo · {time}")
    actual = [m for m in marks if m[1] == label]
    if actual:
        best = min(actual, key=lambda m: m[2])
        lines.append(f"Mejor marca registrada · {knowledge._fmt(best[2])} ({best[0]})")
        if target is not None:
            gap = best[2] - target
            lines.append(f"Mejora necesaria sobre esa marca · {knowledge._fmt(gap)}" if gap > 0
                         else "Ya alcanzaste ese tiempo en una carrera o test registrado.")
        if len(actual) >= 2:
            latest, previous = actual[:2]
            lines.append(f"Últimas dos marcas · {knowledge._fmt(previous[2])} ({previous[0]}) → "
                         f"{knowledge._fmt(latest[2])} ({latest[0]})")
    recent = [m for m in marks if m[0] >= today - timedelta(days=MAX_AGE)]
    estimate = None
    if recent:
        when, source, seconds, level = max(recent, key=lambda m: (m[0], m[1] == label))
        estimate = seconds if source == label else round(knowledge._race_minutes(level, km * 1000) * 60)
        lines.append(f"Referencia actual · {knowledge._fmt(estimate)} según {source} en "
                     f"{knowledge._fmt(seconds)} del {when}.")
        if source != label:
            lines.append("Equivalencia Daniels-Gilbert orientativa para llano y clima fresco.")
        if target is not None and estimate > target:
            lines.append(f"Diferencia hasta el objetivo · {knowledge._fmt(estimate - target)}.")
    else:
        lines.append("Estimación actual pendiente. Si corriste una carrera o un test a fondo "
                     "en los últimos 90 días, contame la distancia, el tiempo y cuándo fue.")
    if estimate and (target is None or estimate > target):
        lines.append("\nParciales según tu marca reciente\n" + _splits(label, estimate))
    if target is not None:
        # Dar un segundo por km de margen para objetivos estrictos.
        finish = limit - round(km) if strict else limit
        lines.append("\nSimulación del objetivo" + (" con 1 s/km de margen" if strict else "") +
                     "\n" + _splits(label, finish))
    return "\n".join(lines)


def race_plan(user_id, action="consultar", distance=None, time=None, day=None):
    if action not in ("consultar", "objetivo", "marca"):
        raise ValueError(HELP)
    goals, marks = _saved(user_id)
    if not distance:
        if action == "marca":
            raise ValueError("¿Qué distancia corriste?")
        if len(goals) != 1:
            if not goals:
                return {"report": HELP}
            available = [f"{key} · {d} · {t}" for key, (d, t) in goals.items()]
            return {"report": "\n".join(available + ["¿A cuál de estas carreras te referís?"])}
        distance = next(iter(goals))
    label = _distance(distance, action == "marca")
    if action == "marca":
        if not day or not time or _date(day, False) > date.today():
            raise ValueError("Indicá fecha de la carrera realizada y tiempo total.")
        _seconds(time)
        knowledge.race_level(_km(label), time)
        prefix = f"Marca de carrera {label} · {day} · "
        saved = memory.save_race(user_id, "progreso", prefix, prefix + time)
        if "error" in saved:
            return saved
        return {"report": f"Marca guardada · {label} en {time} el {day}."}
    if action == "objetivo" and not time and (not day or label not in goals):
        raise ValueError("¿En cuánto tiempo querés correr esa distancia?")
    if not time:
        saved_day, time = goals.get(label, (None, None))
        day = day or saved_day
    if time:
        time = time.lower()
        value = time.removeprefix("sub-")
        seconds = _seconds(value)
        if not 100 <= seconds / DISTANCES[label] <= 1800:
            raise ValueError("Revisá la distancia y el tiempo objetivo.")
    if day and day != "sin fecha":
        _date(day, True)
    if action == "objetivo":
        if day and day < str(date.today())[:len(day)]:
            raise ValueError("La fecha del objetivo ya pasó.")
        if not day:
            previous = goals.get(label, ("sin fecha", None))[0]
            day = previous if previous >= str(date.today())[:len(previous)] else "sin fecha"
        prefix = f"Meta de carrera {label} · "
        saved = memory.save_race(user_id, "plan", prefix, prefix + day + " · " + time)
        if "error" in saved:
            return saved
    report = _report(label, day, time, marks)
    return {"report": ("Objetivo guardado.\n" if action == "objetivo" else "") + report}
