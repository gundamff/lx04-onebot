"""Playback sink interfaces and host implementations for Mode 3 realtime audio output."""

from __future__ import annotations

import logging
import os
import re
import struct
import shutil
import subprocess
import sys
import threading
import time
import uuid
import wave
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lx04_onebot.realtime.base import RealtimeAudioChunk
from lx04_onebot.realtime.uplink import resample_pcm16_mono

logger = logging.getLogger(__name__)

REALTIME_SPEAKER_DOWNLINK_RATE_HZ = 24000
REALTIME_SPEAKER_DOWNLINK_CHANNELS = 1

KIOSK_KEEPALIVE_COMPONENT = "io.github.gundamff.lx04onebot/.KioskKeepAliveService"
ACTION_PLAY_TTS = "io.github.gundamff.lx04onebot.ACTION_PLAY_TTS"
ACTION_STOP_TTS = "io.github.gundamff.lx04onebot.ACTION_STOP_TTS"
_SAFE_AUDIO_URL_RE = re.compile(r"^[A-Za-z0-9_./:?&=%-]+$")
_SAFE_ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9._:/-]+$")


def resolve_adb_executable(configured: str | None = None) -> str:
    """Locate ``adb`` reliably even when Android platform-tools is missing from host PATH."""
    raw = (configured or "").strip()
    if raw:
        raw_path = Path(raw)
        if raw_path.is_file():
            return str(raw_path)
        found_raw = shutil.which(raw)
        if found_raw:
            return found_raw

    env_adb = os.environ.get("LX04_ADB", "").strip()
    if env_adb:
        env_path = Path(env_adb)
        if env_path.is_file():
            return str(env_path)
        found_env = shutil.which(env_adb)
        if found_env:
            return found_env

    found_default = shutil.which("adb")
    if found_default:
        return found_default

    exe = "adb.exe" if sys.platform == "win32" else "adb"
    candidates: list[Path] = []
    for env_key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        root = os.environ.get(env_key, "").strip()
        if root:
            candidates.append(Path(root) / "platform-tools" / exe)
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        candidates.append(Path(local_app) / "Android" / "Sdk" / "platform-tools" / exe)
    candidates.append(Path.home() / "AppData" / "Local" / "Android" / "Sdk" / "platform-tools" / exe)
    if sys.platform == "win32":
        candidates.extend(
            [
                Path(r"C:\Android\platform-tools\adb.exe"),
                Path(r"C:\platform-tools\adb.exe"),
            ]
        )
    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue

    return raw or "adb"


def build_speaker_alarm_play_adb_args(
    audio_url: str,
    *,
    service_origin: str = "",
) -> list[str]:
    """Build ADB args to play a host WAV URL on LX04 STREAM_ALARM via KioskKeepAliveService."""
    cleaned = (audio_url or "").strip()
    if not cleaned or not _SAFE_AUDIO_URL_RE.match(cleaned):
        raise ValueError(f"Unsafe or empty speaker audio_url: {audio_url!r}")
    args: list[str] = [
        "shell",
        "am",
        "start-foreground-service",
        "-a",
        ACTION_PLAY_TTS,
        "-n",
        KIOSK_KEEPALIVE_COMPONENT,
        "--es",
        "tts_audio_url",
        cleaned,
        "--es",
        "asr_mode",
        "official_intercept",
        "--ez",
        "skip_wake_speech",
        "true",
    ]
    origin = (service_origin or "").strip().rstrip("/")
    if origin:
        if not _SAFE_ORIGIN_RE.match(origin):
            raise ValueError(f"Unsafe speaker service_origin: {service_origin!r}")
        args.extend(["--es", "start_url", origin])
    return args


def build_speaker_alarm_stop_adb_args() -> list[str]:
    """Build ADB args to synchronously halt LX04 STREAM_ALARM playback via KioskKeepAliveService."""
    return [
        "shell",
        "am",
        "start-foreground-service",
        "-a",
        ACTION_STOP_TTS,
        "-n",
        KIOSK_KEEPALIVE_COMPONENT,
    ]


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


class SpeakerStreamRealtimePlaybackSink(RealtimePlaybackSink):
    """Mode 3 downlink: buffer PCM on the host for the speaker to pull via GET /api/realtime/speaker.

    The LX04 app writes into one persistent ``AudioTrack`` (``STREAM_VOICE_CALL``, 24 kHz mono PCM16).
    ``stop()`` ends active HTTP streams so the device can ``pause``/``flush``/``play`` on barge-in.
    """

    def __init__(
        self,
        *,
        output_dir: str | Path = "audio_cache",
        on_audio_ready: Callable[[str, int], None] | None = None,
        max_queue_bytes: int = 4 * 1024 * 1024,
    ) -> None:
        self._output_dir = Path(output_dir)
        self._on_audio_ready = on_audio_ready
        self._max_queue_bytes = max(64 * 1024, int(max_queue_bytes))

        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._queue = bytearray()
        self._playing: bool = False
        self._generation: int = 0
        self._stream_epoch: int = 0
        self._session_open: bool = True

        self.stop_count: int = 0
        self.total_bytes: int = 0
        self.stream_epochs: list[int] = []

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return bool(self._playing or self._queue)

    def _normalize_pcm(self, chunk: RealtimeAudioChunk) -> bytes:
        raw = bytes(chunk.data or b"")
        if not raw:
            return b""
        rate = int(chunk.sample_rate_hz or REALTIME_SPEAKER_DOWNLINK_RATE_HZ)
        channels = max(1, int(chunk.channels or 1))
        if channels > 1:
            samples = len(raw) // 2
            if samples < 1:
                return b""
            unpacked = struct.unpack(f"<{samples}h", raw[: samples * 2])
            mono: list[int] = []
            for i in range(0, samples, channels):
                acc = 0
                for ch in range(channels):
                    idx = i + ch
                    if idx < samples:
                        acc += unpacked[idx]
                mono.append(int(acc / channels))
            raw = struct.pack(f"<{len(mono)}h", *mono)
            channels = 1
        if rate != REALTIME_SPEAKER_DOWNLINK_RATE_HZ:
            raw = resample_pcm16_mono(raw, rate, REALTIME_SPEAKER_DOWNLINK_RATE_HZ)
        return raw

    def play_pcm(self, chunk: RealtimeAudioChunk) -> None:
        pcm = self._normalize_pcm(chunk)
        if not pcm:
            return
        with self._cond:
            if len(self._queue) + len(pcm) > self._max_queue_bytes:
                overflow = len(self._queue) + len(pcm) - self._max_queue_bytes
                if overflow >= len(self._queue):
                    self._queue.clear()
                else:
                    del self._queue[:overflow]
            self._queue.extend(pcm)
            self.total_bytes += len(pcm)
            self._playing = True
            self._cond.notify_all()

    def stop(self) -> None:
        with self._cond:
            self._generation += 1
            self._stream_epoch += 1
            self.stream_epochs.append(self._stream_epoch)
            self._queue.clear()
            self._playing = False
            self.stop_count += 1
            self._cond.notify_all()

    def close(self) -> None:
        with self._cond:
            self._session_open = False
            self._cond.notify_all()
        super().close()

    def iter_stream_chunks(self, *, read_timeout: float = 0.08, max_chunk: int = 8192):
        """Yield PCM bytes for one device pull until barge-in ``stop()`` or session ``close()``."""
        if not isinstance(max_chunk, int) or max_chunk < 256:
            max_chunk = 8192
        with self._lock:
            start_epoch = self._stream_epoch
        while True:
            with self._cond:
                while (
                    not self._queue
                    and self._session_open
                    and self._stream_epoch == start_epoch
                ):
                    self._cond.wait(timeout=max(0.05, float(read_timeout)))
                if not self._session_open:
                    return
                if self._stream_epoch != start_epoch:
                    return
                if not self._queue:
                    continue
                take = min(max_chunk, len(self._queue))
                chunk = bytes(self._queue[:take])
                del self._queue[:take]
                if not self._queue:
                    self._playing = False
            yield chunk

    def play_wav_url(self, audio_url: str, duration_ms: int = 0) -> bool:
        """Stream a cached host WAV (e.g. early filler) into the same downlink queue."""
        cleaned = (audio_url or "").strip()
        if not cleaned.startswith("/api/audio/"):
            return False
        fname = cleaned[len("/api/audio/") :].strip("/")
        if not fname or "/" in fname or ".." in fname:
            return False
        wav_path = self._output_dir / fname
        if not wav_path.is_file():
            return False
        try:
            with wave.open(str(wav_path), "rb") as wf:
                pcm = wf.readframes(wf.getnframes())
                rate = wf.getframerate()
                channels = wf.getnchannels()
        except Exception:
            return False
        self.play_pcm(
            RealtimeAudioChunk(
                data=pcm,
                sample_rate_hz=rate,
                channels=channels,
                codec="pcm16",
            )
        )
        return True


DEFAULT_SPEAKER_ALARM_AUTO_FLUSH_MS = 320


class SpeakerAlarmRealtimePlaybackSink(RealtimePlaybackSink):
    """Mode 3 downlink playback sink targeting the LX04 speaker via Android STREAM_ALARM.

    Packages PCM16 audio bursts into WAV files under ``audio_cache`` (exposed via ``/api/audio/``)
    and triggers on-device playback via the same ``KioskKeepAliveService`` ``ACTION_PLAY_TTS``
    (``STREAM_ALARM``) service path used by turn-based Path B TTS. ``stop()`` synchronously clears
    any buffered PCM and triggers ``ACTION_STOP_TTS`` (or an injected ``stop_hook``) for barge-in.
    """

    def __init__(
        self,
        *,
        output_dir: str | Path = "audio_cache",
        on_audio_ready: Callable[[str, int], None] | None = None,
        play_hook: Callable[[str, int], None] | None = None,
        stop_hook: Callable[[], None] | None = None,
        service_origin: str = "",
        adb_path: str = "adb",
        device_serial: str | None = None,
        adb_runner: Callable[..., Any] | None = None,
        adb_timeout_seconds: float = 5.0,
        auto_flush_ms: int = DEFAULT_SPEAKER_ALARM_AUTO_FLUSH_MS,
    ) -> None:
        self._output_dir = Path(output_dir)
        self._on_audio_ready = on_audio_ready
        self._play_hook = play_hook
        self._stop_hook = stop_hook
        self._service_origin = (service_origin or "").strip().rstrip("/")
        self._adb_path = resolve_adb_executable(adb_path)
        self._device_serial = (device_serial or "").strip() or None
        self._adb_runner = adb_runner
        self._adb_timeout_seconds = max(0.5, float(adb_timeout_seconds))
        self._auto_flush_ms = max(0, int(auto_flush_ms))

        self._lock = threading.RLock()
        self._buffer = bytearray()
        self._sample_rate_hz: int = 24000
        self._channels: int = 1
        self._playing: bool = False
        self._device_playing_until: float = 0.0
        self._generation: int = 0

        self.last_wav_path: Path | None = None
        self.last_audio_url: str | None = None
        self.written_files: list[Path] = []
        self.played_urls: list[tuple[str, int]] = []
        self.flush_count: int = 0
        self.stop_count: int = 0
        self.total_bytes: int = 0

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return bool(self._playing or time.monotonic() < self._device_playing_until)

    def _buffer_duration_ms_locked(self) -> int:
        bps = max(1, self._sample_rate_hz * max(1, self._channels) * 2)
        return int(len(self._buffer) * 1000 / bps)

    def _run_adb(self, args: list[str]) -> Any:
        if self._adb_runner is not None:
            return self._adb_runner(*args)
        cmd = [self._adb_path]
        if self._device_serial:
            cmd.extend(["-s", self._device_serial])
        cmd.extend(args)
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self._adb_timeout_seconds,
        )

    def _dispatch_play(self, audio_url: str, duration_ms: int) -> None:
        try:
            if self._play_hook is not None:
                self._play_hook(audio_url, duration_ms)
                return
            adb_args = build_speaker_alarm_play_adb_args(
                audio_url,
                service_origin=self._service_origin,
            )
            res = self._run_adb(adb_args)
            rc = getattr(res, "returncode", 0)
            if isinstance(rc, int) and rc != 0:
                err = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
                logger.warning(
                    "SpeakerAlarmRealtimePlaybackSink play rc=%s (%s): %s",
                    rc,
                    audio_url,
                    err[:200],
                )
        except Exception as exc:
            logger.warning("SpeakerAlarmRealtimePlaybackSink play failed (%s): %s", audio_url, exc)

    def _dispatch_stop(self) -> None:
        try:
            if self._stop_hook is not None:
                self._stop_hook()
                return
            adb_args = build_speaker_alarm_stop_adb_args()
            res = self._run_adb(adb_args)
            rc = getattr(res, "returncode", 0)
            if isinstance(rc, int) and rc != 0:
                err = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
                logger.warning("SpeakerAlarmRealtimePlaybackSink stop rc=%s: %s", rc, err[:200])
        except Exception as exc:
            logger.warning("SpeakerAlarmRealtimePlaybackSink stop failed: %s", exc)

    def play_pcm(self, chunk: RealtimeAudioChunk) -> None:
        if not chunk.data:
            return
        should_flush = False
        pending_format_flush: tuple[Path, str, int, int] | None = None
        with self._lock:
            rate = int(chunk.sample_rate_hz or 24000)
            channels = max(1, int(chunk.channels or 1))
            if self._buffer and (rate != self._sample_rate_hz or channels != self._channels):
                pending_format_flush = self._write_buffer_to_wav_locked(keep_playing=True)
            self._sample_rate_hz = rate
            self._channels = channels
            self._buffer.extend(chunk.data)
            self.total_bytes += len(chunk.data)
            self._playing = True
            if self._auto_flush_ms > 0 and self._buffer_duration_ms_locked() >= self._auto_flush_ms:
                should_flush = True
        if pending_format_flush is not None:
            self._emit_flushed(pending_format_flush)
        if should_flush:
            self.flush(keep_playing=True)

    def _write_buffer_to_wav_locked(
        self,
        *,
        keep_playing: bool = False,
    ) -> tuple[Path, str, int, int] | None:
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
        self.flush_count += 1
        return wav_path, audio_url, duration_ms, gen

    def _emit_flushed(self, flushed: tuple[Path, str, int, int]) -> None:
        _wav_path, audio_url, duration_ms, gen = flushed
        with self._lock:
            if gen != self._generation:
                return
            self._device_playing_until = max(
                self._device_playing_until,
                time.monotonic() + (duration_ms / 1000.0),
            )
            self.played_urls.append((audio_url, duration_ms))
        if self._on_audio_ready is not None:
            try:
                self._on_audio_ready(audio_url, duration_ms)
            except Exception:
                pass
        with self._lock:
            if gen != self._generation:
                return
        self._dispatch_play(audio_url, duration_ms)

    def flush(self, *, keep_playing: bool = False) -> None:
        with self._lock:
            flushed = self._write_buffer_to_wav_locked(keep_playing=keep_playing)
        if flushed is None:
            return
        self._emit_flushed(flushed)

    def play_wav_url(self, audio_url: str, duration_ms: int = 0) -> bool:
        """Directly dispatch a pre-cached host WAV URL (e.g. early filler) on STREAM_ALARM.

        Can be halted synchronously via ``stop()`` (``ACTION_STOP_TTS``) when formal audio arrives.
        Intentionally skips ``_on_audio_ready`` so filler does not flip the orb into ``speaking``.
        """
        cleaned = (audio_url or "").strip()
        if not cleaned or not _SAFE_AUDIO_URL_RE.match(cleaned):
            return False
        dur = max(0, int(duration_ms or 0))
        with self._lock:
            gen = self._generation
            if dur > 0:
                self._device_playing_until = max(
                    self._device_playing_until,
                    time.monotonic() + (dur / 1000.0),
                )
            self.played_urls.append((cleaned, dur))
        with self._lock:
            if gen != self._generation:
                return False
        self._dispatch_play(cleaned, dur)
        return True

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
            self._buffer.clear()
            self._playing = False
            self._device_playing_until = 0.0
            self.stop_count += 1
        self._dispatch_stop()
