"""Playback sink interfaces and host implementations for Mode 3 realtime audio output."""

from __future__ import annotations

import sys
import threading
import time
import uuid
import wave
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path

from lx04_onebot.realtime.base import RealtimeAudioChunk


class RealtimePlaybackSink(ABC):
    """Narrow host-side playback interface driven by Mode 3 ``assistant_audio`` events.

    ``stop()`` MUST be synchronous so barge-in (``interrupted``) halts playback immediately
    without waiting on async queues or downstream I/O.
    """

    @property
    @abstractmethod
    def is_playing(self) -> bool:
        """Return True while audio output is actively playing or buffered for playback."""
        raise NotImplementedError

    @abstractmethod
    def play_pcm(self, chunk: RealtimeAudioChunk) -> None:
        """Accept a PCM/audio frame from the realtime backend for playback."""
        raise NotImplementedError

    @abstractmethod
    def stop(self) -> None:
        """Immediately halt playback and discard buffered frames (barge-in)."""
        raise NotImplementedError

    def flush(self) -> None:
        """Flush any buffered audio when an assistant audio burst or turn finishes."""
        return None

    def close(self) -> None:
        """Release playback resources cleanly."""
        self.stop()


class NullRealtimePlaybackSink(RealtimePlaybackSink):
    """No-op sink for headless runs and unit tests that do not inspect PCM payloads."""

    def __init__(self) -> None:
        self._playing = False

    @property
    def is_playing(self) -> bool:
        return self._playing

    def play_pcm(self, chunk: RealtimeAudioChunk) -> None:
        if chunk.data:
            self._playing = True

    def stop(self) -> None:
        self._playing = False

    def flush(self) -> None:
        self._playing = False


class RecordingRealtimePlaybackSink(RealtimePlaybackSink):
    """In-memory test/diagnostic sink recording every play, stop, and flush call."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._playing = False
        self.chunks: list[RealtimeAudioChunk] = []
        self.active_chunks: list[RealtimeAudioChunk] = []
        self.events: list[str] = []
        self.stop_count: int = 0
        self.flush_count: int = 0
        self.total_bytes: int = 0

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self._playing

    def play_pcm(self, chunk: RealtimeAudioChunk) -> None:
        if not chunk.data:
            return
        with self._lock:
            self._playing = True
            self.chunks.append(chunk)
            self.active_chunks.append(chunk)
            self.total_bytes += len(chunk.data)
            self.events.append(f"play:{len(chunk.data)}")

    def stop(self) -> None:
        with self._lock:
            self._playing = False
            self.active_chunks.clear()
            self.stop_count += 1
            self.events.append("stop")

    def flush(self) -> None:
        with self._lock:
            self._playing = False
            self.flush_count += 1
            self.events.append("flush")


class WavOrbRealtimePlaybackSink(RealtimePlaybackSink):
    """Host reference sink writing PCM16 bursts to WAV files under audio_cache for ``/api/audio/``.

    This reuses the existing orb ``audio_url`` / 5-band PCM spectrum path without inventing a
    second playback protocol. Set ``play_locally=True`` on Windows to also play the flushed WAV
    asynchronously via stdlib ``winsound`` (with immediate ``SND_PURGE`` on ``stop()``).
    """

    def __init__(
        self,
        *,
        output_dir: str | Path = "audio_cache",
        on_audio_ready: Callable[[str, int], None] | None = None,
        play_locally: bool = False,
        auto_flush_ms: int = 0,
    ) -> None:
        self._output_dir = Path(output_dir)
        self._on_audio_ready = on_audio_ready
        self._play_locally = bool(play_locally)
        self._auto_flush_ms = max(0, int(auto_flush_ms))

        self._lock = threading.RLock()
        self._buffer = bytearray()
        self._sample_rate_hz: int = 24000
        self._channels: int = 1
        self._playing: bool = False
        self._generation: int = 0

        self.last_wav_path: Path | None = None
        self.last_audio_url: str | None = None
        self.written_files: list[Path] = []
        self.stop_count: int = 0
        self.total_bytes: int = 0

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self._playing

    def _buffer_duration_ms_locked(self) -> int:
        bps = max(1, self._sample_rate_hz * max(1, self._channels) * 2)
        return int(len(self._buffer) * 1000 / bps)

    def _purge_local_sound(self) -> None:
        if self._play_locally and sys.platform == "win32":
            try:
                import winsound

                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass

    def _play_local_sound_async(self, wav_path: Path) -> None:
        if not self._play_locally or sys.platform != "win32":
            return
        try:
            import winsound

            winsound.PlaySound(str(wav_path), winsound.SND_FILENAME | winsound.SND_ASYNC)
        except Exception:
            pass

    def play_pcm(self, chunk: RealtimeAudioChunk) -> None:
        if not chunk.data:
            return
        should_flush = False
        with self._lock:
            rate = int(chunk.sample_rate_hz or 24000)
            channels = max(1, int(chunk.channels or 1))
            if self._buffer and (rate != self._sample_rate_hz or channels != self._channels):
                self._flush_locked(keep_playing=True)
            self._sample_rate_hz = rate
            self._channels = channels
            self._buffer.extend(chunk.data)
            self.total_bytes += len(chunk.data)
            self._playing = True
            if self._auto_flush_ms > 0 and self._buffer_duration_ms_locked() >= self._auto_flush_ms:
                should_flush = True
        if should_flush:
            self.flush(keep_playing=True)

    def _flush_locked(self, *, keep_playing: bool = False) -> tuple[Path, str, int, int] | None:
        if not self._buffer:
            if not keep_playing:
                self._playing = False
            return None
        pcm = bytes(self._buffer)
        rate = self._sample_rate_hz
        channels = self._channels
        gen = self._generation
        self._buffer.clear()
        if not keep_playing:
            self._playing = False

        bps = max(1, rate * max(1, channels) * 2)
        duration_ms = max(1, int(len(pcm) * 1000 / bps))
        self._output_dir.mkdir(parents=True, exist_ok=True)
        fname = f"realtime_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.wav"
        wav_path = self._output_dir / fname
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(channels)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(pcm)

        audio_url = f"/api/audio/{fname}"
        self.last_wav_path = wav_path
        self.last_audio_url = audio_url
        self.written_files.append(wav_path)
        return wav_path, audio_url, duration_ms, gen

    def flush(self, *, keep_playing: bool = False) -> None:
        with self._lock:
            flushed = self._flush_locked(keep_playing=keep_playing)
        if flushed is None:
            return
        wav_path, audio_url, duration_ms, gen = flushed
        with self._lock:
            if gen != self._generation:
                return
        self._play_local_sound_async(wav_path)
        if self._on_audio_ready is not None:
            try:
                self._on_audio_ready(audio_url, duration_ms)
            except Exception:
                pass

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
            self._buffer.clear()
            self._playing = False
            self.stop_count += 1
        self._purge_local_sound()
