"""Gráficos PNG para el bot de Telegram (matplotlib, backend sin pantalla).

`render_chart` recibe una especificación simple (la arma el LLM a partir de los
datos de Garmin) y devuelve los bytes del PNG.
"""

from __future__ import annotations

import io
import textwrap
from typing import Any

import matplotlib

matplotlib.use("Agg")
from matplotlib.figure import Figure  # noqa: E402  (después de elegir backend)
from matplotlib.ticker import FuncFormatter, MaxNLocator  # noqa: E402

# Paleta categórica fija (en orden). La 1.ª serie va llena; las demás suman otro
# marcador o trazo para no depender sólo del color.
_COLORS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#6250d6"]
_STYLES = [("-", "o"), ("--", "s"), ("-.", "^"), (":", "D"), ("-", "v"), ("--", "P")]
_INK, _MUTED = "#1f1f1d", "#6b6a65"
_FONT = {"font.family": ["Segoe UI", "DejaVu Sans"], "font.size": 13, "text.color": _INK,
         "axes.labelcolor": _MUTED, "xtick.color": _MUTED, "ytick.color": _MUTED}

CHART_SPEC: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "make_chart",
        "description": (
            "Genera un gráfico PNG y se lo manda al usuario por Telegram, para "
            "comparar fechas o ver una evolución (para una sola carrera usá "
            "session_chart). Pasá los valores que traen las otras herramientas, sin "
            "inventar; para ritmo, segundos por km con y_format='pace'. "
            "Reglas: un gráfico por idea y nunca dos con los mismos datos; con 1 o 2 "
            "números no grafiques, decilos; no mezcles unidades distintas (ritmo y FC "
            "van en gráficos separados); máximo 3 series. "
            "Ejemplos: km por semana -> bar, una serie, reference = promedio; misma "
            "sesión en dos fechas -> line, una serie por fecha, x = repetición; HRV o "
            "sueño de 2 semanas -> line, una serie, reference = su valor habitual; "
            "peso en sentadilla por sesión -> line, una serie."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "La conclusión en pocas palabras ('Subiste de 30 a 40 km'), no el tema. Tiene que ser cierta según los valores."},
                "kind": {"type": "string", "enum": ["line", "bar"], "description": "Default line."},
                "x_labels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Etiquetas del eje X (p. ej. '1↑','2↓' o 'km 1').",
                },
                "series": {
                    "type": "array",
                    "description": "Una entrada por serie (p. ej. una por fecha). Máx. 6.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "values": {
                                "type": "array",
                                "items": {"type": "number"},
                                "description": "Un valor por x_label, en el mismo orden.",
                            },
                        },
                        "required": ["name", "values"],
                    },
                },
                "subtitle": {"type": "string", "description": "Qué se ve y de cuándo (p. ej. 'Km por semana, 16/11 al 13/12')."},
                "reference": {
                    "type": "object",
                    "description": "Línea horizontal de comparación: objetivo, promedio o valor habitual. Sólo si sale de los datos o del plan.",
                    "properties": {"value": {"type": "number"}, "label": {"type": "string"}},
                    "required": ["value", "label"],
                },
                "y_label": {"type": "string", "description": "Unidad del eje Y (p. ej. 'W', 'lpm', 'min/km')."},
                "y_format": {
                    "type": "string",
                    "enum": ["number", "pace"],
                    "description": "'pace': los valores son s/km; se muestran como m:ss y el eje se invierte (arriba = más rápido).",
                },
            },
            "required": ["title", "x_labels", "series"],
        },
    },
}


def _fmt_pace(v: float, _pos: Any = None) -> str:
    m, s = divmod(int(round(v)), 60)
    return f"{m}:{s:02d}"


def _fmt(v: float, y_format: str) -> str:
    return _fmt_pace(v) if y_format == "pace" else f"{v:.1f}".rstrip("0").rstrip(".").replace(".", ",")


def render_chart(
    title: str,
    x_labels: list[str],
    series: list[dict[str, Any]],
    kind: str = "line",
    y_label: str | None = None,
    y_format: str = "number",
    subtitle: str | None = None,
    reference: dict[str, Any] | None = None,
) -> bytes:
    if not x_labels or not series:
        raise ValueError("faltan x_labels o series")
    if len(series) > len(_COLORS):
        raise ValueError(f"máximo {len(_COLORS)} series")
    n = len(x_labels)
    for s in series:
        vals = list(s.get("values") or [])
        if len(vals) != n:
            raise ValueError(
                f"la serie '{s.get('name')}' tiene {len(vals)} valores y hay {n} x_labels"
            )
    pace = y_format == "pace"
    if pace and any(v is not None and v <= 0 for s in series for v in s["values"]):
        raise ValueError("con y_format='pace' los valores son segundos por km, mayores que 0")
    ref = reference if reference and reference.get("value") is not None else None
    if ref and pace and ref["value"] <= 0:
        raise ValueError("reference en s/km tiene que ser mayor que 0")

    with matplotlib.rc_context(_FONT):
        fig = Figure(figsize=(7.2, 5.8), dpi=150, facecolor="white")
        title = "\n".join(textwrap.wrap(title, 44)[:2])
        top = 0.955 - 0.07 * title.count("\n")
        fig.text(0.06, 0.955, title, fontsize=17, weight="bold", va="top")
        if subtitle:
            fig.text(0.06, top - 0.075, subtitle[:70], fontsize=12.5, color=_MUTED, va="top")
        ax = fig.add_subplot()
        xs = list(range(n))
        few = n * len(series) <= 12  # con pocos puntos, el valor va escrito al lado
        # Barras de ritmo: la altura es la velocidad, así más alta = más rápido.
        height = (lambda v: 3600 / v) if pace and kind == "bar" else (lambda v: v)

        if kind == "bar":
            width = 0.78 / len(series)
            for i, s in enumerate(series):
                pts = [(x - 0.39 + width * (i + 0.5), v) for x, v in zip(xs, s["values"]) if v is not None]
                ax.bar([x for x, _ in pts], [height(v) for _, v in pts], width=width * 0.94,
                       color=_COLORS[i], label=s.get("name"))
                if few:
                    for x, v in pts:
                        ax.annotate(_fmt(v, y_format), (x, height(v)), xytext=(0, 4 if v >= 0 else -4),
                                    textcoords="offset points", ha="center",
                                    va="bottom" if v >= 0 else "top", fontsize=12, weight="bold")
            ax.margins(y=0.12)
        else:
            for i, s in enumerate(series):
                ls, mk = _STYLES[i]
                vals = [v if v is not None else float("nan") for v in s["values"]]
                ax.plot(xs, vals, linestyle=ls, marker=mk, markersize=7, linewidth=2.2,
                        color=_COLORS[i], label=s.get("name"), markeredgecolor="white",
                        markeredgewidth=1)
                if few and len(series) == 1:
                    for x, v in zip(xs, vals):
                        if v == v:
                            ax.annotate(_fmt(v, y_format), (x, v), xytext=(0, 8),
                                        textcoords="offset points", ha="center", fontsize=12, weight="bold")
            ax.margins(y=0.15)
            if pace:
                ax.yaxis.set_major_formatter(FuncFormatter(_fmt_pace))
                ax.yaxis.set_major_locator(MaxNLocator(6, steps=[1, 1.5, 2, 3, 5, 6, 10]))
                ax.invert_yaxis()

        if ref:
            y = height(ref["value"])
            ax.axhline(y, color=_INK, linewidth=1.2, linestyle=(0, (4, 3)))
            ax.set_title(f"- - {ref.get('label') or 'referencia'}: {_fmt(ref['value'], y_format)}",
                         loc="right", fontsize=11.5, color=_INK)

        step = max(1, -(-n // 12))  # como mucho ~12 etiquetas
        ax.set_xticks(xs[::step])
        longest = max(len(x) for x in x_labels)
        crowded = len(xs[::step]) * longest > 60
        ax.set_xticklabels(x_labels[::step], fontsize=11, rotation=35 if crowded else 0,
                           ha="right" if crowded else "center")
        if kind == "bar" and few:
            ax.set_yticks([])
        else:
            if kind == "bar" and pace:
                ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: _fmt_pace(3600 / v) if v > 0 else ""))
            ax.grid(axis="y", color="#e6e5de", linewidth=0.8)
        hint = "arriba = más rápido" if pace else ""
        label = " · ".join(t for t in (y_label, hint) if t)
        if label:
            ax.set_title(label, loc="left", fontsize=11.5, color=_MUTED)
        ax.set_axisbelow(True)
        for side, spine in ax.spines.items():
            spine.set_visible(side == "bottom")
            spine.set_color("#c9c8c0")
        ax.tick_params(length=0)
        if len(series) > 1:
            fig.legend(*ax.get_legend_handles_labels(), frameon=False, ncols=min(len(series), 3),
                       loc="lower left", bbox_to_anchor=(0.04, 0.005), fontsize=12)
        fig.tight_layout(rect=(0.03, 0.08 if len(series) > 1 else 0.02, 0.98,
                               top - (0.13 if subtitle else 0.08)))

        buf = io.BytesIO()
        fig.savefig(buf, format="png")
        return buf.getvalue()
