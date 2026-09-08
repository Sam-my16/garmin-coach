"""Punto de entrada para el host: corre el bot de Telegram y el servidor MCP
en el mismo proceso (una sola máquina, un solo volumen para el token).

El MCP va en un thread secundario (sin signal handlers); el bot en el main.

Variables:
  RUN_BOT=1/0   (default 1)  arrancar el bot de Telegram
  RUN_MCP=1/0   (default 1)  arrancar el servidor MCP HTTP
"""

from __future__ import annotations

import os
import threading

import bot
import mcp_server


def _mcp_thread() -> None:
    mcp_server.serve_http(install_signal_handlers=False)


def main() -> None:
    run_bot = os.getenv("RUN_BOT", "1") == "1"
    run_mcp = os.getenv("RUN_MCP", "1") == "1"

    if run_mcp:
        threading.Thread(target=_mcp_thread, name="mcp-http", daemon=True).start()

    if run_bot:
        bot.main()  # bloquea en el main thread (run_polling)
    elif run_mcp:
        # sólo MCP: mantener vivo el proceso
        threading.Event().wait()
    else:
        raise SystemExit("Nada para correr: RUN_BOT y RUN_MCP en 0.")


if __name__ == "__main__":
    main()
