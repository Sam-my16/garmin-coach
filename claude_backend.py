"""Backend del bot que usa tu cuenta de Claude (Pro/Max) en vez de una API key.

Corre el agente con el Claude Agent SDK, que lanza Claude Code por debajo y usa
el login guardado por `claude` (comando `claude` → /login). No hace falta
ANTHROPIC_API_KEY; si está seteada, la sacamos para que no se cobre por API.

Se activa con MODEL_NAME=claude-code (modelo por defecto de tu plan) o
MODEL_NAME=claude-code/sonnet | claude-code/opus | claude-code/haiku.

Las mismas tools del bot (garmin_core + make_chart) se exponen como un servidor
MCP en el mismo proceso. Las tools propias de Claude Code (Bash, archivos, web)
quedan deshabilitadas: el agente sólo puede leer tus datos de Garmin y graficar.

Además puede usar conectores de tu cuenta de claude.ai (p. ej. Strava): los que
nombres en CLAUDE_CONNECTORS (default "Strava"). Claude Code carga todos tus
conectores; los demás (Gmail, Drive, ...) se ocultan con disallowed_tools, que
no toca tu configuración de Claude Code.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
    create_sdk_mcp_server,
    tool,
)

log = logging.getLogger("garmin-bot.claude")

PREFIX = "claude-code"
SERVER = "garmin"
# Carpeta "de trabajo" del agente: Claude Code guarda ahí (en ~/.claude/projects)
# las sesiones, separadas de las de tus otros proyectos.
WORKDIR = Path(__file__).resolve().parent / ".claude_bot"

# Conectores de claude.ai que el bot puede usar ("Strava" = "claude.ai Strava").
CONNECTORS = [
    c.strip() for c in os.getenv("CLAUDE_CONNECTORS", "Strava").split(",") if c.strip()
]
CONNECT_TIMEOUT = 20  # segundos esperando que conecten
CONNECTORS_PROMPT = (
    " También tenés acceso de sólo lectura a la cuenta de Strava del atleta "
    "(herramientas mcp__claude_ai_Strava__*): usalas cuando pregunten por Strava, "
    "segmentos, mejores marcas, equipo, clubes o actividades que no estén en Garmin."
)
# Conectores de claude.ai que hay que ocultar; None = todavía no los descubrimos.
_hidden: set[str] | None = None


def _connector_name(name: str) -> str:
    return "claude.ai " + name


def _tool_prefix(server_name: str) -> str:
    """'claude.ai Google Drive' -> 'mcp__claude_ai_Google_Drive' (así nombra las tools)."""
    return "mcp__" + re.sub(r"[^A-Za-z0-9_-]", "_", server_name)


def _claudeai_servers(status: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        s
        for s in status.get("mcpServers", [])
        if (s.get("config") or {}).get("type") == "claudeai-proxy"
        or s["name"].startswith("claude.ai ")
    ]


async def _wait_connectors(client: ClaudeSDKClient) -> list[dict[str, Any]]:
    """Espera a que los conectores pedidos dejen de estar 'pending' (conectan en
    segundo plano y si no, el modelo no ve sus tools). Devuelve los de claude.ai."""
    wanted = {_connector_name(c) for c in CONNECTORS}
    deadline = time.monotonic() + CONNECT_TIMEOUT
    while True:
        servers = _claudeai_servers(await client.get_mcp_status())
        states = {s["name"]: s["status"] for s in servers}
        if all(states.get(n, "pending") != "pending" for n in wanted):
            break
        if time.monotonic() > deadline:
            log.warning("conectores sin conectar tras %ss: %s", CONNECT_TIMEOUT, states)
            break
        await asyncio.sleep(0.5)
    for n in wanted:
        if states.get(n) != "connected":
            log.warning("conector %s no disponible (%s)", n, states.get(n, "no está en tu cuenta"))
    return servers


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

    global _hidden
    server, allowed = _build_server(tool_specs, run_tool, make_chart, images)
    allowed += [_tool_prefix(_connector_name(c)) for c in CONNECTORS]
    if "Strava" in CONNECTORS:
        system_prompt += CONNECTORS_PROMPT

    def options() -> ClaudeAgentOptions:
        return ClaudeAgentOptions(
            system_prompt=system_prompt,
            model=_model_alias(model_name),
            mcp_servers={SERVER: server},
            tools=[],  # sin Bash/Read/Write/WebFetch/... de Claude Code
            allowed_tools=allowed,  # Garmin + conectores elegidos, sin pedir permiso
            disallowed_tools=sorted(_tool_prefix(n) for n in _hidden or ()),
            setting_sources=[],  # no cargar CLAUDE.md, hooks ni settings del usuario
            max_turns=max_turns,
            resume=session_id,
            cwd=str(WORKDIR),
        )

    # Abrimos el cliente, esperamos a los conectores y miramos qué otros conectores
    # de claude.ai cargó. Si aparece alguno que no estaba oculto (la 1.ª vez, o si
    # agregaste uno nuevo), lo ocultamos y reabrimos antes de mandar el mensaje.
    wanted = {_connector_name(c) for c in CONNECTORS}
    for _ in range(2):
        client = ClaudeSDKClient(options())
        await client.connect()
        try:
            servers = await _wait_connectors(client)
        except BaseException:
            await client.disconnect()
            raise
        others = {s["name"] for s in servers} - wanted
        if others <= (_hidden or set()):
            break
        _hidden = (_hidden or set()) | others
        log.info("conectores de claude.ai ocultos para el bot: %s", sorted(_hidden))
        await client.disconnect()
    else:
        raise RuntimeError("no pude ocultar los conectores de claude.ai que no usa el bot")

    try:
        texts, new_session, result_error = await _ask(client, text, session_id)
    finally:
        await client.disconnect()

    if result_error:
        if "max_turns" in result_error:
            return "Me quedé dando vueltas consultando datos. Probá reformular la pregunta.", new_session
        raise RuntimeError(f"Claude Code: {result_error}")
    return ("\n\n".join(t for t in texts if t.strip()) or "(sin respuesta)"), new_session


async def _ask(
    client: ClaudeSDKClient, text: str, session_id: str | None
) -> tuple[list[str], str | None, str | None]:
    texts: list[str] = []
    new_session = session_id
    result_error: str | None = None
    await client.query(text)
    async for msg in client.receive_response():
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
    return texts, new_session, result_error
