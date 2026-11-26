"""Gráficos PNG para el bot de Telegram (matplotlib, backend sin pantalla).

`render_chart` recibe una especificación simple (la arma el LLM a partir de los
datos de Garmin) y devuelve los bytes del PNG.
"""

from __future__ import annotations

import io
from typing import Any

import matplotlib

matplotlib.use("Agg")
from matplotlib.figure import Figure  # noqa: E402  (después de elegir backend)
from matplotlib.ticker import FuncFormatter  # noqa: E402

# Paleta categórica fija (en orden) + estilos de línea/marcador para no
# depender sólo del color.
_COLORS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#6250d6"]
_STYLES = [("--", "o"), ("-", "s"), ("-.", "^"), (":", "D"), ("-", "v"), ("--", "P")]

CHART_SPEC: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "make_chart",
        "description": (
            "Genera un gráfico PNG y se lo manda al usuario por Telegram. Usalo "
            "cuando pidan un gráfico o una comparación visual. Pasá los valores "
            "ya calculados a partir de las otras herramientas (no inventes). Para "
            "ritmo usá segundos por km (campo pace_s_per_km) con y_format='pace'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Título corto."},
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


def render_chart(
    title: str,
    x_labels: list[str],
    series: list[dict[str, Any]],
    kind: str = "line",
    y_label: str | None = None,
    y_format: str = "number",
) -> bytes:
    if not x_labels or not series:
        raise ValueError("faltan x_labels o series")
    series = series[: len(_COLORS)]
    n = len(x_labels)
    for s in series:
        vals = list(s.get("values") or [])
        if len(vals) != n:
            raise ValueError(
                f"la serie '{s.get('name')}' tiene {len(vals)} valores y hay {n} x_labels"
            )

    fig = Figure(figsize=(9, 4.8), dpi=150)
    ax = fig.add_subplot()
    xs = list(range(n))

    if kind == "bar":
        width = 0.8 / len(series)
        for i, s in enumerate(series):
            offs = [x - 0.4 + width * (i + 0.5) for x in xs]
            vals = [v if v is not None else 0 for v in s["values"]]
            ax.bar(offs, vals, width=width * 0.9, color=_COLORS[i], label=s["name"],
                   hatch=None if i == 0 else "//", edgecolor="white", linewidth=0.5)
    else:
        for i, s in enumerate(series):
            ls, mk = _STYLES[i]
            ax.plot(xs, [v if v is not None else float("nan") for v in s["values"]],
                    linestyle=ls, marker=mk, markersize=5, linewidth=2,
                    color=_COLORS[i], label=s["name"],
                    markeredgecolor="white", markeredgewidth=1)

    ax.set_xticks(xs)
    ax.set_xticklabels(x_labels, fontsize=8 if n > 12 else 10)
    if y_format == "pace":
        ax.yaxis.set_major_formatter(FuncFormatter(_fmt_pace))
        ax.invert_yaxis()
    if y_label:
        ax.set_ylabel(y_label + (" (arriba = más rápido)" if y_format == "pace" else ""))

    ax.set_title(title, fontsize=13, loc="left")
    ax.grid(axis="y", color="#e1e0d9", linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.spines["left"].set_color("#c3c2b7")
    ax.spines["bottom"].set_color("#c3c2b7")
    ax.tick_params(colors="#52514e")
    if len(series) > 1:
        ax.legend(frameon=False, ncols=min(len(series), 4), loc="upper left",
                  bbox_to_anchor=(0, -0.08))
    fig.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    return buf.getvalue()
