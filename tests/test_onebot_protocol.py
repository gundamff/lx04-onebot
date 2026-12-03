"""Tests for OneBot v11 protocol helpers and Reverse WS client using an in-memory transport."""

from __future__ import annotations

import asyncio
import json

import pytest

from lx04_onebot.config import OneBotConfig
from lx04_onebot.models import AsrTranscript
from lx04_onebot.onebot import (
    OneBotReverseWSClient,
    build_message_event,
    build_reverse_ws_headers,
    extract_plain_text,
)


class FakeWebSocketTransport:
    """In-memory WebSocket pair simulating an AstrBot OneBot v11 server."""

    def __init__(self) -> None:
        self.sent_frames: list[dict] = []
        self._incoming: asyncio.Queue[str] = asyncio.Queue()
        self.closed = False

    async def send(self, data: str) -> None:
        packet = json.loads(data)
        self.sent_frames.append(packet)

        # Simulate AstrBot replying to a user message event via send_private_msg API call
        if packet.get("post_type") == "message":
            text = extract_plain_text(packet.get("message", []))
            api_call = {
                "action": "send_private_msg",
                "params": {
                    "user_id": packet["user_id"],
                    "message": [
                        {"type": "text", "data": {"text": f"AstrBot收到：{text}"}},
                        {"type": "image", "data": {"file": "ignored.png"}},
                    ],
                },
                "echo": "echo-reply-1",
            }
            await self._incoming.put(json.dumps(api_call, ensure_ascii=False))

    async def recv(self) -> str:
        return await self._incoming.get()

    async def close(self) -> None:
        self.closed = True


def test_reverse_ws_headers_with_env_token(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = OneBotConfig(self_id=123456, access_token_env="TEST_OB_TOKEN")
    monkeypatch.delenv("TEST_OB_TOKEN", raising=False)
    headers = build_reverse_ws_headers(cfg)
    assert headers == {"X-Self-ID": "123456", "X-Client-Role": "Universal"}

    monkeypatch.setenv("TEST_OB_TOKEN", "sample-token")
    headers_with_auth = build_reverse_ws_headers(cfg)
    assert headers_with_auth["Authorization"] == "Bearer sample-token"


def test_build_message_event_private_and_group() -> None:
    private_cfg = OneBotConfig(self_id=111, user_id=222, message_type="private")
    evt = build_message_event(private_cfg, "你好", message_id=7, timestamp=1700000000)
    assert evt["post_type"] == "message"
    assert evt["message_type"] == "private"
    assert evt["raw_message"] == "你好"
    assert evt["message"] == [{"type": "text", "data": {"text": "你好"}}]
    assert "group_id" not in evt

    group_cfg = OneBotConfig(self_id=111, user_id=222, message_type="group", group_id=999)
    gevt = build_message_event(group_cfg, "群测试", message_id=8, timestamp=1700000001)
    assert gevt["message_type"] == "group"
    assert gevt["group_id"] == 999


def test_extract_plain_text_strips_cq_and_non_text_segments() -> None:
    assert (
        extract_plain_text("[CQ:at,qq=123] 你好&#44;世界 [CQ:face,id=1]")
        == "你好,世界"
    )
    assert (
        extract_plain_text(
            [
                {"type": "at", "data": {"qq": "123"}},
                {"type": "text", "data": {"text": "第一句。"}},
                {"type": "image", "data": {"file": "a.jpg"}},
                {"type": "text", "data": {"text": "第二句！"}},
            ]
        )
        == "第一句。第二句！"
    )


def test_reverse_ws_client_roundtrip() -> None:
    async def _run() -> None:
        transport = FakeWebSocketTransport()
        seen_url: list[str] = []

        async def _factory(url: str, headers: dict[str, str]) -> FakeWebSocketTransport:
            seen_url.append(url)
            assert headers["X-Self-ID"] == "100000001"
            return transport

        cfg = OneBotConfig(
            mode="reverse_ws",
            reverse_ws_url="ws://127.0.0.1:6199/ws",
            heartbeat_interval_seconds=0.0,
        )
        client = OneBotReverseWSClient(cfg, transport_factory=_factory)
        await client.start()
        try:
            reply = await client.ask(
                AsrTranscript(text="现在几点了", device_id="lx04-desk-01"),
                timeout_seconds=3.0,
            )
            assert reply.text == "AstrBot收到：现在几点了"
            assert reply.source == "onebot"
            assert seen_url == ["ws://127.0.0.1:6199/ws"]

            # Verify lifecycle connect, user message, and ACK response were emitted
            assert transport.sent_frames[0]["post_type"] == "meta_event"
            assert transport.sent_frames[1]["post_type"] == "message"
            ack = transport.sent_frames[2]
            assert ack["status"] == "ok"
            assert ack["retcode"] == 0
            assert ack["echo"] == "echo-reply-1"
        finally:
            await client.stop()
            assert transport.closed is True

    asyncio.run(_run())


def test_reverse_ws_client_rejects_placeholder_url() -> None:
    async def _run() -> None:
        cfg = OneBotConfig(
            mode="reverse_ws",
            reverse_ws_url="ws://<ASTRBOT_HOST_IP>:6199/ws",
        )
        client = OneBotReverseWSClient(cfg)
        with pytest.raises(ValueError, match="placeholder"):
            await client.start()

    asyncio.run(_run())
