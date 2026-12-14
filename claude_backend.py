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
# Se guardan en HIDDEN_FILE para no abrir Claude Code dos veces tras cada reinicio.
_hidden: set[str] | None = None
HIDDEN_FILE = WORKDIR / "hidden_connectors.json"
# Minutos sin mensajes tras los que se cierra el Claude Code abierto de un chat.
IDLE_TIMEOUT = int(os.getenv("CLAUDE_IDLE_MINUTES", "30")) * 60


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


def _load_hidden() -> set[str] | None:
    try:
        return set(json.loads(HIDDEN_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def _save_hidden(names: set[str]) -> None:
    try:
        HIDDEN_FILE.write_text(json.dumps(sorted(names), ensure_ascii=False), encoding="utf-8")
    except OSError:
        log.warning("no pude guardar %s", HIDDEN_FILE, exc_info=True)


def _build_server(tool_specs: list[dict[str, Any]], ctx: dict[str, Any]):
    """Convierte los TOOL_SPECS (formato OpenAI) en tools MCP en proceso.

    El servidor vive mientras viva el proceso de Claude Code del chat, así que
    los handlers leen de `ctx` lo que cambia en cada mensaje (imágenes, etc.).
    """
    tools = []
    for spec in tool_specs:
        fn = spec["function"]
        name = fn["name"]

        async def handler(args: dict[str, Any], _name: str = name) -> dict[str, Any]:
            ctx["tool_calls"] += 1
            if _name == "make_chart":
                result = ctx["make_chart"](args, ctx["images"])
            else:
                result = await asyncio.to_thread(ctx["run_tool"], _name, args)
            log.info("tool %s(%s) -> %s", _name, args, list(result))
            text = json.dumps(result, ensure_ascii=False, default=str)
            return {"content": [{"type": "text", "text": text}], "is_error": "error" in result}

        tools.append(tool(name, fn["description"], fn["parameters"])(handler))
    names = [f"mcp__{SERVER}__{spec['function']['name']}" for spec in tool_specs]
    return create_sdk_mcp_server(SERVER, tools=tools), names


class _Chat:
    """Un proceso de Claude Code abierto para un chat, reutilizado entre mensajes.

    Abrirlo cuesta ~5 s (arrancar el CLI, cargar tools, conectar Strava), así que
    lo mantenemos vivo. El SDK no deja usar un cliente desde distintas tareas de
    asyncio, y el bot atiende cada mensaje en una tarea nueva: por eso el cliente
    vive en una tarea propia (`_run`) que recibe los mensajes por una cola.
    """

    def __init__(
        self,
        *,
        key: Any,
        model_name: str,
        system_prompt: str,
        session_id: str | None,
        tool_specs: list[dict[str, Any]],
        max_turns: int,
    ) -> None:
        self.key = key
        self.model_name = model_name
        self.system_prompt = system_prompt  # sin CONNECTORS_PROMPT, para comparar
        self.session_id = session_id
        self.ctx: dict[str, Any] = {}
        self._tool_specs = tool_specs
        self._max_turns = max_turns
        self._queue: asyncio.Queue = asyncio.Queue()
        self._task = asyncio.create_task(self._run(), name=f"claude-chat-{key}")

    def matches(self, *, model_name: str, system_prompt: str, session_id: str | None) -> bool:
        return (
            not self._task.done()
            # Si el bot se reinició (run_forever), la tarea es de un loop ya cerrado.
            and self._task.get_loop() is asyncio.get_running_loop()
            and self.model_name == model_name
            and self.system_prompt == system_prompt
            and self.session_id == session_id
        )

    def close(self) -> None:
        if not self._task.done() and self._task.get_loop() is asyncio.get_running_loop():
            self._queue.put_nowait(None)

    async def wait_closed(self, timeout: float) -> None:
        if self._task.done() or self._task.get_loop() is not asyncio.get_running_loop():
            return
        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            self._task.cancel()

    async def ask(self, text: str, ctx: dict[str, Any]) -> tuple[list[str], str | None, str | None]:
        fut = asyncio.get_running_loop().create_future()
        self._queue.put_nowait((text, ctx, fut))
        return await fut

    def _options(self) -> ClaudeAgentOptions:
        server, allowed = _build_server(self._tool_specs, self.ctx)
        allowed += [_tool_prefix(_connector_name(c)) for c in CONNECTORS]
        system_prompt = self.system_prompt
        if "Strava" in CONNECTORS:
            system_prompt += CONNECTORS_PROMPT
        return ClaudeAgentOptions(
            system_prompt=system_prompt,
            model=_model_alias(self.model_name),
            mcp_servers={SERVER: server},
            tools=[],  # sin Bash/Read/Write/WebFetch/... de Claude Code
            allowed_tools=allowed,  # Garmin + conectores elegidos, sin pedir permiso
            disallowed_tools=sorted(_tool_prefix(n) for n in _hidden or ()),
            setting_sources=[],  # no cargar CLAUDE.md, hooks ni settings del usuario
            max_turns=self._max_turns,
            resume=self.session_id,
            cwd=str(WORKDIR),
        )

    async def _connect(self) -> ClaudeSDKClient:
        """Abre el cliente y espera a los conectores. Si Claude Code cargó algún
        conector de claude.ai que no estaba oculto (la 1.ª vez, o si agregaste uno
        nuevo), lo ocultamos y reabrimos antes de usarlo."""
        global _hidden
        wanted = {_connector_name(c) for c in CONNECTORS}
        for _ in range(2):
            client = ClaudeSDKClient(self._options())
            await client.connect()
            try:
                servers = await _wait_connectors(client)
            except BaseException:
                await client.disconnect()
                raise
            others = {s["name"] for s in servers} - wanted
            if others <= (_hidden or set()):
                return client
            _hidden = (_hidden or set()) | others
            _save_hidden(_hidden)
            log.info("conectores de claude.ai ocultos para el bot: %s", sorted(_hidden))
            await client.disconnect()
        raise RuntimeError("no pude ocultar los conectores de claude.ai que no usa el bot")

    async def _run(self) -> None:
        client: ClaudeSDKClient | None = None
        pending = None
        try:
            while True:
                try:
                    item = await asyncio.wait_for(self._queue.get(), IDLE_TIMEOUT)
                except asyncio.TimeoutError:
                    log.info("chat %s sin uso hace %ss: cierro Claude Code", self.key, IDLE_TIMEOUT)
                    return
                if item is None:
                    return
                text, ctx, pending = item
                self.ctx.update(ctx, tool_calls=0)
                t0 = time.monotonic()
                reused = client is not None
                if client is None:
                    client = await self._connect()
                t1 = time.monotonic()
                result = await _ask(client, text, self.session_id)
                self.session_id = result[1]
                log.info(
                    "claude: %.1f s (abrir Claude Code %s, modelo+tools %.1f s, %d tools)",
                    time.monotonic() - t0,
                    "reutilizado" if reused else f"{t1 - t0:.1f} s",
                    time.monotonic() - t1,
                    self.ctx["tool_calls"],
                )
                if not pending.done():
                    pending.set_result(result)
                pending = None
                if result[2]:  # error: mejor arrancar limpio el próximo mensaje
                    return
        except BaseException as exc:
            if pending is not None and not pending.done():
                pending.set_exception(exc if isinstance(exc, Exception) else RuntimeError(repr(exc)))
            if not isinstance(exc, Exception):
                raise
            log.exception("chat %s: Claude Code falló", self.key)
        finally:
            if _chats.get(self.key) is self:
                del _chats[self.key]
            while not self._queue.empty():
                item = self._queue.get_nowait()
                if item is not None and not item[2].done():
                    item[2].set_exception(RuntimeError("se cerró la sesión de Claude Code"))
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:  # noqa: BLE001
                    log.warning("error cerrando Claude Code", exc_info=True)


_chats: dict[Any, _Chat] = {}


async def close_all(timeout: float = 10.0) -> None:
    """Cierra los Claude Code abiertos (al apagar el bot), para no dejar
    procesos claude.exe huérfanos."""
    chats = list(_chats.values())
    _chats.clear()
    for chat in chats:
        chat.close()
    await asyncio.gather(*(c.wait_closed(timeout) for c in chats))


async def reply(
    *,
    chat_key: Any,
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

    Reutiliza el proceso de Claude Code abierto para `chat_key` si sigue en la
    misma sesión con el mismo modelo y system prompt (que cambia con el día o
    cuando cambia la memoria); si no, lo cierra y abre otro retomando la sesión.

    Devuelve (respuesta, id de sesión para el próximo mensaje).
    """
    global _hidden
    # Con ANTHROPIC_API_KEY presente, Claude Code la usaría y cobraría por API.
    os.environ.pop("ANTHROPIC_API_KEY", None)
    WORKDIR.mkdir(exist_ok=True)
    if _hidden is None:
        _hidden = _load_hidden()

    chat = _chats.get(chat_key)
    if chat is None or not chat.matches(
        model_name=model_name, system_prompt=system_prompt, session_id=session_id
    ):
        if chat is not None:
            chat.close()
        chat = _chats[chat_key] = _Chat(
            key=chat_key,
            model_name=model_name,
            system_prompt=system_prompt,
            session_id=session_id,
            tool_specs=tool_specs,
            max_turns=max_turns,
        )

    texts, new_session, result_error = await chat.ask(
        text, {"run_tool": run_tool, "make_chart": make_chart, "images": images}
    )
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
