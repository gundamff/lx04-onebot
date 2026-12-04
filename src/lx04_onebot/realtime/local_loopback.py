"""PC-testable Mode 3 backend: local text/audio loopback (no cloud, no LX04 mic handoff)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from lx04_onebot.config import RealtimeVoiceConfig
from lx04_onebot.realtime.base import (
    RealtimeAudioChunk,
    RealtimeEvent,
    RealtimeSessionInfo,
    RealtimeVoiceBackend,
)


class LocalLoopbackRealtimeBackend(RealtimeVoiceBackend):
    """Echoes PC text (and acknowledges audio frames) without calling external realtime APIs.

    Cloud providers (OpenAI / Gemini Live / Doubao / Hermes network streaming) remain
    stubbed elsewhere. Speaker mic/speaker handoff still waits for real LX04 hardware.
    """

    IMPLEMENTED: bool = True

    def __init__(self, config: RealtimeVoiceConfig) -> None:
        self._config = config
        self._connected = False
        self._queue: asyncio.Queue[RealtimeEvent | None] = asyncio.Queue()
        self._audio_frames = 0

    @property
    def provider_name(self) -> str:
        return "local_loopback"

    async def describe(self) -> RealtimeSessionInfo:
        return RealtimeSessionInfo(
            provider="local_loopback",
            endpoint_url=self._config.endpoint_url or "loopback://local",
            implemented=True,
            connected=self._connected,
            has_api_key=False,
            handoff_after_xiaoai_wake=self._config.handoff_after_xiaoai_wake,
            detail=(
                "PC Mode 3 local_loopback is ready for text/audio session tests without cloud keys. "
                "Does not perform on-device mic/speaker handoff; cloud realtime providers stay stubbed."
            ),
        )

    async def open_session(self) -> None:
        self._connected = True
        self._audio_frames = 0
        await self._queue.put(
            RealtimeEvent(kind="session_ready", text="local_loopback session open", metadata={"pc_only": True})
        )

    async def send_audio(self, chunk: RealtimeAudioChunk) -> None:
        if not self._connected:
            raise RuntimeError("local_loopback session is not open")
        self._audio_frames += 1
        await self._queue.put(
            RealtimeEvent(
                kind="user_audio_received",
                text="",
                audio=chunk,
                metadata={"frames": self._audio_frames, "bytes": len(chunk.data)},
            )
        )

    async def submit_text_turn(self, text: str) -> str:
        """PC Web/CLI helper: open (if needed), echo user text as assistant reply, return reply."""
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("empty realtime text")
        if not self._connected:
            await self.open_session()
        await self._queue.put(RealtimeEvent(kind="user_transcript", text=cleaned))
        reply = f"【Mode3-loopback】已收到：{cleaned}"
        await self._queue.put(RealtimeEvent(kind="assistant_text", text=reply, metadata={"echo": True}))
        return reply

    async def interrupt(self) -> None:
        if self._connected:
            await self._queue.put(RealtimeEvent(kind="interrupted", text="barge-in"))

    async def receive_events(self) -> AsyncIterator[RealtimeEvent]:
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item

    async def close_session(self) -> None:
        if self._connected:
            await self._queue.put(RealtimeEvent(kind="session_closed", text="local_loopback closed"))
            await self._queue.put(None)
        self._connected = False

    def drain_snapshot(self) -> dict[str, Any]:
        return {
            "connected": self._connected,
            "audio_frames": self._audio_frames,
            "queued": self._queue.qsize(),
        }
