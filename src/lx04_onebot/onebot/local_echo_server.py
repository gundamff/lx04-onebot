"""Local real RFC 6455 OneBot v11 Echo Server + loopback gateway for PC testing without AstrBot.

Allows full end-to-end wire verification:
  Text -> OneBotReverseWSClient -> real WebSocket JSON frame -> LocalOneBotEchoServer
  -> OneBot v11 `send_private_msg` API action -> Client ACK -> TTS playback
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import replace

from lx04_onebot.config import OneBotConfig
from lx04_onebot.models import AgentReply, AsrTranscript
from lx04_onebot.onebot.base import AgentGateway
from lx04_onebot.onebot.protocol import extract_plain_text
from lx04_onebot.onebot.reverse_ws import OneBotReverseWSClient
from lx04_onebot.onebot.stdlib_ws import StdlibWebSocketConnection, StdlibWebSocketServer

logger = logging.getLogger(__name__)


def default_echo_responder(user_text: str) -> str:
    """Friendly deterministic Chinese echo reply for local OneBot verification."""
    cleaned = user_text.strip()
    if "你好" in cleaned or "在吗" in cleaned:
        return "你好，我是本地 OneBot 测试回声机器人，整条文字转 OneBot 再转语音链路已连通。"
    if "时间" in cleaned or "几点" in cleaned:
        return f"已通过标准 OneBot 收到你的提问「{cleaned}」。当前为本地回声模式，连上 AstrBot 后可回答实时信息。"
    return f"本地 OneBot 回声收到：{cleaned}。如需真实大模型回答，请在基础设置中切换到反向 WebSocket 并连接 AstrBot。"


class LocalOneBotEchoServer:
    """Real OneBot v11 Reverse-WS server speaking standard JSON frames on localhost."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        responder: Callable[[str], str] | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._responder = responder or default_echo_responder
        self._ws_server: StdlibWebSocketServer | None = None
        self.received_events: list[dict] = []
        self.received_acks: list[dict] = []
        self._echo_seq = 0

    @property
    def url(self) -> str:
        port = self._ws_server.bound_port if self._ws_server else self._port
        return f"ws://{self._host}:{port}/ws"

    async def start(self) -> str:
        self._ws_server = StdlibWebSocketServer(self._host, self._port, self._handle_conn)
        await self._ws_server.start()
        return self.url

    async def stop(self) -> None:
        if self._ws_server is not None:
            await self._ws_server.stop()
            self._ws_server = None

    async def _handle_conn(self, conn: StdlibWebSocketConnection) -> None:
        try:
            while True:
                raw = await conn.recv()
                packet = json.loads(raw)
                if not isinstance(packet, dict):
                    continue
                if "status" in packet and "retcode" in packet:
                    self.received_acks.append(packet)
                    continue

                self.received_events.append(packet)
                if packet.get("post_type") != "message":
                    continue

                user_text = extract_plain_text(packet.get("message", packet.get("raw_message", "")))
                reply_text = self._responder(user_text)
                self._echo_seq += 1
                msg_type = packet.get("message_type", "private")
                if msg_type == "group":
                    action = "send_group_msg"
                    params = {
                        "group_id": packet.get("group_id", 0),
                        "message": [{"type": "text", "data": {"text": reply_text}}],
                    }
                else:
                    action = "send_private_msg"
                    params = {
                        "user_id": packet.get("user_id", 0),
                        "message": [{"type": "text", "data": {"text": reply_text}}],
                    }
                api_call = {
                    "action": action,
                    "params": params,
                    "echo": f"local-echo-{self._echo_seq}",
                }
                await conn.send(json.dumps(api_call, ensure_ascii=False))
        except Exception as exc:
            logger.debug("LocalOneBotEchoServer client closed: %s", exc)
        finally:
            await conn.close()


class LocalEchoOneBotGateway(AgentGateway):
    """All-in-one local OneBot v11 Reverse-WS client + localhost Echo WS server."""

    def __init__(
        self,
        config: OneBotConfig,
        *,
        responder: Callable[[str], str] | None = None,
    ) -> None:
        self._config = config
        self._server = LocalOneBotEchoServer(host="127.0.0.1", port=0, responder=responder)
        self._client: OneBotReverseWSClient | None = None

    @property
    def server_url(self) -> str:
        return self._server.url

    @property
    def is_connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    async def start(self) -> None:
        url = await self._server.start()
        loopback_cfg = replace(
            self._config,
            mode="reverse_ws",
            reverse_ws_url=url,
            heartbeat_interval_seconds=0.0,
        )
        self._client = OneBotReverseWSClient(loopback_cfg)
        await self._client.start()

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.stop()
            self._client = None
        await self._server.stop()

    async def ask(self, transcript: AsrTranscript, timeout_seconds: float) -> AgentReply:
        if self._client is None:
            raise RuntimeError("LocalEchoOneBotGateway must be started before calling ask().")
        reply = await self._client.ask(transcript, timeout_seconds)
        return AgentReply(
            text=reply.text,
            source="onebot-local-echo-ws",
            message_id=reply.message_id,
            timestamp=reply.timestamp,
            metadata={**reply.metadata, "ws_url": self._server.url},
        )
