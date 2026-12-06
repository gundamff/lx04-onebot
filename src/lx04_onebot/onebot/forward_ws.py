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
from lx04_onebot.onebot.protocol import (
    OneBotApiRequest,
    build_api_response,
    build_lifecycle_connect_event,
    build_message_event,
    extract_plain_text,
    parse_api_request,
    split_thinking_and_reply,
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
    ) -> None:
        self._config = config
        self._on_thinking = on_thinking
        self._server: StdlibWebSocketServer | None = None
        self._clients: set[StdlibWebSocketConnection] = set()
        self._ask_lock = asyncio.Lock()
        self._pending_reply: asyncio.Future[AgentReply] | None = None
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

    async def _handle_api_request(
        self,
        conn: StdlibWebSocketConnection,
        req: OneBotApiRequest,
    ) -> None:
        if req.action in {"lx04_thinking", "send_thinking", "set_thinking"}:
            thought = (
                str(req.params.get("text") or "")
                or str(req.params.get("delta") or "")
                or extract_plain_text(req.params.get("message", ""))
            ).strip()
            stage = str(req.params.get("stage") or "thinking_stream").strip() or "thinking_stream"
            await conn.send(
                json.dumps(build_api_response({"ok": True}, echo=req.echo), ensure_ascii=False)
            )
            if thought:
                await self._emit_thinking(thought, stage)
            return

        if req.action in {"send_private_msg", "send_group_msg", "send_msg"}:
            raw_text = extract_plain_text(req.params.get("message", ""))
            self._reply_seq += 1
            msg_id = self._reply_seq
            await conn.send(
                json.dumps(build_api_response({"message_id": msg_id}, echo=req.echo), ensure_ascii=False)
            )
            is_thinking_only = bool(req.params.get("lx04_thinking") or req.params.get("is_thinking"))
            thought_text, reply_text = split_thinking_and_reply(raw_text)
            if is_thinking_only or (thought_text and not reply_text):
                await self._emit_thinking(thought_text or raw_text, "thinking_stream")
                return
            if thought_text:
                await self._emit_thinking(thought_text, "thinking_stream")
            meta: dict[str, Any] = {"action": req.action}
            if thought_text:
                meta["thinking"] = thought_text
            reply = AgentReply(
                text=reply_text,
                source="onebot-forward-ws",
                message_id=str(msg_id),
                metadata=meta,
            )
            if self._pending_reply and not self._pending_reply.done():
                self._pending_reply.set_result(reply)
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
