"""Uso local rápido: imprime el resumen de Garmin del día y un consejo del LLM.

Es un envoltorio fino sobre `garmin_core`. Para el acceso remoto (Telegram / MCP)
ver `bot.py` y `mcp_server.py`.

  python main.py                # hoy
  python main.py --day yesterday
  python main.py --no-ai        # sólo métricas, sin llamar al LLM
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from dotenv import load_dotenv
from litellm import completion

import garmin_core

load_dotenv(Path(__file__).resolve().parent / ".env")


def _format(summary: dict, sleep: dict) -> str:
    return (
        f"🏃 Pasos: {summary.get('steps')}\n"
        f"❤️ FC reposo: {summary.get('resting_hr')} ppm\n"
        f"🔋 Body Battery (máx/mín): {summary.get('body_battery_high')}/{summary.get('body_battery_low')}\n"
        f"😰 Estrés promedio: {summary.get('avg_stress')}\n"
        f"💤 Sleep score: {sleep.get('sleep_score')} "
        f"({sleep.get('total_sleep_min')} min)"
    )


def _ai_advice(summary: dict, sleep: dict) -> str:
    model = os.getenv("MODEL_NAME", "gemini/gemini-3-flash-preview")
    prompt = (
        "Actuá como entrenador personal experto en salud y bienestar. "
        "Analizá estas métricas de tu atleta y dame un párrafo breve (máx 4 "
        "oraciones) con el análisis y una sugerencia de actividad para el resto "
        f"del día.\n\nResumen: {summary}\nSueño: {sleep}"
    )
    resp = completion(model=model, messages=[{"role": "user", "content": prompt}])
    return resp.choices[0].message.content


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", default="today", help="today | yesterday | YYYY-MM-DD")
    parser.add_argument("--no-ai", action="store_true", help="no llamar al LLM")
    args = parser.parse_args()

    try:
        client = garmin_core.get_client()
    except garmin_core.GarminAuthError as exc:
        raise SystemExit(f"Auth de Garmin: {exc}")

    summary = garmin_core.daily_summary(args.day, client=client)
    sleep = garmin_core.sleep(args.day, client=client)

    print(f"\nDatos de Garmin para {summary['date']}:")
    print(_format(summary, sleep))

    if args.no_ai:
        return

    print("\n" + "=" * 40)
    print("🤖 CONSEJO DEL AI COACH")
    print("=" * 40)
    try:
        print(_ai_advice(summary, sleep))
    except Exception as exc:  # noqa: BLE001
        print(f"(No se pudo generar el análisis con IA: {exc})")
    print("=" * 40 + "\n")


if __name__ == "__main__":
    main()
