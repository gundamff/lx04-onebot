"""Microphone audio uplink interfaces and PCM framing helpers for Mode 3 realtime sessions."""

from __future__ import annotations

import asyncio
import io
import wave
from abc import ABC, abstractmethod
from collections.abc import AsyncIterable, AsyncIterator

from lx04_onebot.realtime.base import RealtimeAudioChunk

DEFAULT_INPUT_SAMPLE_RATE_HZ = 16000
DEFAULT_FRAME_DURATION_MS = 20
DEFAULT_PCM16_FRAME_BYTES = 640  # 16000 Hz * 1 channel * 2 bytes/sample * 0.020 s

_PCM16_CODECS = frozenset({"pcm", "pcm16", "pcm_s16le"})


def pcm_frame_byte_size(
    sample_rate_hz: int = DEFAULT_INPUT_SAMPLE_RATE_HZ,
    channels: int = 1,
    frame_duration_ms: int = DEFAULT_FRAME_DURATION_MS,
) -> int:
    """Compute the byte length of one PCM16 audio frame (640 bytes for 16 kHz mono 20 ms)."""
    rate = max(1, int(sample_rate_hz))
    ch = max(1, int(channels))
    dur_ms = max(1, int(frame_duration_ms))
    samples = max(1, int(round(rate * dur_ms / 1000.0)))
    return samples * ch * 2


def slice_pcm_frames(
    chunk: RealtimeAudioChunk,
    *,
    frame_duration_ms: int = DEFAULT_FRAME_DURATION_MS,
    pad_last: bool = False,
) -> list[RealtimeAudioChunk]:
    """Split a PCM16 chunk into adapter-friendly fixed-duration frames (default ~20 ms / 640 B).

    Non-PCM16 chunks or chunks already within one frame are returned intact without altering data.
    """
    if not chunk.data:
        return []
    codec = (chunk.codec or "pcm16").strip().lower()
    if frame_duration_ms <= 0 or codec not in _PCM16_CODECS:
        return [chunk]

    frame_bytes = pcm_frame_byte_size(
        sample_rate_hz=chunk.sample_rate_hz or DEFAULT_INPUT_SAMPLE_RATE_HZ,
        channels=chunk.channels or 1,
        frame_duration_ms=frame_duration_ms,
    )
    raw = chunk.data
    if len(raw) <= frame_bytes:
        if pad_last and len(raw) < frame_bytes:
            raw = raw + (b"\x00" * (frame_bytes - len(raw)))
        return [
            RealtimeAudioChunk(
                data=raw,
                sample_rate_hz=chunk.sample_rate_hz,
                channels=chunk.channels,
                codec=chunk.codec,
            )
        ]

    frames: list[RealtimeAudioChunk] = []
    for offset in range(0, len(raw), frame_bytes):
        piece = raw[offset : offset + frame_bytes]
        if pad_last and len(piece) < frame_bytes:
            piece = piece + (b"\x00" * (frame_bytes - len(piece)))
        frames.append(
            RealtimeAudioChunk(
                data=piece,
                sample_rate_hz=chunk.sample_rate_hz,
                channels=chunk.channels,
                codec=chunk.codec,
            )
        )
    return frames


def pcm_chunks_from_wav_bytes(
    wav_bytes: bytes,
    *,
    frame_duration_ms: int = DEFAULT_FRAME_DURATION_MS,
    pad_last: bool = False,
) -> list[RealtimeAudioChunk]:
    """Decode standard 16-bit PCM WAV bytes into framed ``RealtimeAudioChunk`` items."""
    if not wav_bytes:
        raise ValueError("WAV audio payload is empty.")
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            sampwidth = wf.getsampwidth()
            if sampwidth != 2:
                raise ValueError(f"Unsupported WAV sample width {sampwidth * 8}-bit; expected 16-bit PCM.")
            channels = wf.getnchannels()
            sample_rate_hz = wf.getframerate()
            pcm_data = wf.readframes(wf.getnframes())
    except wave.Error as exc:
        raise ValueError(f"Invalid WAV audio payload: {exc}") from exc

    if not pcm_data:
        return []
    return slice_pcm_frames(
        RealtimeAudioChunk(
            data=pcm_data,
            sample_rate_hz=sample_rate_hz,
            channels=channels,
            codec="pcm16",
        ),
        frame_duration_ms=frame_duration_ms,
        pad_last=pad_last,
    )


class RealtimeMicSource(ABC):
    """Host-side microphone audio stream source fed into a Mode 3 realtime backend."""

    @abstractmethod
    def frames(self) -> AsyncIterator[RealtimeAudioChunk]:
        """Yield microphone audio chunks until ``close()`` or end-of-stream."""
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        """Stop yielding frames cleanly."""
        raise NotImplementedError


class QueueRealtimeMicSource(RealtimeMicSource):
    """Queue-backed mic source suitable for PC tests, HTTP upload endpoints, and future WebView streams."""

    def __init__(self, *, maxsize: int = 0) -> None:
        self._queue: asyncio.Queue[RealtimeAudioChunk | None] = asyncio.Queue(maxsize=maxsize)
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    async def push(self, chunk: RealtimeAudioChunk) -> None:
        if self._closed:
            raise RuntimeError("QueueRealtimeMicSource is closed.")
        await self._queue.put(chunk)

    def push_nowait(self, chunk: RealtimeAudioChunk) -> None:
        if self._closed:
            raise RuntimeError("QueueRealtimeMicSource is closed.")
        self._queue.put_nowait(chunk)

    async def push_pcm(
        self,
        data: bytes,
        *,
        sample_rate_hz: int = DEFAULT_INPUT_SAMPLE_RATE_HZ,
        channels: int = 1,
        codec: str = "pcm16",
    ) -> None:
        await self.push(
            RealtimeAudioChunk(
                data=data,
                sample_rate_hz=sample_rate_hz,
                channels=channels,
                codec=codec,
            )
        )

    def push_from_thread(self, chunk: RealtimeAudioChunk, loop: asyncio.AbstractEventLoop) -> None:
        """Enqueue a microphone chunk safely from another OS thread (e.g. HTTP server thread)."""
        if self._closed:
            raise RuntimeError("QueueRealtimeMicSource is closed.")
        loop.call_soon_threadsafe(self._queue.put_nowait, chunk)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._queue.put_nowait(None)
        except asyncio.QueueFull:
            pass

    def close_from_thread(self, loop: asyncio.AbstractEventLoop) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            loop.call_soon_threadsafe(self._queue.put_nowait, None)
        except RuntimeError:
            pass

    async def frames(self) -> AsyncIterator[RealtimeAudioChunk]:
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item


class AsyncIterableMicSource(RealtimeMicSource):
    """Adapter wrapping any async iterable of ``RealtimeAudioChunk`` frames."""

    def __init__(self, iterable: AsyncIterable[RealtimeAudioChunk]) -> None:
        self._iterable = iterable
        self._closed = False

    def close(self) -> None:
        self._closed = True

    async def frames(self) -> AsyncIterator[RealtimeAudioChunk]:
        async for chunk in self._iterable:
            if self._closed:
                break
            yield chunk
