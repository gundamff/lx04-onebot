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
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from lx04_onebot import __version__
from lx04_onebot.config import OneBotConfig
from lx04_onebot.models import AgentReply, AsrTranscript
from lx04_onebot.onebot.base import AgentGateway
from lx04_onebot.onebot.protocol import (
    OneBotApiRequest,
    build_api_response,
    build_heartbeat_event,
    build_lifecycle_connect_event,
    build_message_event,
    build_reverse_ws_headers,
    extract_plain_text,
    parse_api_request,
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
    ) -> None:
        self._config = config
        self._transport_factory = transport_factory or _default_websockets_connect
        self._on_unsolicited_reply = on_unsolicited_reply

        self._ws: WebSocketTransport | None = None
        self._recv_task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._ask_lock = asyncio.Lock()
        self._pending_reply: asyncio.Future[AgentReply] | None = None
        self._message_seq = 0
        self._reply_seq = 100000
        self._running = False
        self._last_error: str = ""

    @property
    def is_connected(self) -> bool:
        return self._running and self._ws is not None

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

    async def start(self) -> None:
        if self._running:
            return

        url = self._resolved_url()
        if "<" in url and ">" in url:
            raise ValueError(
                f"onebot.reverse_ws_url still contains a placeholder: {url!r}. "
                "Set your actual LAN AstrBot Reverse WebSocket URL in config.local.toml."
            )

        headers = build_reverse_ws_headers(self._config)
        self._ws = await self._transport_factory(url, headers)
        self._running = True
        self._last_error = ""

        await self._send_json(build_lifecycle_connect_event(self._config.self_id))
        self._recv_task = asyncio.create_task(self._recv_loop(), name="onebot-recv")
        if self._config.heartbeat_interval_seconds > 0:
            self._heartbeat_task = asyncio.create_task(
                self._heartbeat_loop(),
                name="onebot-heartbeat",
            )

    async def stop(self) -> None:
        self._running = False
        for task in (self._heartbeat_task, self._recv_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._heartbeat_task = None
        self._recv_task = None

        if self._pending_reply and not self._pending_reply.done():
            self._pending_reply.cancel()
        self._pending_reply = None

        if self._ws is not None:
            await self._ws.close()
            self._ws = None

    async def ask(self, transcript: AsrTranscript, timeout_seconds: float) -> AgentReply:
        if not self._running or self._ws is None:
            raise RuntimeError("OneBotReverseWSClient must be started before calling ask().")

        async with self._ask_lock:
            loop = asyncio.get_running_loop()
            self._pending_reply = loop.create_future()
            event = build_message_event(
                self._config,
                text=transcript.text,
                message_id=self._next_message_id(),
            )
            await self._send_json(event)
            try:
                return await asyncio.wait_for(self._pending_reply, timeout=timeout_seconds)
            finally:
                self._pending_reply = None

    async def _send_json(self, payload: dict[str, Any]) -> None:
        if self._ws is None:
            raise RuntimeError("WebSocket transport is not connected.")
        await self._ws.send(json.dumps(payload, ensure_ascii=False))

    async def _heartbeat_loop(self) -> None:
        interval_s = self._config.heartbeat_interval_seconds
        interval_ms = int(interval_s * 1000)
        while self._running:
            await asyncio.sleep(interval_s)
            if not self._running:
                break
            await self._send_json(build_heartbeat_event(self._config.self_id, interval_ms))

    async def _recv_loop(self) -> None:
        assert self._ws is not None
        while self._running:
            try:
                raw = await self._ws.recv()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = str(exc)
                logger.warning("OneBot receive loop stopped: %s", exc)
                if self._pending_reply and not self._pending_reply.done():
                    self._pending_reply.set_exception(ConnectionError(str(exc)))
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
                await self._handle_api_request(req)

    async def _handle_api_request(self, req: OneBotApiRequest) -> None:
        if req.action in {"send_private_msg", "send_group_msg", "send_msg"}:
            reply_text = extract_plain_text(req.params.get("message", ""))
            msg_id = self._next_reply_id()
            await self._send_json(
                build_api_response({"message_id": msg_id}, echo=req.echo)
            )
            reply = AgentReply(
                text=reply_text,
                source="onebot",
                message_id=str(msg_id),
                metadata={"action": req.action},
            )
            if self._pending_reply and not self._pending_reply.done():
                self._pending_reply.set_result(reply)
            elif self._on_unsolicited_reply and reply_text:
                await self._on_unsolicited_reply(reply)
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
