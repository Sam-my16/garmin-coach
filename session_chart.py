"""Gráfico de un entrenamiento, dibujado con la señal completa de Garmin.

Dos vistas:
- "reps": una barra por repetición (ritmo y FC media) y, debajo de cada una, cómo
  varió el ritmo adentro de esa repetición respecto de su propio promedio;
- "curves": ritmo y FC minuto a minuto, para rodajes, tempos y fondos.
"""

from __future__ import annotations

import io
from datetime import date
from typing import Any

import matplotlib

matplotlib.use("Agg")
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.ticker import FuncFormatter, MaxNLocator, MultipleLocator  # noqa: E402

import garmin_core

INK, MUTED, GRID, SOFT = "#1f1f1d", "#6b6a65", "#e6e5de", "#c9c8c0"
BLUE, ORANGE, BAND = "#2a78d6", "#d9541e", "#eef4fc"
FONT = {"font.family": ["Segoe UI", "DejaVu Sans"], "font.size": 13, "text.color": INK,
        "axes.labelcolor": MUTED, "xtick.color": MUTED, "ytick.color": MUTED}
_DAYS = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
MIN_STABLE_S = 60  # por debajo, el GPS no da para medir cambios dentro de la repetición
WALK = 480  # s/km: más lento que 8:00 es trote muy suave, caminata o pausa
MAX_REPS = 24


def _pace(v: float, _pos: Any = None) -> str:
    m, s = divmod(int(round(v)), 60)
    return f"{m}:{s:02d}"


def _work_laps(laps: list[dict]) -> list[dict]:
    """Las vueltas de trabajo: separa rápidas de lentas por el mayor salto de ritmo
    (Garmin marca como ACTIVE también los trotes de algunos planes)."""
    cand = [l for l in laps if l["intensity"] not in ("WARMUP", "COOLDOWN", "REST", "RECOVERY")]
    if len(cand) < 2:
        return cand
    paces = sorted(min(l["pace"], WALK) for l in cand)
    ratio, cut = max((b / a, a) for a, b in zip(paces, paces[1:]))
    return cand if ratio < 1.12 else [l for l in cand if l["pace"] <= cut]


def _dist_label(dist: float) -> str:
    if dist >= 3000 and abs(dist - round(dist / 100) * 100) > 12:
        return f"{dist / 1000:.1f} km".replace(".", ",")
    near = round(dist / 50) * 50
    return f"{near} m" if near and abs(dist - near) <= max(2, near * 0.004) else f"{round(dist / 10) * 10} m"


def _time_label(secs: float) -> str | None:
    """"2'" o "30''" si la repetición era por tiempo (múltiplo justo de 30 s)."""
    half = round(secs / 30)
    if not half or abs(secs - half * 30) > 1.5:
        return None
    return f"{half // 2 or ''}{chr(39) if half > 1 else ''}{'30' + chr(39) * 2 if half % 2 else ''}"


def _set_labels(reps: list[dict]) -> None:
    """Misma etiqueta para repeticiones de distancia parecida (±10 %)."""
    groups: list[list[dict]] = []
    for r in sorted(reps, key=lambda r: r["dist"]):
        if groups and r["dist"] <= groups[-1][0]["dist"] * 1.1:
            groups[-1].append(r)
        else:
            groups.append([r])
    for g in groups:
        times = {_time_label(r["secs"]) for r in g}
        median = sorted(r["dist"] for r in g)[len(g) // 2]
        exact = abs(median - round(median / 100) * 100) <= 2
        label = times.pop() if len(times) == 1 and None not in times and not exact else _dist_label(median)
        for r in g:
            r["label"] = label


def _laps(client: Any, aid: Any) -> list[dict]:
    out, t = [], 0.0
    for l in (client.get_activity_splits(aid) or {}).get("lapDTOs") or []:
        d, s = l.get("distance") or 0, l.get("duration") or 0
        if s > 0 and d > 0:
            out.append({"start": t, "end": t + s, "dist": d, "secs": s, "pace": s / d * 1000,
                        "hr": l.get("averageHR"), "step": l.get("wktStepIndex"),
                        "intensity": l.get("intensityType") or "ACTIVE"})
        t += s
    return out


def _reps(laps: list[dict]) -> list[dict]:
    """Repeticiones: las vueltas de trabajo seguidas del mismo paso son una sola
    (p. ej. un 3000 partido en 3 vueltas de 1 km)."""
    work = _work_laps(laps)
    reps: list[dict] = []
    for l in work:
        prev = reps[-1] if reps else None
        if prev and l["step"] is not None and prev["step"] == l["step"] and abs(prev["end"] - l["start"]) < 0.5:
            hr = None
            if prev["hr"] and l["hr"]:
                hr = (prev["hr"] * prev["secs"] + l["hr"] * l["secs"]) / (prev["secs"] + l["secs"])
            prev.update(end=l["end"], dist=prev["dist"] + l["dist"], secs=prev["secs"] + l["secs"], hr=hr)
        else:
            reps.append(dict(l))
    for r in reps:
        r["pace"] = r["secs"] / r["dist"] * 1000
    _set_labels(reps)
    return reps


def _stream(client: Any, aid: Any) -> list[tuple[float, float | None, float | None, float | None]]:
    """(segundos, velocidad m/s, FC, metros) en orden."""
    d = client.get_activity_details(aid, maxchart=10000) or {}
    ix = {m["key"]: m["metricsIndex"] for m in d.get("metricDescriptors") or []}
    if "sumDuration" not in ix or "directSpeed" not in ix:
        raise garmin_core.GarminDataError("la actividad no tiene ritmo registrado")
    out = []
    for m in d.get("activityDetailMetrics") or []:
        v = m["metrics"]
        get = lambda k: v[ix[k]] if k in ix else None  # noqa: E731
        if get("sumDuration") is not None:
            out.append((get("sumDuration"), get("directSpeed"), get("directHeartRate"), get("sumDistance")))
    return out


def _smooth(t: list[float], v: list[float], window: float) -> list[float]:
    """Media móvil centrada de `window` segundos."""
    out, a, b, total = [], 0, 0, 0.0
    for x in t:
        while b < len(t) and t[b] <= x + window / 2:
            total += v[b]
            b += 1
        while t[a] < x - window / 2:
            total -= v[a]
            a += 1
        out.append(total / (b - a))
    return out


def _stability(rep: dict, stream: list) -> None:
    """Agrega a la repetición su curva (fracción, s/km contra su promedio) y cuánto
    cambió la 2.ª mitad respecto de la 1.ª (s/km, + = más lenta)."""
    pts = [p for p in stream if rep["start"] <= p[0] <= rep["end"] and p[1] and p[1] > 0.5]
    rep["trace"], rep["drift"] = [], None
    if rep["secs"] < MIN_STABLE_S or len(pts) < 10:
        return
    ts = [p[0] for p in pts]
    # Suavizado según el largo: en un 3000 importa la tendencia, no cada zancada.
    sp = _smooth(ts, [p[1] for p in pts], min(45, max(12, rep["secs"] / 10)))
    # Los primeros y últimos segundos son arranque y frenada, no ritmo.
    for t, s in zip(ts, sp):
        if rep["start"] + 12 <= t <= rep["end"] - 8:
            rep["trace"].append(((t - rep["start"]) / rep["secs"], 1000 / s - rep["pace"]))
    # Con la misma curva que se dibuja, para que el número y la línea digan lo mismo.
    halves = [[d for f, d in rep["trace"] if (f >= 0.5) == second] for second in (False, True)]
    if all(halves):
        rep["drift"] = round(sum(halves[1]) / len(halves[1]) - sum(halves[0]) / len(halves[0]))


def _reps_title(reps: list[dict]) -> str:
    """Conclusión: compara el primer y el último tercio de las repeticiones iguales."""
    groups: dict[str, list[dict]] = {}
    for r in reps:
        groups.setdefault(r["label"], []).append(r)
    diffs = []
    for g in groups.values():
        if len(g) > 1:
            k = max(1, len(g) // 3)
            diffs.append(sum(r["pace"] for r in g[-k:]) / k - sum(r["pace"] for r in g[:k]) / k)
    if not diffs:
        return "Ritmo por repetición"
    avg = sum(diffs) / len(diffs)
    if avg >= 4:
        return "Las últimas salieron más lentas"
    if avg <= -4:
        return "Las últimas salieron más rápidas"
    return "Cerraste al mismo ritmo que empezaste"


def _clean(ax: Any) -> None:
    for name, spine in ax.spines.items():
        spine.set_visible(name == "bottom")
        spine.set_color(SOFT)
    ax.tick_params(length=0)


def _png(fig: Figure) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    return buf.getvalue()


def _head(fig: Figure, title: str, sub: str) -> None:
    h = fig.get_figheight()
    fig.text(0.06, 1 - 0.28 / h, title, fontsize=18, weight="bold", va="top")
    fig.text(0.06, 1 - 0.70 / h, sub, fontsize=12.5, color=MUTED, va="top")


def draw_reps(title: str, sub: str, reps: list[dict]) -> bytes:
    with matplotlib.rc_context(FONT):
        n = len(reps)
        xs = list(range(n))
        size = 15 if n <= 8 else 11.5 if n <= 12 else 8.5
        traces = sum(bool(r["trace"]) for r in reps) * 3 >= n  # si casi todas son cortas, no suma
        fig = Figure(figsize=(7.2, 8.2 if traces else 5.8), dpi=150, facecolor="white")
        _head(fig, title, sub)
        ax = fig.add_axes((0.11, 0.49, 0.85, 0.36) if traces else (0.06, 0.17, 0.9, 0.62))
        speed = [3600 / r["pace"] for r in reps]
        ax.bar(xs, speed, width=0.74, color=BLUE)
        for i, r in enumerate(reps):
            ax.text(i, speed[i] + max(speed) * 0.015, _pace(r["pace"]), ha="center", va="bottom",
                    fontsize=size, weight="bold")
            if r["hr"]:
                ax.text(i, max(speed) * 0.04, f"{r['hr']:.0f}", ha="center", va="bottom",
                        fontsize=min(size, 12), color="white")
        ax.set_ylim(0, max(speed) * 1.13)
        ax.set_yticks([])
        ax.set_xticks(xs)
        ax.set_xticklabels([r["label"].replace(" m", "") if n > 12 else r["label"] for r in reps], fontsize=min(size, 12), color=INK)
        ax.set_xlim(-0.55, n - 0.45)
        _clean(ax)
        note = "Arriba: ritmo por km (más alta = más rápida). En la barra: FC media."
        if traces:
            ax2 = fig.add_axes((0.11, 0.15, 0.85, 0.24))
            fig.text(0.06, 0.415, "¿Qué tan parejo fue cada una? (s/km contra su promedio)",
                     fontsize=12.5, weight="bold")
            lim = 35  # escala fija: así se puede comparar entre sesiones
            for i, r in enumerate(reps):
                ax2.axvspan(i - 0.4, i + 0.4, color=BAND, lw=0)
                if r["trace"]:
                    ax2.plot([i - 0.4 + 0.8 * f for f, _ in r["trace"]],
                             [max(-lim, min(lim, d)) for _, d in r["trace"]], color=BLUE, lw=1.8)
            ax2.axhline(0, color=MUTED, lw=1)
            ax2.set_ylim(lim, -lim)  # arriba = más rápido
            step = 20
            ax2.set_yticks([-step, 0, step])
            ax2.set_yticklabels([f"−{step}", "0", f"+{step}"])
            ax2.set_xticks(xs)
            ax2.set_xticklabels(["" if r["drift"] is None else f"{r['drift']:+d} s".replace("-", "−").replace("+0", "0")
                                 for r in reps], fontsize=min(size, 12), color=INK)
            ax2.set_xlim(-0.55, n - 0.45)
            _clean(ax2)
            note += ("\nAbajo: línea plana = parejo; arriba del 0 = más rápido. "
                     "El número es cuánto\ncambió la 2.ª mitad (+ = más lenta).")
            if any(not r["trace"] for r in reps):
                note += " Menos de 1': el GPS no alcanza."
        fig.text(0.06, 0.025, note, fontsize=10.5, color=MUTED, linespacing=1.45, va="bottom")
        return _png(fig)


def draw_curves(title: str, sub: str, stream: list, zones: list[float], marks: list[dict]) -> bytes:
    with matplotlib.rc_context(FONT):
        ts = [p[0] for p in stream]
        mins = [t / 60 for t in ts]
        sp = _smooth(ts, [p[1] or 0 for p in stream], 20)
        pace = [1000 / s if s > 1000 / WALK else float("nan") for s in sp]
        valid = sorted(p for p in pace if p == p)
        if not valid:
            raise garmin_core.GarminDataError("la actividad no tiene ritmo suficiente para graficar")
        fig = Figure(figsize=(7.2, 8), dpi=150, facecolor="white")
        _head(fig, title, sub)
        a1 = fig.add_axes((0.11, 0.49, 0.82, 0.34))
        a2 = fig.add_axes((0.11, 0.115, 0.82, 0.30), sharex=a1)
        for ax in (a1, a2):
            for m in marks:
                ax.axvspan(m["start"] / 60, m["end"] / 60, color=BAND, lw=0)
            ax.set_xlim(0, mins[-1])
            ax.grid(axis="y", color=GRID, lw=0.8)
            ax.set_axisbelow(True)
            _clean(ax)
        a1.plot(mins, pace, color=BLUE, lw=1.8)
        fast, slow = valid[int(len(valid) * 0.01)], valid[int(len(valid) * 0.98)]
        pad = max(10, (slow - fast) * 0.12)
        a1.set_ylim(slow + pad, fast - pad)
        a1.yaxis.set_major_locator(MultipleLocator(15 if slow - fast < 60 else 30 if slow - fast < 130 else 60))
        a1.yaxis.set_major_formatter(FuncFormatter(_pace))
        a1.tick_params(labelbottom=False)
        a1.set_title("Ritmo (min/km, arriba = más rápido)", loc="left", fontsize=12.5, color=INK)
        hr = [p[2] if p[2] else float("nan") for p in stream]
        a2.plot(mins, hr, color=ORANGE, lw=1.8)
        beats = [h for h in hr if h == h]
        if beats:
            lo, hi = min(beats[len(beats) // 20:] or beats) - 6, max(beats) + 6
            a2.set_ylim(lo, hi)
            shown = [(i, z) for i, z in enumerate(zones, 1) if lo < z < hi]
            if shown:
                a2.set_yticks([z for _, z in shown])
                for i, z in shown:
                    a2.text(mins[-1] * 1.008, z, f"Z{i}", va="bottom", fontsize=10.5, color=MUTED)
            else:
                a2.yaxis.set_major_locator(MaxNLocator(4))
        a2.set_title("Frecuencia cardíaca" + (" (líneas = inicio de cada zona)" if zones else ""),
                     loc="left", fontsize=12.5, color=INK)
        a2.set_xlabel("minutos")
        if marks:
            fig.text(0.06, 0.02, "Franjas celestes: parte de trabajo de la sesión.", fontsize=10.5, color=MUTED)
        return _png(fig)


def _halves(stream: list, start: float, end: float) -> dict | None:
    pts = [p for p in stream if start <= p[0] <= end and p[3] is not None]
    if len(pts) < 20:
        return None
    mid = min(range(len(pts)), key=lambda i: abs(pts[i][0] - (start + end) / 2))
    out = []
    for part in (pts[: mid + 1], pts[mid:]):
        dist = part[-1][3] - part[0][3]
        hrs = [p[2] for p in part if p[2]]
        if dist <= 0:
            return None
        out.append(((part[-1][0] - part[0][0]) / dist * 1000, sum(hrs) / len(hrs) if hrs else None))
    (p1, h1), (p2, h2) = out
    return {"first_half_pace": _pace(p1), "second_half_pace": _pace(p2), "pace_change_s": round(p2 - p1),
            "first_half_hr": round(h1) if h1 else None, "second_half_hr": round(h2) if h2 else None}


def _curves_title(h: dict | None) -> str:
    if not h:
        return "Ritmo y pulso"
    d = h["pace_change_s"]
    first = "Ritmo parejo" if abs(d) <= 5 else f"2.ª mitad {abs(d)} s/km más {'lenta' if d > 0 else 'rápida'}"
    if h["first_half_hr"] and h["second_half_hr"]:
        up = h["second_half_hr"] - h["first_half_hr"]
        return f"{first}, pulso {'estable' if abs(up) <= 3 else f'{up:+d} lpm'.replace('-', '−')}"
    return first


def session_chart(day: str | None = None, view: str = "auto", *, client: Any = None) -> dict:
    client = client or garmin_core.get_client()
    d = garmin_core._cdate(day)
    acts = garmin_core._call(client, "get_activities_by_date", d, d) or []
    runs = [a for a in acts if "running" in (garmin_core._dig(a, "activityType", "typeKey") or "")]
    if not runs:
        return {"error": f"no hay carreras el {d}"}
    a = max(runs, key=lambda r: r.get("activityTrainingLoad") or r.get("distance") or 0)
    aid = a["activityId"]
    name = (a.get("activityName") or "Carrera").split(" - ", 1)[-1]
    when = date.fromisoformat(d)
    sub = f"{_DAYS[when.weekday()]} {when.day}/{when.month} · {name}"
    sub = sub if len(sub) <= 62 else sub[:61] + "…"
    laps, stream = _laps(client, aid), _stream(client, aid)
    if not stream:
        return {"error": "la actividad no tiene datos para graficar"}
    reps = _reps(laps)
    # ¿Hay repeticiones de verdad? Varias, y con algo más lento en el medio.
    gaps = any(b["start"] - x["end"] > 5 for x, b in zip(reps, reps[1:]))
    has_reps = 2 <= len(reps) <= MAX_REPS and gaps
    if view == "reps" and not has_reps:
        return {"error": "no encontré repeticiones en esa sesión; usá view='curves'"}
    if view != "curves" and has_reps:
        for r in reps:
            _stability(r, stream)
        title = _reps_title(reps)
        return {
            "ok": True, "_image": draw_reps(title, sub, reps), "date": d, "name": name, "title": title,
            "reps": [{"rep": r["label"], "pace": _pace(r["pace"]), "avg_hr": round(r["hr"]) if r["hr"] else None,
                      "second_half_change_s_km": r["drift"]} for r in reps],
            "note": "second_half_change_s_km: + = la 2.ª mitad fue más lenta; null = muy corta para medirlo con GPS",
        }
    try:
        zones = [z["zoneLowBoundary"] for z in client.get_activity_hr_in_timezones(aid) or []]
    except Exception:  # noqa: BLE001 - las zonas son opcionales
        zones = []
    work = reps if has_reps or (len(reps) == 1 and reps[0]["secs"] < 0.85 * stream[-1][0]) else []
    halves = None if has_reps else _halves(stream, *((work[0]["start"], work[0]["end"]) if work else (0, stream[-1][0])))
    title = _curves_title(halves)
    return {"ok": True, "_image": draw_curves(title, sub, stream, zones, work), "date": d, "name": name,
            "title": title, "halves": halves, "halves_of": "parte de trabajo" if work else "toda la carrera"}


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "session_chart",
        "description": (
            "Dibuja y le manda al usuario el gráfico de UNA carrera con la señal completa de "
            "Garmin. Con repeticiones: ritmo y FC de cada una y qué tan parejo fue el ritmo "
            "adentro de cada una. Sin repeticiones (rodaje, tempo, fondo): curvas de ritmo y "
            "FC. Devuelve los números del gráfico, así que no hace falta activity_detail. Es "
            "la opción para graficar un entrenamiento; para comparar fechas usá make_chart."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "day": {"type": "string", "description": "'today', 'yesterday' o 'YYYY-MM-DD'."},
                "view": {
                    "type": "string", "enum": ["auto", "reps", "curves"],
                    "description": "Default auto. 'curves' si pregunta por el pulso o quiere ver toda la sesión minuto a minuto.",
                },
            },
            "required": ["day"],
        },
    },
}
