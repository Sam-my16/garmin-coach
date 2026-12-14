"""Servidor MCP remoto que expone los datos de Garmin como tools.

Transporte: streamable-http (para conectarlo a Claude como "custom connector",
a ChatGPT en developer mode, o a cualquier cliente MCP remoto).

Auth: header  Authorization: Bearer <MCP_AUTH_TOKEN>  (si la env está seteada).

Env:
  MCP_AUTH_TOKEN   token compartido; si falta, el server queda ABIERTO (sólo dev).
  PORT             puerto HTTP (default 8000). Fly setea PORT automáticamente.
  GARMIN_TOKENS_DIR  carpeta del token de Garmin.

Correr:
  python mcp_server.py            # HTTP en 0.0.0.0:$PORT, ruta /mcp
  python mcp_server.py --stdio    # modo stdio para pruebas locales con el Inspector
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

import garmin_core

load_dotenv(Path(__file__).resolve().parent / ".env")

AUTH_TOKEN = os.getenv("MCP_AUTH_TOKEN")
HOST = os.getenv("MCP_HOST", "0.0.0.0")
PORT = int(os.getenv("PORT") or os.getenv("MCP_PORT") or "8000")

mcp = FastMCP("garmin", host=HOST, port=PORT, stateless_http=True)


@mcp.tool()
def daily_summary(day: str | None = None) -> dict:
    """Vista general del día: pasos, calorías, FC, body battery, estrés y sueño.

    `day`: 'YYYY-MM-DD', 'today' o 'yesterday' (default: today).
    """
    return garmin_core.daily_summary(day)


@mcp.tool()
def sleep(day: str | None = None) -> dict:
    """Detalle del sueño de la noche que termina en `day` (score, fases, HRV)."""
    return garmin_core.sleep(day)


@mcp.tool()
def activities(limit: int = 5) -> dict:
    """Últimas `limit` actividades (nombre, tipo, distancia, ritmo, FC). 1-20."""
    return garmin_core.activities(limit)


@mcp.tool()
def activity_detail(day: str | None = None, sport: str | None = None) -> dict:
    """Actividades de una fecha con métricas completas y todas sus vueltas
    (distancia, tiempo, ritmo, FC, potencia, cadencia, desnivel).

    `day`: 'YYYY-MM-DD', 'today' o 'yesterday'. `sport`: filtro opcional
    ('running', 'cycling', ...).
    """
    return garmin_core.activity_detail(day, sport)


@mcp.tool()
def planned_workouts(start: str | None = None, days: int = 7) -> dict:
    """Entrenamientos planificados en el calendario de Garmin (los del entrenador,
    sincronizados desde TrainingPeaks), con sus pasos.

    `start`: 'YYYY-MM-DD' o 'today'. `days`: cuántos días desde start (1-31).
    """
    return garmin_core.planned_workouts(start, days)


@mcp.tool()
def body_battery(day: str | None = None) -> dict:
    """Curva de Body Battery del día (carga, descarga, máximo, mínimo, actual)."""
    return garmin_core.body_battery(day)


@mcp.tool()
def stress(day: str | None = None) -> dict:
    """Resumen de estrés del día (promedio, máximo, minutos por nivel)."""
    return garmin_core.stress(day)


@mcp.tool()
def hrv(day: str | None = None) -> dict:
    """Estado de HRV: promedio de anoche, estado y baseline."""
    return garmin_core.hrv(day)


class _BearerAuth:
    """Middleware ASGI mínimo: exige Authorization: Bearer <token> en cada request."""

    def __init__(self, app, token: str) -> None:
        self._app = app
        self._expected = f"Bearer {token}"

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            if headers.get(b"authorization", b"").decode() != self._expected:
                await send({
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [(b"content-type", b"application/json")],
                })
                await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
                return
        await self._app(scope, receive, send)


def build_app():
    """App ASGI del MCP con el middleware de bearer (si hay token)."""
    app = mcp.streamable_http_app()
    if AUTH_TOKEN:
        return _BearerAuth(app, AUTH_TOKEN)
    print("AVISO: MCP_AUTH_TOKEN no seteada; el servidor MCP queda abierto.", file=sys.stderr)
    return app


def serve_http(*, install_signal_handlers: bool = True) -> None:
    """Levanta el MCP por HTTP. `install_signal_handlers=False` para correrlo
    en un thread secundario (lo usa run.py)."""
    import uvicorn

    config = uvicorn.Config(build_app(), host=HOST, port=PORT, log_level="info")
    server = uvicorn.Server(config)
    if not install_signal_handlers:
        server.install_signal_handlers = lambda: None
    server.run()


def main(argv: list[str]) -> int:
    if "--stdio" in argv:
        mcp.run(transport="stdio")
        return 0
    serve_http()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
