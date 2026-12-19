"""Standard OneBot v11 Forward WebSocket server adapter.

In OneBot v11 Forward WebSocket mode, lx04-onebot hosts a WebSocket server
(default `ws://127.0.0.1:8080/`) and waits for an external bot platform
(e.g. AstrBot / NoneBot / Koishi / custom OneBot app) to connect in.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs, urlparse

from lx04_onebot import __version__
from lx04_onebot.config import OneBotConfig
from lx04_onebot.models import AgentReply, AsrTranscript
from lx04_onebot.onebot.base import AgentGateway
from lx04_onebot.onebot.proactive_actions import is_proactive_action
from lx04_onebot.onebot.protocol import (
    OneBotApiRequest,
    build_api_response,
    build_lifecycle_connect_event,
    build_message_event,
    extract_plain_text,
    parse_api_request,
    parse_turn_control,
    split_thinking_and_reply,
    strip_lx04_control_markers,
)
from lx04_onebot.onebot.stdlib_ws import StdlibWebSocketConnection, StdlibWebSocketServer

logger = logging.getLogger(__name__)


class OneBotForwardWSServer(AgentGateway):
    """OneBot v11 Forward WebSocket server accepting bot framework connections."""

    def __init__(
        self,
        config: OneBotConfig,
        *,
        on_thinking: Callable[[str, str], Awaitable[None] | None] | None = None,
        on_turn_complete: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
        require_turn_complete: bool = False,
    ) -> None:
        self._config = config
        self._on_thinking = on_thinking
        self._on_turn_complete = on_turn_complete
        self._on_unsolicited_reply: Callable[[AgentReply], Awaitable[None]] | None = None
        self._on_proactive_action: (
            Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]] | dict[str, Any]] | None
        ) = None
        self._require_turn_complete = bool(require_turn_complete)
        self._server: StdlibWebSocketServer | None = None
        self._clients: set[StdlibWebSocketConnection] = set()
        self._ask_lock = asyncio.Lock()
        self._pending_reply: asyncio.Future[AgentReply] | None = None
        self._turn_protocol_active: bool = False
        self._pending_buffered_reply: str = ""
        self._message_seq = 0
        self._reply_seq = 200000
        self._running = False

    @property
    def bound_port(self) -> int:
        return self._server.bound_port if self._server else self._config.forward_ws_port

    @property
    def client_count(self) -> int:
        return len(self._clients)

    @property
    def is_connected(self) -> bool:
        return self._running and len(self._clients) > 0

    async def start(self) -> None:
        if self._running:
            return
        self._server = StdlibWebSocketServer(
            self._config.forward_ws_host,
            self._config.forward_ws_port,
            self._handle_client,
        )
        await self._server.start()
        self._running = True

    async def stop(self) -> None:
        self._running = False
        if self._pending_reply and not self._pending_reply.done():
            self._pending_reply.cancel()
        self._pending_reply = None
        self._turn_protocol_active = False
        self._pending_buffered_reply = ""

        for client in list(self._clients):
            await client.close()
        self._clients.clear()

        if self._server is not None:
            await self._server.stop()
            self._server = None

    def _authorize(self, conn: StdlibWebSocketConnection) -> bool:
        expected = self._config.resolve_access_token()
        if not expected:
            return True
        auth = conn.request_headers.get("authorization", "")
        if auth in {f"Bearer {expected}", f"Token {expected}", expected}:
            return True
        parsed = urlparse(conn.request_path)
        query = parse_qs(parsed.query)
        return query.get("access_token", [""])[0] == expected

    async def _handle_client(self, conn: StdlibWebSocketConnection) -> None:
        if not self._authorize(conn):
            await conn.close()
            return
        self._clients.add(conn)
        try:
            await conn.send(
                json.dumps(build_lifecycle_connect_event(self._config.self_id), ensure_ascii=False)
            )
            while self._running:
                raw = await conn.recv()
                try:
                    decoded = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(decoded, dict):
                    continue
                req = parse_api_request(decoded)
                if req is not None:
                    await self._handle_api_request(conn, req)
        except Exception as exc:
            logger.debug("OneBot forward_ws client disconnected: %s", exc)
        finally:
            self._clients.discard(conn)
            await conn.close()

    def set_thinking_callback(
        self,
        callback: Callable[[str, str], Awaitable[None] | None] | None,
    ) -> None:
        self._on_thinking = callback

    def set_turn_complete_callback(
        self,
        callback: Callable[[dict[str, Any]], Awaitable[None] | None] | None,
    ) -> None:
        self._on_turn_complete = callback

    def set_unsolicited_reply_handler(
        self,
        callback: Callable[[AgentReply], Awaitable[None]] | None,
    ) -> None:
        self._on_unsolicited_reply = callback

    def set_proactive_action_handler(
        self,
        callback: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]] | dict[str, Any]] | None,
    ) -> None:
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
            logger.debug("OneBot forward_ws thinking callback error: %s", exc)

    async def _emit_turn_complete(self, info: dict[str, Any]) -> None:
        if self._on_turn_complete is None:
            return
        try:
            res = self._on_turn_complete(dict(info))
            if res is not None and hasattr(res, "__await__"):
                await res
        except Exception as exc:
            logger.debug("OneBot forward_ws turn_complete callback error: %s", exc)

    async def _handle_api_request(
        self,
        conn: StdlibWebSocketConnection,
        req: OneBotApiRequest,
    ) -> None:
        if req.action in {"lx04_turn_begin", "turn_begin"}:
            self._turn_protocol_active = True
            self._pending_buffered_reply = ""
            await conn.send(
                json.dumps(build_api_response({"ok": True}, echo=req.echo), ensure_ascii=False)
            )
            note = str(req.params.get("text") or req.params.get("detail") or "").strip()
            if note:
                await self._emit_thinking(note, "waiting_agent")
            return

        if req.action in {"lx04_turn_complete", "turn_complete", "lx04_turn_end"}:
            await conn.send(
                json.dumps(build_api_response({"ok": True}, echo=req.echo), ensure_ascii=False)
            )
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
                self._reply_seq += 1
                self._pending_reply.set_result(
                    AgentReply(
                        text=final_text,
                        source="onebot-forward-ws",
                        message_id=str(self._reply_seq),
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
            await conn.send(
                json.dumps(build_api_response({"ok": True}, echo=req.echo), ensure_ascii=False)
            )
            if thought:
                await self._emit_thinking(thought, stage)
            return

        if is_proactive_action(req.action):
            if self._on_proactive_action is None:
                await conn.send(
                    json.dumps(
                        build_api_response(
                            None,
                            echo=req.echo,
                            status="failed",
                            retcode=1404,
                            message=(
                                f"Proactive action {req.action!r} is not wired on this host "
                                "(no PreviewRuntime proactive handler)."
                            ),
                        ),
                        ensure_ascii=False,
                    )
                )
                return
            try:
                result = self._on_proactive_action(req.action, dict(req.params or {}))
                if asyncio.iscoroutine(result):
                    result = await result
                if not isinstance(result, dict):
                    result = {"ok": True, "result": result}
                await conn.send(
                    json.dumps(build_api_response(result, echo=req.echo), ensure_ascii=False)
                )
            except ValueError as exc:
                await conn.send(
                    json.dumps(
                        build_api_response(
                            None,
                            echo=req.echo,
                            status="failed",
                            retcode=1400,
                            message=str(exc),
                        ),
                        ensure_ascii=False,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                await conn.send(
                    json.dumps(
                        build_api_response(
                            None,
                            echo=req.echo,
                            status="failed",
                            retcode=1500,
                            message=str(exc) or exc.__class__.__name__,
                        ),
                        ensure_ascii=False,
                    )
                )
            return

        if req.action in {"send_private_msg", "send_group_msg", "send_msg"}:
            raw_message = req.params.get("message", "")
            raw_text = extract_plain_text(raw_message)
            self._reply_seq += 1
            msg_id = self._reply_seq
            await conn.send(
                json.dumps(build_api_response({"message_id": msg_id}, echo=req.echo), ensure_ascii=False)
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

            if turn_complete_flag is False:
                self._turn_protocol_active = True
                if reply_text:
                    await self._emit_thinking(reply_text, "tool_progress")
                return

            if turn_complete_flag is None and (self._turn_protocol_active or self._require_turn_complete):
                if reply_text:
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
                source="onebot-forward-ws",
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
            await conn.send(
                json.dumps(
                    build_api_response(
                        {"user_id": self._config.self_id, "nickname": "lx04-onebot"},
                        echo=req.echo,
                    ),
                    ensure_ascii=False,
                )
            )
            return

        if req.action == "get_version_info":
            await conn.send(
                json.dumps(
                    build_api_response(
                        {
                            "app_name": "lx04-onebot",
                            "app_version": __version__,
                            "protocol_version": "v11",
                        },
                        echo=req.echo,
                    ),
                    ensure_ascii=False,
                )
            )
            return

        await conn.send(
            json.dumps(
                build_api_response(
                    None,
                    echo=req.echo,
                    status="failed",
                    retcode=1404,
                    message=f"Unsupported action: {req.action}",
                ),
                ensure_ascii=False,
            )
        )

    async def ask(self, transcript: AsrTranscript, timeout_seconds: float) -> AgentReply:
        if not self._running:
            raise RuntimeError("OneBotForwardWSServer must be started before calling ask().")
        if not self._clients:
            raise ConnectionError(
                f"OneBot 正向 WebSocket 正在监听 ws://{self._config.forward_ws_host}:{self.bound_port}，"
                "但目前还没有外部机器人客户端连入。"
            )

        async with self._ask_lock:
            loop = asyncio.get_running_loop()
            self._turn_protocol_active = False
            self._pending_buffered_reply = ""
            self._pending_reply = loop.create_future()
            self._message_seq += 1
            payload = json.dumps(
                build_message_event(self._config, transcript.text, message_id=self._message_seq),
                ensure_ascii=False,
            )
            for client in list(self._clients):
                await client.send(payload)
            try:
                return await asyncio.wait_for(self._pending_reply, timeout=timeout_seconds)
            finally:
                self._pending_reply = None
                self._turn_protocol_active = False
                self._pending_buffered_reply = ""
