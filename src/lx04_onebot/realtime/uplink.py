"""Microphone audio uplink interfaces and PCM framing helpers for Mode 3 realtime sessions."""

from __future__ import annotations

import asyncio
import io
import math
import struct
import wave
from abc import ABC, abstractmethod
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass

from lx04_onebot.realtime.base import RealtimeAudioChunk

DEFAULT_INPUT_SAMPLE_RATE_HZ = 16000
DEFAULT_FRAME_DURATION_MS = 20
DEFAULT_PCM16_FRAME_BYTES = 640  # 16000 Hz * 1 channel * 2 bytes/sample * 0.020 s

_PCM16_CODECS = frozenset({"pcm", "pcm16", "pcm_s16le"})


@dataclass(frozen=True)
class PcmChunkMetrics:
    """Signal diagnostics for a PCM16 audio chunk before and after normalization."""

    raw_rms: float
    out_rms: float
    raw_peak: int
    out_peak: int
    gain_applied: float
    speech_detected: bool


def resample_pcm16_mono(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Linearly resample mono 16-bit little-endian PCM from ``src_rate`` to ``dst_rate``."""
    if not pcm or len(pcm) < 4 or src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate:
        return pcm
    in_samples = len(pcm) // 2
    samples = struct.unpack(f"<{in_samples}h", pcm[: in_samples * 2])
    ratio = float(src_rate) / float(dst_rate)
    out_samples = max(1, int(round(in_samples / ratio)))
    last_idx = in_samples - 1
    out = [0] * out_samples
    for i in range(out_samples):
        pos = i * ratio
        idx = int(pos)
        if idx >= last_idx:
            val = samples[last_idx]
        else:
            frac = pos - idx
            s0 = samples[idx]
            s1 = samples[idx + 1]
            val = int(round(s0 + (s1 - s0) * frac))
        if val > 32767:
            val = 32767
        elif val < -32768:
            val = -32768
        out[i] = val
    return struct.pack(f"<{out_samples}h", *out)


def wav_bytes_to_pcm16_16k_mono(
    wav_bytes: bytes,
    *,
    target_rate: int = DEFAULT_INPUT_SAMPLE_RATE_HZ,
    target_rms: float = 1650.0,
    max_peak: int = 28000,
) -> bytes:
    """Decode 16-bit PCM WAV bytes to normalized 16 kHz mono PCM16 (~-26 dBFS for Seeduplex)."""
    if not wav_bytes:
        raise ValueError("WAV audio payload is empty.")
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            sampwidth = wf.getsampwidth()
            if sampwidth != 2:
                raise ValueError(f"Unsupported WAV sample width {sampwidth * 8}-bit; expected 16-bit PCM.")
            channels = max(1, wf.getnchannels())
            sample_rate_hz = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
    except wave.Error as exc:
        raise ValueError(f"Invalid WAV audio payload: {exc}") from exc

    if not raw or len(raw) < 2:
        return b""

    if channels > 1:
        frame_count = len(raw) // (2 * channels)
        unpacked = struct.unpack(f"<{frame_count * channels}h", raw[: frame_count * channels * 2])
        mono_samples = [
            int(sum(unpacked[i * channels : (i + 1) * channels]) / channels)
            for i in range(frame_count)
        ]
        mono_pcm = struct.pack(f"<{frame_count}h", *mono_samples)
    else:
        mono_pcm = raw[: (len(raw) // 2) * 2]

    if sample_rate_hz != target_rate:
        mono_pcm = resample_pcm16_mono(mono_pcm, sample_rate_hz, target_rate)

    sample_count = len(mono_pcm) // 2
    if sample_count == 0:
        return b""
    samples = struct.unpack(f"<{sample_count}h", mono_pcm)
    dc = sum(samples) / float(sample_count)
    centered = [s - dc for s in samples]
    rms = math.sqrt(sum(c * c for c in centered) / float(sample_count))
    peak = max((abs(c) for c in centered), default=0.0)
    if rms < 1.0 or peak < 1.0:
        return mono_pcm

    gain = target_rms / rms
    gain = max(0.25, min(20.0, gain))
    if peak * gain > max_peak:
        gain = max_peak / peak

    scaled = [
        max(-32768, min(32767, int(round(c * gain))))
        for c in centered
    ]
    return struct.pack(f"<{sample_count}h", *scaled)


class StreamingPcmAgc:
    """Streaming DC-removal + speech-aware AGC lifting quiet LX04 (-40 dBFS) mic audio to ~-26 dBFS.

    Designed around Volcengine Seeduplex input audio constraints:
    - Recommended speech RMS: -31.7 ~ -23.9 dBFS (target ~ -26 dBFS => RMS ~1640)
    - Hard minimum speech RMS: >= -37 dBFS (RMS ~460); peak <= -1 dBFS (~29200)
    - Background noise floor kept low (<= -48 dBFS => RMS ~130) via noise-floor gating.

    Pass-through friendly: if audio arriving from an updated APK is already at healthy
    speech level (RMS >= 900), gain smoothly settles at 1.0x so audio is never double-boosted.
    """

    def __init__(
        self,
        *,
        target_speech_rms: float = 1650.0,
        passthrough_speech_rms: float = 900.0,
        max_gain: float = 24.0,
        max_noise_rms: float = 110.0,
        peak_ceiling: int = 28000,
    ) -> None:
        self._target_speech_rms = float(target_speech_rms)
        self._passthrough_speech_rms = float(passthrough_speech_rms)
        self._max_gain = max(1.0, float(max_gain))
        self._max_noise_rms = max(20.0, float(max_noise_rms))
        self._peak_ceiling = max(4000, min(32000, int(peak_ceiling)))
        self._noise_floor: float = 24.0
        self._current_gain: float = 1.0
        self._hold_chunks: int = 0
        self._initialized: bool = False

    def reset(self) -> None:
        self._noise_floor = 24.0
        self._current_gain = 1.0
        self._hold_chunks = 0
        self._initialized = False

    def process(self, pcm: bytes) -> tuple[bytes, PcmChunkMetrics]:
        if not pcm or len(pcm) < 2:
            return pcm, PcmChunkMetrics(0.0, 0.0, 0, 0, 1.0, False)
        n = len(pcm) // 2
        samples = struct.unpack(f"<{n}h", pcm[: n * 2])
        dc = sum(samples) / float(n)
        centered = [s - dc for s in samples]
        raw_rms = math.sqrt(sum(c * c for c in centered) / float(n))
        raw_peak = int(round(max((abs(c) for c in centered), default=0.0)))

        if not self._initialized:
            self._noise_floor = max(8.0, min(80.0, raw_rms if raw_rms > 1.0 else 20.0))
            self._initialized = True

        speech_thresh = max(32.0, self._noise_floor * 2.1)
        is_speech = (raw_rms >= speech_thresh) or (raw_peak >= max(160, int(self._noise_floor * 6.5)))

        if is_speech:
            self._hold_chunks = 10  # ~200ms hangover across consonant gaps
            if raw_rms >= self._passthrough_speech_rms:
                desired_gain = 1.0
            else:
                desired_gain = min(self._max_gain, self._target_speech_rms / max(raw_rms, 12.0))
                # Never pump noise floor past max_noise_rms during speech either
                desired_gain = min(desired_gain, max(1.0, (self._max_noise_rms * 2.2) / max(self._noise_floor, 8.0)))
            # Fast attack for sudden speech, smooth release if loud
            alpha = 0.45 if desired_gain > self._current_gain else 0.30
            self._current_gain += (desired_gain - self._current_gain) * alpha
        else:
            if raw_rms > 0.5:
                if raw_rms < self._noise_floor:
                    self._noise_floor = self._noise_floor * 0.85 + raw_rms * 0.15
                else:
                    self._noise_floor = min(180.0, self._noise_floor * 0.97 + raw_rms * 0.03)
            if self._hold_chunks > 0:
                self._hold_chunks -= 1
                # Keep modest gain through brief inter-syllable pauses, bounded by noise ceiling
                noise_cap = max(1.0, self._max_noise_rms / max(raw_rms, 8.0))
                self._current_gain = min(self._current_gain, noise_cap)
            else:
                # Quiet silence: gently decay toward 1.0 (or low floor) so background hiss stays < -48 dBFS
                quiet_target = min(2.0, max(1.0, self._max_noise_rms / max(raw_rms, 12.0)))
                self._current_gain += (quiet_target - self._current_gain) * 0.25

        gain = max(1.0, min(self._max_gain, self._current_gain))
        if raw_peak > 0 and raw_peak * gain > self._peak_ceiling:
            gain = max(0.5, float(self._peak_ceiling) / float(raw_peak))

        if abs(gain - 1.0) < 0.03 and abs(dc) < 8.0:
            return pcm[: n * 2], PcmChunkMetrics(
                raw_rms=raw_rms,
                out_rms=raw_rms,
                raw_peak=raw_peak,
                out_peak=raw_peak,
                gain_applied=1.0,
                speech_detected=is_speech,
            )

        out_samples = [
            max(-32768, min(32767, int(round(c * gain))))
            for c in centered
        ]
        out_rms = math.sqrt(sum(s * s for s in out_samples) / float(n))
        out_peak = max((abs(s) for s in out_samples), default=0)
        return struct.pack(f"<{n}h", *out_samples), PcmChunkMetrics(
            raw_rms=raw_rms,
            out_rms=out_rms,
            raw_peak=raw_peak,
            out_peak=out_peak,
            gain_applied=gain,
            speech_detected=is_speech,
        )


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
