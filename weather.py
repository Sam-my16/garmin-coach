"""Clima para el bot: pronóstico (y días recientes) por hora con Open-Meteo.

Open-Meteo es gratis y no pide clave. Sólo se le manda una ubicación
aproximada (coordenadas redondeadas a 2 decimales, ~1 km).

Ubicación por defecto: WEATHER_LAT / WEATHER_LON del .env si están; si no, el
punto de inicio de tu última actividad de Garmin. Con `place` se busca una
ciudad por nombre (geocoding de Open-Meteo), p. ej. si estás de viaje.

El clima de una actividad ya hecha NO sale de acá: Garmin lo registra y viene en
`activity_detail` (garmin_core).
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from datetime import date, timedelta
from typing import Any, Optional

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
TIMEOUT = 10
MAX_AHEAD_DAYS = 15  # Open-Meteo pronostica hasta 16 días
MAX_PAST_DAYS = 90
HOURS = range(5, 23)  # franja que interesa para entrenar

# Códigos WMO que usa Open-Meteo.
_WMO = {
    0: "despejado", 1: "mayormente despejado", 2: "parcialmente nublado", 3: "nublado",
    45: "niebla", 48: "niebla con escarcha",
    51: "llovizna débil", 53: "llovizna", 55: "llovizna intensa",
    56: "llovizna helada", 57: "llovizna helada intensa",
    61: "lluvia débil", 63: "lluvia", 65: "lluvia fuerte",
    66: "lluvia helada", 67: "lluvia helada fuerte",
    71: "nieve débil", 73: "nieve", 75: "nieve fuerte", 77: "granizo fino",
    80: "chaparrones débiles", 81: "chaparrones", 82: "chaparrones fuertes",
    85: "chaparrones de nieve", 86: "chaparrones de nieve fuertes",
    95: "tormenta", 96: "tormenta con granizo", 99: "tormenta con granizo fuerte",
}

_default_location: Optional[dict[str, Any]] = None


class WeatherError(RuntimeError):
    """No se pudo obtener el clima (red, ciudad desconocida, fecha fuera de rango)."""


def _get(url: str, params: dict[str, Any]) -> dict:
    full = url + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(full, headers={"User-Agent": "garmin-coach-bot"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise WeatherError(f"Open-Meteo no respondió: {exc}") from exc


def _day(day: Optional[str]) -> date:
    if day in (None, "", "today"):
        return date.today()
    if day == "tomorrow":
        return date.today() + timedelta(days=1)
    if day == "yesterday":
        return date.today() - timedelta(days=1)
    try:
        return date.fromisoformat(str(day))
    except ValueError as exc:
        raise WeatherError(f"fecha inválida: {day!r} (usá 'YYYY-MM-DD', 'today' o 'tomorrow')") from exc


def _geocode(place: str) -> dict[str, Any]:
    data = _get(GEOCODE_URL, {"name": place, "count": 1, "language": "es", "format": "json"})
    results = data.get("results") or []
    if not results:
        raise WeatherError(f"no encontré la ciudad {place!r}")
    r = results[0]
    name = ", ".join(x for x in (r.get("name"), r.get("admin1"), r.get("country")) if x)
    return {"name": name, "lat": r["latitude"], "lon": r["longitude"]}


def _last_activity_location() -> Optional[dict[str, Any]]:
    import garmin_core  # import tardío: weather no depende de Garmin para funcionar

    client = garmin_core.get_client()  # GarminAuthError sube: el bot la explica
    try:
        recent = client.get_activities(0, 10) or []
    except Exception as exc:  # noqa: BLE001
        raise WeatherError(f"no pude leer tu última actividad de Garmin: {exc}") from exc
    for a in recent:
        lat, lon = a.get("startLatitude"), a.get("startLongitude")
        if lat is not None and lon is not None:
            return {"name": a.get("locationName") or "inicio de tu última actividad",
                    "lat": lat, "lon": lon}
    return None


def default_location() -> dict[str, Any]:
    global _default_location
    if _default_location is None:
        lat, lon = os.getenv("WEATHER_LAT"), os.getenv("WEATHER_LON")
        if lat and lon:
            _default_location = {"name": os.getenv("WEATHER_PLACE") or "ubicación configurada",
                                 "lat": float(lat), "lon": float(lon)}
        else:
            loc = _last_activity_location()
            if loc is None:
                raise WeatherError(
                    "no sé dónde estás: pasá `place` o configurá WEATHER_LAT/WEATHER_LON"
                )
            _default_location = loc
    return _default_location


def forecast(day: Optional[str] = None, place: Optional[str] = None) -> dict:
    """Clima por hora (5 a 22 h) de un día, del pasado reciente o hasta 15 días adelante."""
    d = _day(day)
    today = date.today()
    if d > today + timedelta(days=MAX_AHEAD_DAYS):
        raise WeatherError(f"sólo hay pronóstico hasta {MAX_AHEAD_DAYS} días adelante")
    if d < today - timedelta(days=MAX_PAST_DAYS):
        raise WeatherError(f"sólo hay datos de los últimos {MAX_PAST_DAYS} días")

    loc = _geocode(place) if place else default_location()
    data = _get(FORECAST_URL, {
        "latitude": round(loc["lat"], 2),
        "longitude": round(loc["lon"], 2),
        "start_date": d.isoformat(),
        "end_date": d.isoformat(),
        "timezone": "auto",
        "wind_speed_unit": "kmh",
        "hourly": ",".join([
            "temperature_2m", "apparent_temperature", "dew_point_2m",
            "relative_humidity_2m", "precipitation_probability", "precipitation",
            "wind_speed_10m", "wind_gusts_10m", "weather_code",
        ]),
        "daily": "temperature_2m_min,temperature_2m_max,uv_index_max,sunrise,sunset",
    })

    h = data.get("hourly") or {}
    hours = []
    for i, t in enumerate(h.get("time") or []):
        hour = int(t[11:13])
        if hour not in HOURS:
            continue

        def v(key: str) -> Any:
            vals = h.get(key) or []
            return vals[i] if i < len(vals) else None

        hours.append({
            "hour": t[11:16],
            "temp_c": v("temperature_2m"),
            "feels_like_c": v("apparent_temperature"),
            "dew_point_c": v("dew_point_2m"),
            "humidity_pct": v("relative_humidity_2m"),
            "rain_prob_pct": v("precipitation_probability"),
            "rain_mm": v("precipitation"),
            "wind_kmh": v("wind_speed_10m"),
            "gusts_kmh": v("wind_gusts_10m"),
            "sky": _WMO.get(v("weather_code"), v("weather_code")),
        })

    daily = data.get("daily") or {}

    def first(key: str) -> Any:
        vals = daily.get(key) or []
        return vals[0] if vals else None

    return {
        "date": d.isoformat(),
        "place": loc["name"],
        "kind": "pronóstico" if d >= today else "observado/reanálisis",
        "min_c": first("temperature_2m_min"),
        "max_c": first("temperature_2m_max"),
        "uv_max": first("uv_index_max"),
        "sunrise": (first("sunrise") or "")[11:16] or None,
        "sunset": (first("sunset") or "")[11:16] or None,
        "hourly": hours,
    }


TOOL_SPEC: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "weather_forecast",
        "description": (
            "Clima hora por hora (5 a 22 h) de un día: temperatura, sensación térmica, "
            "punto de rocío, humedad, probabilidad de lluvia, viento y ráfagas, más "
            "mín/máx, UV y salida/puesta del sol. Sirve para planificar (hasta 15 días "
            "adelante) o para días recientes sin actividad. Para el clima de un "
            "entrenamiento ya hecho usá activity_detail, que trae el que registró Garmin."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "day": {
                    "type": "string",
                    "description": "'YYYY-MM-DD', 'today', 'tomorrow' o 'yesterday'. Default: today.",
                },
                "place": {
                    "type": "string",
                    "description": (
                        "Ciudad, sólo si el atleta está en otro lugar (p. ej. 'Mar del Plata'). "
                        "Sin esto se usa su ubicación habitual."
                    ),
                },
            },
        },
    },
}
