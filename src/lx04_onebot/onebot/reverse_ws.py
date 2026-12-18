"""OneBot v11 Reverse WebSocket client for AstrBot and compatible agents.

AstrBot (aiocqhttp) listens as a Reverse WebSocket server (commonly on port 6199,
path `/ws`, while its local WebUI is commonly `http://127.0.0.1:6185`).
This client connects outward to the configured `reverse_ws_url` without
hardcoding LAN credentials, using `websockets` when installed or falling back
to pure-stdlib RFC 6455 for `ws://`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from lx04_onebot import __version__
from lx04_onebot.config import OneBotConfig
from lx04_onebot.models import AgentReply, AsrTranscript
from lx04_onebot.onebot.base import AgentGateway
from lx04_onebot.onebot.proactive_actions import is_proactive_action
from lx04_onebot.onebot.protocol import (
    OneBotApiRequest,
    build_api_response,
    build_heartbeat_event,
    build_lifecycle_connect_event,
    build_message_event,
    build_reverse_ws_headers,
    extract_plain_text,
    parse_api_request,
    parse_turn_control,
    split_thinking_and_reply,
    strip_lx04_control_markers,
)
from lx04_onebot.onebot.stdlib_ws import connect_stdlib_ws

logger = logging.getLogger(__name__)


class WebSocketTransport(Protocol):
    """Minimal async WebSocket interface allowing stdlib tests without network I/O."""

    async def send(self, data: str) -> None: ...

    async def recv(self) -> str: ...

    async def close(self) -> None: ...


TransportFactory = Callable[[str, dict[str, str]], Awaitable[WebSocketTransport]]


async def _default_websockets_connect(
    url: str,
    headers: dict[str, str],
) -> WebSocketTransport:
    """Connect using optional `websockets` if installed, else pure-stdlib ws:// client."""
    try:
        import websockets  # type: ignore[import-not-found]

        return await websockets.connect(url, additional_headers=headers)
    except ImportError:
        return await connect_stdlib_ws(url, headers)


class OneBotReverseWSClient(AgentGateway):
    """Standard OneBot v11 Reverse WebSocket protocol client."""

    def __init__(
        self,
        config: OneBotConfig,
        *,
        transport_factory: TransportFactory | None = None,
        on_unsolicited_reply: Callable[[AgentReply], Awaitable[None]] | None = None,
        on_thinking: Callable[[str, str], Awaitable[None] | None] | None = None,
        on_turn_complete: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        require_turn_complete: bool = False,
    ) -> None:
        self._config = config
        self._transport_factory = transport_factory or _default_websockets_connect
        self._on_unsolicited_reply = on_unsolicited_reply
        self._on_proactive_action: (
            Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]] | dict[str, Any]] | None
        ) = None
        self._on_thinking = on_thinking
        self._on_turn_complete = on_turn_complete
        self._require_turn_complete = bool(require_turn_complete)

        self._ws: WebSocketTransport | None = None
        self._recv_task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._connect_lock = asyncio.Lock()
        self._ask_lock = asyncio.Lock()
        self._pending_reply: asyncio.Future[AgentReply] | None = None
        self._turn_protocol_active: bool = False
        self._pending_buffered_reply: str = ""
        self._message_seq = int(time.time() * 1000) & 0x3FFFFFFF
        self._reply_seq = 100000
        self._running = False
        self._started_once = False
        self._last_error: str = ""
        self._connect_count = 0

    @property
    def is_connected(self) -> bool:
        return (
            self._running
            and self._ws is not None
            and (self._recv_task is None or not self._recv_task.done())
        )

    @property
    def connect_count(self) -> int:
        return self._connect_count

    @property
    def last_error(self) -> str:
        return self._last_error

    def _next_message_id(self) -> int:
        self._message_seq += 1
        return self._message_seq

    def _next_reply_id(self) -> int:
        self._reply_seq += 1
        return self._reply_seq

    def _resolved_url(self) -> str:
        if self._config.reverse_ws_url:
            return self._config.reverse_ws_url
        return f"ws://{self._config.host}:{self._config.port}/ws"

    async def _teardown_transport(self) -> None:
        self._running = False
        current_task = asyncio.current_task()
        for task in (self._heartbeat_task, self._recv_task):
            if task and task is not current_task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
        self._heartbeat_task = None
        self._recv_task = None

        if self._pending_reply and not self._pending_reply.done():
            self._pending_reply.cancel()
        self._pending_reply = None
        self._turn_protocol_active = False
        self._pending_buffered_reply = ""

        ws = self._ws
        self._ws = None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

    async def _connect_locked(self) -> None:
        url = self._resolved_url()
        if "<" in url and ">" in url:
            raise ValueError(
                f"onebot.reverse_ws_url still contains a placeholder: {url!r}. "
                "Set your actual LAN AstrBot Reverse WebSocket URL in config.local.toml."
            )

        await self._teardown_transport()
        headers = build_reverse_ws_headers(self._config)
        self._ws = await self._transport_factory(url, headers)
        self._running = True
        self._started_once = True
        self._last_error = ""
        self._connect_count += 1

        await self._send_json(build_lifecycle_connect_event(self._config.self_id))
        self._recv_task = asyncio.create_task(self._recv_loop(), name="onebot-recv")
        if self._config.heartbeat_interval_seconds > 0:
            self._heartbeat_task = asyncio.create_task(
                self._heartbeat_loop(),
                name="onebot-heartbeat",
            )
        logger.info(
            "OneBot reverse WS connected (#%d) -> %s (self_id=%s)",
            self._connect_count,
            url,
            self._config.self_id,
        )

    async def start(self) -> None:
        async with self._connect_lock:
            if self.is_connected:
                return
            await self._connect_locked()

    async def ensure_connected(self) -> None:
        """Ensure a single healthy reverse-WS connection is open."""
        async with self._connect_lock:
            if self.is_connected:
                return
            await self._connect_locked()

    async def reconnect(self) -> None:
        """Force-close any existing socket and open a fresh reverse-WS connection."""
        async with self._connect_lock:
            logger.info("OneBot reverse WS reconnecting -> %s", self._resolved_url())
            await self._connect_locked()

    async def stop(self) -> None:
        async with self._connect_lock:
            await self._teardown_transport()

    async def ask(self, transcript: AsrTranscript, timeout_seconds: float) -> AgentReply:
        if not self._started_once and not self.is_connected:
            raise RuntimeError("OneBotReverseWSClient must be started before calling ask().")

        async with self._ask_lock:
            if not self.is_connected:
                if self._config.auto_reconnect:
                    await self.ensure_connected()
                else:
                    raise ConnectionError(
                        f"OneBot 反向 WS 未连接（url={self._resolved_url()}，last_error={self._last_error or 'disconnected'}）"
                    )

            loop = asyncio.get_running_loop()
            event = build_message_event(
                self._config,
                text=transcript.text,
                message_id=self._next_message_id(),
            )

            # Send with one transparent reconnect retry if the idle TCP socket went stale.
            self._turn_protocol_active = False
            self._pending_buffered_reply = ""
            for attempt in range(2):
                self._pending_reply = loop.create_future()
                try:
                    await self._send_json(event)
                    break
                except Exception as exc:
                    self._pending_reply = None
                    detail = str(exc) or exc.__class__.__name__
                    self._last_error = detail
                    if attempt == 0 and self._config.auto_reconnect:
                        logger.warning(
                            "OneBot reverse WS send failed (%s); reconnecting and retrying once.",
                            detail,
                        )
                        await self.reconnect()
                        event = build_message_event(
                            self._config,
                            text=transcript.text,
                            message_id=self._next_message_id(),
                        )
                        continue
                    raise ConnectionError(
                        f"OneBot 反向 WS 发送消息失败（{detail}，url={self._resolved_url()}）"
                    ) from exc

            assert self._pending_reply is not None
            try:
                return await asyncio.wait_for(self._pending_reply, timeout=timeout_seconds)
            except asyncio.TimeoutError as exc:
                self._pending_reply = None
                self._last_error = f"TimeoutError({timeout_seconds:.1f}s)"
                logger.warning(
                    "OneBot reverse WS ask timed out after %.1fs (url=%s); forcing reconnect.",
                    timeout_seconds,
                    self._resolved_url(),
                )
                reconnect_note = ""
                try:
                    await self.reconnect()
                    reconnect_note = "（已自动重连以恢复后续对话）"
                except Exception as re_exc:
                    re_detail = str(re_exc) or re_exc.__class__.__name__
                    reconnect_note = f"（自动重连失败：{re_detail}）"
                    logger.warning("Reconnect after TimeoutError failed: %s", re_detail)
                raise TimeoutError(
                    f"OneBot/AstrBot 回复超时（{timeout_seconds:.1f}s，url={self._resolved_url()}）{reconnect_note}"
                ) from exc
            finally:
                self._pending_reply = None
                self._turn_protocol_active = False
                self._pending_buffered_reply = ""

    async def _send_json(self, payload: dict[str, Any]) -> None:
        ws = self._ws
        if ws is None:
            raise ConnectionError("WebSocket transport is not connected.")
        await ws.send(json.dumps(payload, ensure_ascii=False))

    async def _heartbeat_loop(self) -> None:
        interval_s = self._config.heartbeat_interval_seconds
        interval_ms = int(interval_s * 1000)
        while self._running:
            await asyncio.sleep(interval_s)
            if not self._running or self._ws is None:
                break
            try:
                await self._send_json(build_heartbeat_event(self._config.self_id, interval_ms))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                detail = str(exc) or exc.__class__.__name__
                self._last_error = detail
                logger.warning("OneBot heartbeat send failed (%s); marking connection closed.", detail)
                self._running = False
                break

    async def _recv_loop(self) -> None:
        ws = self._ws
        if ws is None:
            return
        while self._running and self._ws is ws:
            try:
                raw = await ws.recv()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                detail = str(exc) or exc.__class__.__name__
                self._last_error = detail
                logger.warning("OneBot receive loop stopped: %s", detail)
                if self._pending_reply and not self._pending_reply.done():
                    self._pending_reply.set_exception(
                        ConnectionError(f"OneBot 反向 WS 连接中断：{detail}")
                    )
                if self._ws is ws:
                    self._ws = None
                    self._running = False
                break

            try:
                decoded = json.loads(raw)
            except json.JSONDecodeError:
                logger.warning("Ignored non-JSON frame from OneBot server.")
                continue

            if not isinstance(decoded, dict):
                continue

            req = parse_api_request(decoded)
            if req is not None:
                try:
                    await self._handle_api_request(req)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    detail = str(exc) or exc.__class__.__name__
                    logger.warning("Failed handling OneBot API action %s: %s", req.action, detail)

    def set_thinking_callback(
        self,
        callback: Callable[[str, str], Awaitable[None] | None] | None,
    ) -> None:
        """Attach or clear a live thinking-stream callback (text, stage)."""
        self._on_thinking = callback

    def set_turn_complete_callback(
        self,
        callback: Callable[[dict[str, Any]], Awaitable[None] | None] | None,
    ) -> None:
        """Attach or clear an explicit backend turn-complete signal callback."""
        self._on_turn_complete = callback

    def set_unsolicited_reply_handler(
        self,
        callback: Callable[[AgentReply], Awaitable[None]] | None,
    ) -> None:
        """Handle send_*_msg frames that arrive when no ask() is waiting (proactive push)."""
        self._on_unsolicited_reply = callback

    def set_proactive_action_handler(
        self,
        callback: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]] | dict[str, Any]] | None,
    ) -> None:
        """Handle lx04_proactive_announce / lx04_proactive_report (and aliases)."""
        self._on_proactive_action = callback

    async def _emit_thinking(self, text: str, stage: str = "thinking_stream") -> None:
        cleaned = (text or "").strip()
        if not cleaned or self._on_thinking is None:
            return
        try:
            res = self._on_thinking(cleaned, stage)
            if res is not None and hasattr(res, "__await__"):
                await res
        except Exception as exc:
            logger.debug("OneBot thinking callback error: %s", exc)

    async def _emit_turn_complete(self, info: dict[str, Any]) -> None:
        if self._on_turn_complete is None:
            return
        try:
            res = self._on_turn_complete(dict(info))
            if res is not None and hasattr(res, "__await__"):
                await res
        except Exception as exc:
            logger.debug("OneBot turn_complete callback error: %s", exc)

    async def _handle_api_request(self, req: OneBotApiRequest) -> None:
        if req.action in {"lx04_turn_begin", "turn_begin"}:
            self._turn_protocol_active = True
            self._pending_buffered_reply = ""
            await self._send_json(build_api_response({"ok": True}, echo=req.echo))
            note = str(req.params.get("text") or req.params.get("detail") or "").strip()
            if note:
                await self._emit_thinking(note, "waiting_agent")
            return

        if req.action in {"lx04_turn_complete", "turn_complete", "lx04_turn_end"}:
            await self._send_json(build_api_response({"ok": True}, echo=req.echo))
            raw_text = (
                str(req.params.get("text") or "")
                or extract_plain_text(req.params.get("message", ""))
            )
            cleaned_text = strip_lx04_control_markers(raw_text)
            final_text = cleaned_text or self._pending_buffered_reply
            reason = str(req.params.get("reason") or "completed").strip() or "completed"
            turn_id = str(req.params.get("turn_id") or "").strip()
            self._turn_protocol_active = False
            self._pending_buffered_reply = ""
            info = {"action": req.action, "reason": reason, "turn_id": turn_id, "text": final_text}
            if self._pending_reply and not self._pending_reply.done():
                msg_id = self._next_reply_id()
                self._pending_reply.set_result(
                    AgentReply(
                        text=final_text,
                        source="onebot",
                        message_id=str(msg_id),
                        turn_complete=True,
                        metadata={
                            "action": req.action,
                            "turn_complete": True,
                            "turn_complete_explicit": True,
                            "reason": reason,
                            **({"turn_id": turn_id} if turn_id else {}),
                        },
                    )
                )
            await self._emit_turn_complete(info)
            return

        if req.action in {"lx04_thinking", "send_thinking", "set_thinking"}:
            if req.params.get("turn_active") is True or req.params.get("lx04_turn_complete") is False:
                self._turn_protocol_active = True
            thought = strip_lx04_control_markers(
                str(req.params.get("text") or "")
                or str(req.params.get("delta") or "")
                or extract_plain_text(req.params.get("message", ""))
            )
            stage = str(req.params.get("stage") or "thinking_stream").strip() or "thinking_stream"
            await self._send_json(build_api_response({"ok": True}, echo=req.echo))
            if thought:
                await self._emit_thinking(thought, stage)
            return

        if is_proactive_action(req.action):
            if self._on_proactive_action is None:
                await self._send_json(
                    build_api_response(
                        None,
                        echo=req.echo,
                        status="failed",
                        retcode=1404,
                        message=(
                            f"Proactive action {req.action!r} is not wired on this host "
                            "(no PreviewRuntime proactive handler)."
                        ),
                    )
                )
                return
            try:
                result = self._on_proactive_action(req.action, dict(req.params or {}))
                if asyncio.iscoroutine(result):
                    result = await result
                if not isinstance(result, dict):
                    result = {"ok": True, "result": result}
                await self._send_json(build_api_response(result, echo=req.echo))
            except ValueError as exc:
                await self._send_json(
                    build_api_response(
                        None,
                        echo=req.echo,
                        status="failed",
                        retcode=1400,
                        message=str(exc),
                    )
                )
            except Exception as exc:  # noqa: BLE001
                await self._send_json(
                    build_api_response(
                        None,
                        echo=req.echo,
                        status="failed",
                        retcode=1500,
                        message=str(exc) or exc.__class__.__name__,
                    )
                )
            return

        if req.action in {"send_private_msg", "send_group_msg", "send_msg"}:
            raw_message = req.params.get("message", "")
            raw_text = extract_plain_text(raw_message)
            msg_id = self._next_reply_id()
            await self._send_json(
                build_api_response({"message_id": msg_id}, echo=req.echo)
            )
            cleaned_raw, turn_complete_flag, is_thinking_only = parse_turn_control(
                raw_text,
                req.params,
                raw_message=raw_message,
            )
            thought_text, reply_text = split_thinking_and_reply(cleaned_raw)
            if is_thinking_only or (thought_text and not reply_text):
                await self._emit_thinking(thought_text or cleaned_raw, "thinking_stream")
                return
            if thought_text:
                await self._emit_thinking(thought_text, "thinking_stream")

            # Explicit intermediate / non-final frame: NEVER finish ask() or schedule hangup.
            if turn_complete_flag is False:
                self._turn_protocol_active = True
                if reply_text:
                    await self._emit_thinking(reply_text, "tool_progress")
                return

            # Active explicit turn-control session (e.g. after lx04_turn_begin or require_turn_complete):
            # hold unmarked frames as non-final until explicit turn_complete=True / lx04_turn_complete.
            if turn_complete_flag is None and (self._turn_protocol_active or self._require_turn_complete):
                if reply_text:
                    # Overwrite rather than concatenate so intermediate chatter never merges into final TTS.
                    self._pending_buffered_reply = reply_text
                    await self._emit_thinking(reply_text, "tool_progress")
                return

            meta: dict[str, Any] = {
                "action": req.action,
                "turn_complete": True,
                "turn_complete_explicit": bool(turn_complete_flag is True),
            }
            if thought_text:
                meta["thinking"] = thought_text
            reply = AgentReply(
                text=reply_text,
                source="onebot",
                message_id=str(msg_id),
                metadata=meta,
                turn_complete=True,
            )
            self._turn_protocol_active = False
            self._pending_buffered_reply = ""
            if self._pending_reply and not self._pending_reply.done():
                self._pending_reply.set_result(reply)
            elif self._on_unsolicited_reply and reply_text:
                await self._on_unsolicited_reply(reply)
            if turn_complete_flag is True:
                await self._emit_turn_complete(
                    {"action": req.action, "reason": "message_turn_complete", "text": reply_text}
                )
            return

        if req.action == "get_login_info":
            await self._send_json(
                build_api_response(
                    {"user_id": self._config.self_id, "nickname": "lx04-onebot"},
                    echo=req.echo,
                )
            )
            return

        if req.action == "get_status":
            await self._send_json(
                build_api_response({"online": True, "good": True}, echo=req.echo)
            )
            return

        if req.action == "get_version_info":
            await self._send_json(
                build_api_response(
                    {
                        "app_name": "lx04-onebot",
                        "app_version": __version__,
                        "protocol_version": "v11",
                    },
                    echo=req.echo,
                )
            )
            return

        await self._send_json(
            build_api_response(
                None,
                echo=req.echo,
                status="failed",
                retcode=1404,
                message=f"Unsupported action: {req.action}",
            )
        )
