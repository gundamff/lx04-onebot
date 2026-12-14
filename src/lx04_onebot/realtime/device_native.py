"""Mode 3 realtime host backend when Doubao Seeduplex runs on the speaker (no PC audio relay)."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from lx04_onebot.config import RealtimeVoiceConfig
from lx04_onebot.realtime.base import RealtimeEvent, RealtimeSessionInfo, RealtimeVoiceBackend


class DeviceNativeDuplexRealtimeBackend(RealtimeVoiceBackend):
    """Telemetry-driven backend: cloud WS and PCM live on the LX04 APK; PC consumes normalized events."""

    IMPLEMENTED: bool = True

    def __init__(self, config: RealtimeVoiceConfig) -> None:
        self._config = config
        self._connected = False
        self._queue: asyncio.Queue[RealtimeEvent | None] = asyncio.Queue()
        self._lock = threading.RLock()
        self._telemetry: dict[str, Any] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def provider_name(self) -> str:
        return "device_native_duplex"

    def bind_event_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        with self._lock:
            self._loop = loop

    async def describe(self) -> RealtimeSessionInfo:
        return RealtimeSessionInfo(
            provider=self.provider_name,
            endpoint_url="device://doubao_seeduplex",
            implemented=True,
            connected=self._connected,
            has_api_key=True,
            handoff_after_xiaoai_wake=self._config.handoff_after_xiaoai_wake,
            detail="Doubao Seeduplex duplex session runs on the speaker; host consumes telemetry events.",
        )

    def ingest_telemetry(self, payload: dict[str, Any]) -> None:
        with self._lock:
            self._telemetry = dict(payload)

    def telemetry_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._telemetry)

    def enqueue_events(self, events: list[RealtimeEvent]) -> int:
        if not events:
            return 0
        with self._lock:
            loop = self._loop
            queue = self._queue
        if loop is None or queue is None:
            return 0

        def _put_all() -> None:
            for ev in events:
                queue.put_nowait(ev)

        try:
            loop.call_soon_threadsafe(_put_all)
        except RuntimeError:
            return 0
        return len(events)

    async def open_session(self) -> None:
        self._connected = True
        self._queue = asyncio.Queue()
        try:
            self.bind_event_loop(asyncio.get_running_loop())
        except RuntimeError:
            pass
        await self._queue.put(
            RealtimeEvent(
                kind="session_ready",
                text="device native duplex armed",
                metadata={"provider": self.provider_name},
            )
        )

    async def send_audio(self, chunk) -> None:  # noqa: ANN001
        return None

    async def commit_input_audio(self) -> None:
        return None

    async def set_input_audio_muted(self, muted: bool) -> None:
        return None

    async def interrupt(self) -> None:
        return None

    async def receive_events(self):
        while True:
            ev = await self._queue.get()
            if ev is None:
                break
            yield ev

    async def close_session(self) -> None:
        self._connected = False
        if self._queue is not None:
            await self._queue.put(None)
        self.bind_event_loop(None)