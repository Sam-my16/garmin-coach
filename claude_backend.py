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

import agent_metrics

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    RateLimitEvent,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ToolUseBlock,
    create_sdk_mcp_server,
    tool,
)

log = logging.getLogger("garmin-bot.claude")


class QuotaExceeded(RuntimeError):
    """La cuenta compartida por los chats agotó su cupo."""


class AuthExpired(RuntimeError):
    """Venció el login de Claude: hay que renovarlo a mano en la PC."""


_retry_at = 0.0


def quota_paused() -> bool:
    return time.time() < _retry_at


def _quota_message(text: str) -> bool:
    return bool(re.search(
        r"you(?:'ve|’ve| have) (?:hit|reached) your (?:[\w-]+ ){0,3}limit\b|"
        r"claude (?:ai |code )?(?:usage )?limit reached|rate_limit_error|"
        r"\brate limit (?:exceeded|reached)\b|\busage limit (?:exceeded|reached)\b",
        text, re.IGNORECASE,
    ))


def _auth_message(text: str) -> bool:
    return bool(re.search(
        r"failed to authenticate|not logged in|authentication_(?:failed|error)|"
        r"oauth token (?:has )?(?:expired|been revoked)",
        text, re.IGNORECASE,
    ))


def _pause_for_quota(resets_at: int | None = None) -> None:
    global _retry_at
    now = time.time()
    # Algunas versiones sólo dan un mensaje de texto. Volver a probar en 5 min.
    until = resets_at if resets_at and resets_at > now else now + 300
    _retry_at = max(_retry_at, until)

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
# Un día: así cualquier mensaje lo encuentra abierto (`warm` lo reabre si hace falta).
IDLE_TIMEOUT = int(os.getenv("CLAUDE_IDLE_MINUTES", "1440")) * 60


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
            if ctx.get("metrics"):
                ctx["metrics"].tools[_name] += 1
            if _name == "make_chart":
                result = ctx["make_chart"](args, ctx["images"])
            else:
                result = await asyncio.to_thread(ctx["run_tool"], _name, args)
            log.info("tool %s", _name)
            text = json.dumps(result, ensure_ascii=False, default=str)
            return {"content": [{"type": "text", "text": text}], "is_error": "error" in result}

        tools.append(tool(name, fn["description"], fn["parameters"])(handler))
    names = [f"mcp__{SERVER}__{spec['function']['name']}" for spec in tool_specs]
    return create_sdk_mcp_server(SERVER, tools=tools), names


WARM = object()  # pedido de abrir Claude Code sin mandar ningún mensaje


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
        self.busy = False  # respondiendo un mensaje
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
        self.busy = True
        try:
            return await fut
        finally:
            self.busy = False

    def warm(self) -> None:
        """Abre Claude Code ya, sin esperar al primer mensaje."""
        self._queue.put_nowait(WARM)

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
            include_partial_messages=True,  # texto a medida que se escribe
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
                if item is WARM:
                    if client is None:
                        t0 = time.monotonic()
                        client = await self._connect()
                        log.info("Claude Code abierto de antemano en %.1f s", time.monotonic() - t0)
                    continue
                text, ctx, pending = item
                self.ctx.update(ctx, tool_calls=0)
                t0 = time.monotonic()
                reused = client is not None
                if client is None:
                    client = await self._connect()
                t1 = time.monotonic()
                try:
                    result = await _ask(client, text, self.session_id, self.ctx.get("on_text"),
                                        self.ctx.get("on_status"), self.ctx.get("metrics"))
                except (QuotaExceeded, AuthExpired):
                    raise
                except Exception as exc:
                    if _quota_message(str(exc)):
                        _pause_for_quota()
                        raise QuotaExceeded() from exc
                    # Un proceso abierto hace horas pudo morir (p. ej. la PC se
                    # suspendió): reabrimos una vez, si todavía no hizo nada.
                    if not reused or self.ctx["tool_calls"]:
                        raise
                    log.warning("el Claude Code abierto no respondió; lo reabro", exc_info=True)
                    old, client = client, None
                    try:
                        await old.disconnect()
                    except Exception:  # noqa: BLE001
                        pass
                    client = await self._connect()
                    result = await _ask(client, text, self.session_id, self.ctx.get("on_text"),
                                        self.ctx.get("on_status"), self.ctx.get("metrics"))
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
            if isinstance(exc, QuotaExceeded):
                log.info("Cupo de Claude agotado, modo local activo")
            elif isinstance(exc, AuthExpired):
                log.warning("Venció el login de Claude, modo local activo: %s", exc)
            else:
                log.exception("chat %s: Claude Code falló", self.key)
        finally:
            if _chats.get(self.key) is self:
                del _chats[self.key]
            while not self._queue.empty():
                item = self._queue.get_nowait()
                if isinstance(item, tuple) and not item[2].done():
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


def _get_chat(
    chat_key: Any,
    *,
    session_id: str | None,
    model_name: str,
    system_prompt: str,
    tool_specs: list[dict[str, Any]],
    max_turns: int,
) -> tuple[_Chat, bool]:
    """El Claude Code abierto del chat si todavía sirve; si no, uno nuevo (True)."""
    global _hidden
    # Con ANTHROPIC_API_KEY presente, Claude Code la usaría y cobraría por API.
    os.environ.pop("ANTHROPIC_API_KEY", None)
    WORKDIR.mkdir(exist_ok=True)
    if _hidden is None:
        _hidden = _load_hidden()
    chat = _chats.get(chat_key)
    if chat is not None:
        if chat.matches(
            model_name=model_name, system_prompt=system_prompt, session_id=session_id
        ):
            return chat, False
        chat.close()
    chat = _chats[chat_key] = _Chat(
        key=chat_key,
        model_name=model_name,
        system_prompt=system_prompt,
        session_id=session_id,
        tool_specs=tool_specs,
        max_turns=max_turns,
    )
    return chat, True


def is_busy(chat_key: Any) -> bool:
    chat = _chats.get(chat_key)
    return chat is not None and chat.busy


def warm(chat_key: Any, **kwargs: Any) -> None:
    """Deja Claude Code abierto y listo para el próximo mensaje (mismos
    argumentos que `_get_chat`). Si ya hay uno que sirve, no hace nada."""
    if quota_paused() or is_busy(chat_key):
        return
    chat, new = _get_chat(chat_key, **kwargs)
    if new:
        chat.warm()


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
    metrics: agent_metrics.Request | None = None,
    on_text: Callable[[str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
) -> tuple[str, str | None]:
    """Responde `text` continuando la sesión `session_id` (None = conversación nueva).

    Reutiliza el proceso de Claude Code abierto para `chat_key` si sigue en la
    misma sesión con el mismo modelo y system prompt (que cambia con el día o
    cuando cambia la memoria); si no, lo cierra y abre otro retomando la sesión.

    `on_text` recibe el texto acumulado cada vez que el modelo escribe un poco más, y
    `on_status` el nombre de cada herramienta que usa (o "thinking" cuando piensa).

    Devuelve (respuesta, id de sesión para el próximo mensaje).
    """
    if quota_paused():
        raise QuotaExceeded()
    chat, _ = _get_chat(
        chat_key,
        session_id=session_id,
        model_name=model_name,
        system_prompt=system_prompt,
        tool_specs=tool_specs,
        max_turns=max_turns,
    )

    try:
        texts, new_session, result_error = await chat.ask(
            text,
            {"run_tool": run_tool, "make_chart": make_chart, "images": images,
             "on_text": on_text, "on_status": on_status, "metrics": metrics},
        )
    except (QuotaExceeded, AuthExpired):
        raise
    except Exception as exc:
        if not _quota_message(str(exc)):
            raise
        _pause_for_quota()
        raise QuotaExceeded() from exc
    if result_error:
        if "max_turns" in result_error:
            if metrics:
                metrics.status = "max_turns"
            return "Me quedé dando vueltas consultando datos. Probá reformular la pregunta.", new_session
        raise RuntimeError(f"Claude Code: {result_error}")
    return ("\n\n".join(t for t in texts if t.strip()) or "(sin respuesta)"), new_session


async def _ask(
    client: ClaudeSDKClient,
    text: str,
    session_id: str | None,
    on_text: Callable[[str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
    metrics: agent_metrics.Request | None = None,
) -> tuple[list[str], str | None, str | None]:
    texts: list[str] = []
    new_session = session_id
    result_error: str | None = None
    rejected = auth_failed = False
    resets_at = None
    partial = ""
    await client.query(text)
    async for msg in client.receive_response():
        if isinstance(msg, RateLimitEvent):
            info = msg.rate_limit_info
            if info.status == "rejected":
                rejected = True
                resets_at = info.resets_at
        elif isinstance(msg, StreamEvent):
            if msg.parent_tool_use_id:
                continue
            block = msg.event.get("content_block") or {}
            if on_status and block.get("type") == "tool_use":
                on_status((block.get("name") or "").rsplit("__", 1)[-1])
            elif on_status and block.get("type") == "thinking":
                on_status("thinking")
            delta = msg.event.get("delta") or {}
            if msg.event.get("type") == "message_start":
                partial = ""  # cada ronda de herramientas empieza un mensaje nuevo
            elif delta.get("type") == "text_delta":
                partial += delta.get("text") or ""
                if metrics and partial.strip():
                    metrics.first_text()
                if on_text:
                    on_text(partial)
        elif isinstance(msg, AssistantMessage):
            if metrics:
                for block in msg.content:
                    if isinstance(block, ToolUseBlock) and not block.name.startswith(f"mcp__{SERVER}__"):
                        metrics.tools[block.name] += 1
            if getattr(msg, "error", None) == "rate_limit":
                rejected = True
            elif getattr(msg, "error", None) == "authentication_failed":
                auth_failed = True
            texts.extend(b.text for b in msg.content if isinstance(b, TextBlock))
        elif isinstance(msg, ResultMessage):
            if metrics:
                metrics.usage(msg.usage)
            new_session = msg.session_id
            if msg.is_error:
                result_error = msg.subtype
                if msg.result:
                    result_error += f": {msg.result}"
            elif msg.result:
                texts = [msg.result]  # el texto final de la respuesta
    final_text = texts[-1].strip() if texts else ""
    if rejected or _quota_message(result_error or "") or _quota_message(final_text):
        _pause_for_quota(resets_at)
        raise QuotaExceeded()
    # Sólo con error: una respuesta normal puede hablar de logins.
    if result_error and (auth_failed or _auth_message(result_error)):
        raise AuthExpired(result_error)
    return texts, new_session, result_error
