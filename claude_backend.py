"""Backend del bot que usa tu cuenta de Claude (Pro/Max) en vez de una API key.

Corre el agente con el Claude Agent SDK, que lanza Claude Code por debajo y usa
el login guardado por `claude` (comando `claude` → /login). No hace falta
ANTHROPIC_API_KEY; si está seteada, la sacamos para que no se cobre por API.

Se activa con MODEL_NAME=claude-code (modelo por defecto de tu plan) o
MODEL_NAME=claude-code/sonnet | claude-code/opus | claude-code/haiku.

Las mismas tools del bot (garmin_core + make_chart) se exponen como un servidor
MCP en el mismo proceso. Las tools propias de Claude Code (Bash, archivos, web)
quedan deshabilitadas: el agente sólo puede leer tus datos de Garmin y graficar.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any, Callable

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    create_sdk_mcp_server,
    query,
    tool,
)

log = logging.getLogger("garmin-bot.claude")

PREFIX = "claude-code"
SERVER = "garmin"
# Carpeta "de trabajo" del agente: Claude Code guarda ahí (en ~/.claude/projects)
# las sesiones, separadas de las de tus otros proyectos.
WORKDIR = Path(__file__).resolve().parent / ".claude_bot"


def is_claude_model(model_name: str) -> bool:
    return model_name == PREFIX or model_name.startswith(PREFIX + "/")


def _model_alias(model_name: str) -> str | None:
    _, _, alias = model_name.partition("/")
    return alias or None


def _build_server(
    tool_specs: list[dict[str, Any]],
    run_tool: Callable[[str, dict[str, Any]], dict],
    make_chart: Callable[[dict[str, Any], list[bytes]], dict],
    images: list[bytes],
):
    """Convierte los TOOL_SPECS (formato OpenAI) en tools MCP en proceso."""
    tools = []
    for spec in tool_specs:
        fn = spec["function"]
        name = fn["name"]

        async def handler(args: dict[str, Any], _name: str = name) -> dict[str, Any]:
            if _name == "make_chart":
                result = make_chart(args, images)
            else:
                result = await asyncio.to_thread(run_tool, _name, args)
            log.info("tool %s(%s) -> %s", _name, args, list(result))
            text = json.dumps(result, ensure_ascii=False, default=str)
            return {"content": [{"type": "text", "text": text}], "is_error": "error" in result}

        tools.append(tool(name, fn["description"], fn["parameters"])(handler))
    names = [f"mcp__{SERVER}__{spec['function']['name']}" for spec in tool_specs]
    return create_sdk_mcp_server(SERVER, tools=tools), names


async def reply(
    *,
    text: str,
    session_id: str | None,
    model_name: str,
    system_prompt: str,
    tool_specs: list[dict[str, Any]],
    run_tool: Callable[[str, dict[str, Any]], dict],
    make_chart: Callable[[dict[str, Any], list[bytes]], dict],
    images: list[bytes],
    max_turns: int,
) -> tuple[str, str | None]:
    """Responde `text` continuando la sesión `session_id` (None = conversación nueva).

    Devuelve (respuesta, id de sesión para el próximo mensaje).
    """
    # Con ANTHROPIC_API_KEY presente, Claude Code la usaría y cobraría por API.
    os.environ.pop("ANTHROPIC_API_KEY", None)
    WORKDIR.mkdir(exist_ok=True)

    server, allowed = _build_server(tool_specs, run_tool, make_chart, images)
    options = ClaudeAgentOptions(
        system_prompt=system_prompt,
        model=_model_alias(model_name),
        mcp_servers={SERVER: server},
        tools=[],  # sin Bash/Read/Write/WebFetch/... de Claude Code
        allowed_tools=allowed,  # las de Garmin, sin pedir permiso
        setting_sources=[],  # no cargar CLAUDE.md, hooks ni settings del usuario
        max_turns=max_turns,
        resume=session_id,
        cwd=str(WORKDIR),
    )

    texts: list[str] = []
    new_session = session_id
    result_error: str | None = None
    async for msg in query(prompt=text, options=options):
        if isinstance(msg, AssistantMessage):
            texts.extend(b.text for b in msg.content if isinstance(b, TextBlock))
        elif isinstance(msg, ResultMessage):
            new_session = msg.session_id
            if msg.is_error:
                result_error = msg.subtype
                if msg.result:
                    result_error += f": {msg.result}"
            elif msg.result:
                texts = [msg.result]  # el texto final de la respuesta

    if result_error:
        if "max_turns" in result_error:
            return "Me quedé dando vueltas consultando datos. Probá reformular la pregunta.", new_session
        raise RuntimeError(f"Claude Code: {result_error}")
    return ("\n\n".join(t for t in texts if t.strip()) or "(sin respuesta)"), new_session
