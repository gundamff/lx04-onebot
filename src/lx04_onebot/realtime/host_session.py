"""Host-side Mode 3 realtime voice event consumption loop.

Consumes normalized ``RealtimeEvent`` objects from any ``RealtimeVoiceBackend``
(``local_loopback``, ``gemini_live``, ``doubao_seeduplex``, or a mock backend in tests)
and drives:
- The existing Orb snapshot / ``/api/orb`` state machine (green user caption, white
  assistant caption, ``思考中`` waiting state, both captions kept visible on barge-in)
- An injectable ``RealtimePlaybackSink`` with synchronous ``stop()`` for immediate barge-in
- Optional microphone audio uplink (``RealtimeMicSource`` or ``push_mic_audio``)
- Optional normalized ``RealtimeToolCall`` callback hook (no tool platform)
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import struct
import time
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any, Protocol, runtime_checkable

from lx04_onebot.config import EarlyFeedbackConfig, RealtimeVoiceConfig, TTSConfig
from lx04_onebot.early_feedback import (
    EarlyFeedbackController,
    FillerAudioCache,
    FillerAudioClip,
    read_wav_pcm16,
)
from lx04_onebot.realtime.base import (
    RealtimeAudioChunk,
    RealtimeEvent,
    RealtimeToolCall,
    RealtimeVoiceBackend,
    create_realtime_backend,
)
from lx04_onebot.realtime.playback import NullRealtimePlaybackSink, RealtimePlaybackSink
from lx04_onebot.realtime.uplink import (
    DEFAULT_FRAME_DURATION_MS,
    DEFAULT_INPUT_SAMPLE_RATE_HZ,
    RealtimeMicSource,
    slice_pcm_frames,
)

logger = logging.getLogger(__name__)

# int16 peak. Free-mic room noise stays under this; a real syllable does not.
# LX04 secondary AudioRecord while XiaoAI still owns the primary path often
# lands around 200-900, so 1200 left whole handoffs with speech_seen=false.
_MIC_SPEECH_PEAK_REARM = 350
_MIC_SOFT_GAIN_MIN_PEAK = 40
_MIC_SOFT_GAIN_TARGET_PEAK = 9000
_MIC_SOFT_GAIN_MAX = 24.0


def _pcm16_abs_peak(pcm: bytes) -> int:
    if len(pcm) < 2:
        return 0
    count = len(pcm) // 2
    peak = 0
    for sample in struct.unpack_from(f"<{count}h", pcm):
        mag = sample if sample >= 0 else -sample
        if mag > peak:
            peak = mag
    return peak


def _pcm16_soft_gain(pcm: bytes, *, peak: int | None = None) -> tuple[bytes, int, bool]:
    """Boost quiet LX04 secondary-capture frames toward a usable speech peak."""
    if len(pcm) < 2:
        return pcm, 0, False
    pk = int(peak if peak is not None else _pcm16_abs_peak(pcm))
    if pk < _MIC_SOFT_GAIN_MIN_PEAK or pk >= _MIC_SPEECH_PEAK_REARM:
        return pcm, pk, False
    gain = min(_MIC_SOFT_GAIN_MAX, _MIC_SOFT_GAIN_TARGET_PEAK / float(pk))
    count = len(pcm) // 2
    samples = struct.unpack_from(f"<{count}h", pcm)
    out = []
    new_peak = 0
    for sample in samples:
        v = int(sample * gain)
        if v > 32767:
            v = 32767
        elif v < -32768:
            v = -32768
        out.append(v)
        mag = v if v >= 0 else -v
        if mag > new_peak:
            new_peak = mag
    return struct.pack(f"<{count}h", *out), new_peak, True


@runtime_checkable
class RealtimeOrbTarget(Protocol):
    """Minimal Orb interface satisfied by ``PreviewRuntime`` and lightweight test doubles."""

    def set_preview_orb_state(
        self,
        state_name: str,
        subtitle: str | None = None,
        *,
        user_text: str | None = None,
        clear_captions: bool = False,
        turn_source: str | None = None,
        audio_url: str | None = None,
        tts_started_at_ms: int | None = None,
        tts_duration_ms: int | None = None,
        tts_done: bool = False,
        keep_orb: bool | None = None,
        thinking_text: str | None = None,
        thinking_append: bool = False,
        thinking_stage: str | None = None,
        thinking_detail: str | None = None,
        thinking_started_at_ms: int | None = None,
    ) -> dict[str, Any]: ...


class _NullOrbTarget:
    """Fallback no-op orb target when a session is constructed without an orb UI sink."""

    def set_preview_orb_state(
        self,
        state_name: str,
        subtitle: str | None = None,
        *,
        user_text: str | None = None,
        clear_captions: bool = False,
        turn_source: str | None = None,
        audio_url: str | None = None,
        tts_started_at_ms: int | None = None,
        tts_duration_ms: int | None = None,
        tts_done: bool = False,
        keep_orb: bool | None = None,
        thinking_text: str | None = None,
        thinking_append: bool = False,
        thinking_stage: str | None = None,
        thinking_detail: str | None = None,
        thinking_started_at_ms: int | None = None,
    ) -> dict[str, Any]:
        return {
            "orb_state": state_name,
            "subtitle": subtitle or "",
            "user_text": user_text or "",
            "caption_user": user_text or "",
            "caption_ai": "" if state_name == "thinking" else (subtitle or ""),
            "thinking_text": thinking_text or "",
            "thinking_detail": thinking_detail or "",
            "keep_orb": bool(keep_orb),
        }


@dataclass(frozen=True)
class RealtimeHostConfig:
    """Tuning knobs for the host-side Mode 3 realtime session loop."""

    thinking_text: str = "思考中…"
    thinking_delay_seconds: float = 0.0
    partial_thinking_delay_seconds: float = 0.25
    idle_timeout_seconds: float = 30.0
    post_turn_idle_seconds: float | None = None
    return_to_idle_on_turn_complete: bool = False
    close_on_idle_timeout: bool = False
    # Device handoff mutes uplink until the first PCM frame. Official ASR text
    # is not a substitute, and silence must not time the socket out.
    mute_input_until_mic: bool = False
    # Empty handoff used to arm idle_timeout at session_ready and hang up
    # before any user audio arrived. Wait for speech, with a long leak guard.
    defer_idle_until_user_audio: bool = False
    no_input_timeout_seconds: float = 180.0
    uplink_frame_duration_ms: int = DEFAULT_FRAME_DURATION_MS
    pad_last_uplink_frame: bool = False
    turn_source_prefix: str = "realtime"
    early_feedback: EarlyFeedbackConfig | None = None


@dataclass(frozen=True)
class RealtimeHostSnapshot:
    """Thread-safe status snapshot of a ``RealtimeHostSession`` (never includes secrets)."""

    running: bool
    ready: bool
    closing: bool
    provider: str
    session_id: str
    orb_state: str
    user_text: str
    assistant_text: str
    events_processed: int
    turns_completed: int
    interrupt_count: int
    audio_chunks_played: int
    audio_bytes_played: int
    mic_frames_sent: int
    mic_bytes_sent: int
    tool_calls_count: int
    playback_active: bool
    last_error: str


def _parse_tool_call_event(event: RealtimeEvent, *, default_provider: str) -> RealtimeToolCall:
    meta = event.metadata if isinstance(event.metadata, dict) else {}
    name = str(meta.get("name") or event.text or "").strip() or "unknown_tool"
    call_id = str(meta.get("call_id") or meta.get("id") or "")
    provider = str(meta.get("provider") or default_provider or "")
    raw_args_val = meta.get("raw_arguments")
    args_val = meta.get("arguments")

    args_dict: dict[str, Any]
    raw_args_str: str
    if isinstance(args_val, dict):
        args_dict = dict(args_val)
        raw_args_str = str(raw_args_val) if isinstance(raw_args_val, str) else json.dumps(args_dict, ensure_ascii=False)
    elif isinstance(args_val, str):
        raw_args_str = args_val
        try:
            parsed = json.loads(args_val) if args_val.strip() else {}
            args_dict = parsed if isinstance(parsed, dict) else {"value": parsed}
        except json.JSONDecodeError:
            args_dict = {}
    elif isinstance(raw_args_val, str):
        raw_args_str = raw_args_val
        try:
            parsed = json.loads(raw_args_val) if raw_args_val.strip() else {}
            args_dict = parsed if isinstance(parsed, dict) else {"value": parsed}
        except json.JSONDecodeError:
            args_dict = {}
    else:
        args_dict = {}
        raw_args_str = ""

    return RealtimeToolCall(
        name=name,
        arguments=args_dict,
        raw_arguments=raw_args_str,
        call_id=call_id,
        provider=provider,
        raw_event=event,
    )


class RealtimeHostSession:
    """Host-side Mode 3 realtime session manager and ``RealtimeEvent`` consumption loop."""

    def __init__(
        self,
        backend: RealtimeVoiceBackend,
        *,
        orb: RealtimeOrbTarget | None = None,
        playback_sink: RealtimePlaybackSink | None = None,
        mic_source: RealtimeMicSource | None = None,
        on_tool_call: Callable[[RealtimeToolCall], Any] | None = None,
        on_event: Callable[[RealtimeEvent], Any] | None = None,
        config: RealtimeHostConfig | None = None,
        filler_cache: FillerAudioCache | None = None,
        tts_config: TTSConfig | None = None,
        early_feedback_controller: EarlyFeedbackController | None = None,
    ) -> None:
        self._backend = backend
        self._orb: RealtimeOrbTarget = orb if orb is not None else _NullOrbTarget()
        self._playback: RealtimePlaybackSink = (
            playback_sink if playback_sink is not None else NullRealtimePlaybackSink()
        )
        self._default_mic_source = mic_source
        self._active_mic_source: RealtimeMicSource | None = None
        self._on_tool_call = on_tool_call
        self._on_event = on_event
        self._config = config if config is not None else RealtimeHostConfig()
        self._early_feedback_cfg: EarlyFeedbackConfig = (
            self._config.early_feedback if self._config.early_feedback is not None else EarlyFeedbackConfig()
        )
        self._early_feedback: EarlyFeedbackController = (
            early_feedback_controller
            if early_feedback_controller is not None
            else EarlyFeedbackController(self._early_feedback_cfg)
        )
        self._filler_cache: FillerAudioCache | None = filler_cache
        self._tts_config: TTSConfig | None = tts_config
        self._active_early_turn_gen: int = 0

        self._state_lock = threading.RLock()
        self._send_lock: asyncio.Lock | None = None
        self._event_task: asyncio.Task[None] | None = None
        self._uplink_task: asyncio.Task[None] | None = None
        self._thinking_timer: asyncio.TimerHandle | None = None
        self._idle_timer: asyncio.TimerHandle | None = None

        self._running: bool = False
        self._stopping: bool = False
        self._ready: bool = False
        self._closing: bool = False
        self._ended_with_error: bool = False
        self._session_id: str = ""
        self._orb_state: str = "idle"
        self._user_text: str = ""
        self._assistant_text: str = ""
        self._turn_has_user_text: bool = False
        self._turn_has_assistant_text: bool = False
        self._interrupted_preserve_ai: bool = False

        self._events_processed: int = 0
        self._turns_completed: int = 0
        self._interrupt_count: int = 0
        self._audio_chunks_played: int = 0
        self._audio_chunks_at_turn_start: int = 0
        self._audio_bytes_played: int = 0
        self._mic_frames_sent: int = 0
        self._mic_bytes_sent: int = 0
        self._user_speech_seen: bool = False
        self._mic_peak_max: int = 0
        self._mic_peak_last: int = 0
        self._mic_soft_gain_frames: int = 0
        self._last_error: str = ""
        self._commit_sent: bool = False
        self._input_muted: bool = False
        self._mic_pcm_seen: bool = False
        self._awaiting_endpoint_commit: bool = False
        self._last_speech_mono: float = 0.0
        self._endpoint_commit_sent_for_utt: bool = False
        self._downlink_watch_task: asyncio.Task[None] | None = None
        self._tool_calls: deque[dict[str, Any]] = deque(maxlen=20)
        self._tool_calls_count: int = 0

    @classmethod
    def from_config(
        cls,
        realtime_config: RealtimeVoiceConfig,
        *,
        orb: RealtimeOrbTarget | None = None,
        playback_sink: RealtimePlaybackSink | None = None,
        mic_source: RealtimeMicSource | None = None,
        on_tool_call: Callable[[RealtimeToolCall], Any] | None = None,
        on_event: Callable[[RealtimeEvent], Any] | None = None,
        host_config: RealtimeHostConfig | None = None,
    ) -> RealtimeHostSession:
        """Construct a host session using ``create_realtime_backend(realtime_config)``."""
        backend = create_realtime_backend(realtime_config)
        return cls(
            backend,
            orb=orb,
            playback_sink=playback_sink,
            mic_source=mic_source,
            on_tool_call=on_tool_call,
            on_event=on_event,
            config=host_config,
        )

    @property
    def backend(self) -> RealtimeVoiceBackend:
        return self._backend

    @property
    def playback_sink(self) -> RealtimePlaybackSink:
        return self._playback

    @property
    def provider_name(self) -> str:
        return self._backend.provider_name

    @property
    def is_running(self) -> bool:
        with self._state_lock:
            return self._running

    @property
    def _turn_source(self) -> str:
        return f"{self._config.turn_source_prefix}:{self._backend.provider_name}"

    def set_tool_call_handler(self, handler: Callable[[RealtimeToolCall], Any] | None) -> None:
        with self._state_lock:
            self._on_tool_call = handler

    def snapshot(self) -> RealtimeHostSnapshot:
        with self._state_lock:
            return RealtimeHostSnapshot(
                running=self._running,
                ready=self._ready,
                closing=self._closing,
                provider=self._backend.provider_name,
                session_id=self._session_id,
                orb_state=self._orb_state,
                user_text=self._user_text,
                assistant_text=self._assistant_text,
                events_processed=self._events_processed,
                turns_completed=self._turns_completed,
                interrupt_count=self._interrupt_count,
                audio_chunks_played=self._audio_chunks_played,
                audio_bytes_played=self._audio_bytes_played,
                mic_frames_sent=self._mic_frames_sent,
                mic_bytes_sent=self._mic_bytes_sent,
                tool_calls_count=self._tool_calls_count,
                playback_active=self._playback.is_playing,
                last_error=self._last_error,
            )

    def ingest_external_events(self, events: list[RealtimeEvent]) -> int:
        """Thread-safe feed for device telemetry normalized events (device_native_duplex)."""
        backend = self._backend
        enqueue = getattr(backend, "enqueue_events", None)
        if callable(enqueue):
            return int(enqueue(events))
        return 0

    def apply_device_native_telemetry(self, payload: dict[str, Any]) -> None:
        """Merge speaker-reported duplex stats (no PCM on the host)."""
        with self._state_lock:
            prev_orb = self._orb_state
            self._mic_bytes_sent = max(
                self._mic_bytes_sent, int(payload.get("mic_bytes_sent") or 0)
            )
            self._mic_frames_sent = max(
                self._mic_frames_sent, int(payload.get("mic_frames_sent") or 0)
            )
            self._audio_bytes_played = max(
                self._audio_bytes_played, int(payload.get("audio_bytes_played") or 0)
            )
            self._audio_chunks_played = max(
                self._audio_chunks_played, int(payload.get("audio_chunks_played") or 0)
            )
            if payload.get("user_speech_seen"):
                self._user_speech_seen = True
            ut = str(payload.get("user_text") or "").strip()
            if ut:
                self._user_text = ut
            at = str(payload.get("assistant_text") or "").strip()
            if at:
                self._assistant_text = at
            orb = str(payload.get("orb_state") or "").strip().lower()
            if orb in {"listening", "thinking", "speaking", "idle", "error"}:
                self._orb_state = orb
            if not self._ready and bool(payload.get("ready")):
                self._ready = True
            err = str(payload.get("last_error") or "").strip()
            if err:
                self._last_error = err
            if bool(payload.get("ended")):
                self._cancel_idle_timer()
                self._running = False
                self._ready = False
                self._closing = False
                if orb not in {"idle", "error"}:
                    self._orb_state = "error" if err else "idle"
                return
            if (
                orb == "listening"
                and prev_orb in {"speaking", "thinking"}
                and self._running
                and not self._stopping
            ):
                self._arm_idle_timer(self._config.idle_timeout_seconds)
            elif orb in {"speaking", "thinking"}:
                self._cancel_idle_timer()

    def status_dict(self) -> dict[str, Any]:
        snap = self.snapshot()
        with self._state_lock:
            recent_tools = list(self._tool_calls)
            user_speech_seen = self._user_speech_seen
            mic_peak_max = self._mic_peak_max
            mic_peak_last = self._mic_peak_last
            mic_soft_gain_frames = self._mic_soft_gain_frames
            running = self._running
        data = asdict(snap)
        data["recent_tool_calls"] = recent_tools
        data["early_feedback"] = self._early_feedback.stats()
        data["user_speech_seen"] = user_speech_seen
        data["mic_peak_max"] = int(mic_peak_max)
        data["mic_peak_last"] = int(mic_peak_last)
        data["mic_soft_gain_frames"] = int(mic_soft_gain_frames)
        data["idle_waiting_for_user_audio"] = bool(
            self._config.defer_idle_until_user_audio and running and not user_speech_seen
        )
        return data

    def early_feedback_stats(self) -> dict[str, int]:
        return self._early_feedback.stats()

    # -------------------- Lifecycle --------------------

    async def start(self, *, mic_source: RealtimeMicSource | None = None) -> None:
        """Open the backend session and start consuming ``receive_events()``."""
        with self._state_lock:
            if self._running:
                return
            self._running = True
            self._stopping = False
            self._ready = False
            self._closing = False
            self._ended_with_error = False
            self._session_id = ""
            self._user_text = ""
            self._assistant_text = ""
            self._turn_has_user_text = False
            self._turn_has_assistant_text = False
            self._interrupted_preserve_ai = False
            self._user_speech_seen = False
            self._mic_peak_max = 0
            self._mic_peak_last = 0
            self._mic_soft_gain_frames = 0
            self._mic_pcm_seen = False
            self._awaiting_endpoint_commit = False
            self._last_speech_mono = 0.0
            self._endpoint_commit_sent_for_utt = False
            self._last_error = ""

        self._send_lock = asyncio.Lock()
        try:
            await self._backend.open_session()
        except Exception as exc:
            err_msg = str(exc) or type(exc).__name__
            with self._state_lock:
                self._running = False
                self._ended_with_error = True
                self._last_error = err_msg
            self._set_orb("error", subtitle=err_msg, user_text="", tts_done=True, keep_orb=False)
            raise

        self._event_task = asyncio.create_task(
            self._consume_events_loop(),
            name=f"realtime-host-events-{self._backend.provider_name}",
        )
        self._downlink_watch_task = asyncio.create_task(
            self._downlink_watch_loop(),
            name=f"realtime-host-downlink-watch-{self._backend.provider_name}",
        )

        effective_mic = mic_source if mic_source is not None else self._default_mic_source
        if effective_mic is not None:
            self._active_mic_source = effective_mic
            self._uplink_task = asyncio.create_task(
                self._uplink_loop(effective_mic),
                name=f"realtime-host-uplink-{self._backend.provider_name}",
            )

    async def open_session(self, *, mic_source: RealtimeMicSource | None = None) -> None:
        """Alias for ``start()`` matching ``RealtimeVoiceBackend.open_session()`` naming."""
        await self.start(mic_source=mic_source)

    async def wait_closed(self) -> None:
        """Await natural completion of the event consumption task."""
        task = self._event_task
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def stop(self) -> None:
        """Close the backend session, stop playback immediately, cancel tasks, and return orb to idle."""
        with self._state_lock:
            was_active = self._running or self._event_task is not None or self._orb_state != "idle"
            self._stopping = True

        self._cancel_thinking_timer()
        self._cancel_idle_timer()
        self._cancel_early_filler(for_formal=False)
        self._playback.stop()

        mic = self._active_mic_source
        self._active_mic_source = None
        if mic is not None:
            try:
                mic.close()
            except Exception:
                pass

        uplink_task = self._uplink_task
        self._uplink_task = None
        current = asyncio.current_task()
        if uplink_task is not None and uplink_task is not current and not uplink_task.done():
            uplink_task.cancel()
            try:
                await uplink_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        try:
            await self._backend.close_session()
        except Exception as exc:
            logger.debug("Ignoring error while closing realtime backend %s: %s", self.provider_name, exc)

        event_task = self._event_task
        self._event_task = None
        if event_task is not None and event_task is not current and not event_task.done():
            event_task.cancel()
            try:
                await event_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        watch_task = self._downlink_watch_task
        self._downlink_watch_task = None
        if watch_task is not None and watch_task is not current and not watch_task.done():
            watch_task.cancel()
            try:
                await watch_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        with self._state_lock:
            self._running = False
            self._ready = False
            self._closing = False
            user_txt = self._user_text
            ai_txt = self._assistant_text

        if was_active:
            self._set_orb("idle", subtitle=ai_txt, user_text=user_txt, tts_done=True, keep_orb=False)

    async def close_session(self) -> None:
        """Alias for ``stop()`` matching ``RealtimeVoiceBackend.close_session()`` naming."""
        await self.stop()

    # -------------------- Uplink & Barge-in --------------------

    async def push_mic_audio(self, chunk: RealtimeAudioChunk) -> int:
        """Frame and stream a microphone audio chunk to the active realtime backend."""
        with self._state_lock:
            if not self._running or self._stopping:
                raise RuntimeError("Realtime host session is not running.")

        raw_peak = _pcm16_abs_peak(chunk.data)
        gained, peak, gained_applied = _pcm16_soft_gain(chunk.data, peak=raw_peak)
        if gained_applied:
            chunk = RealtimeAudioChunk(
                data=gained,
                sample_rate_hz=chunk.sample_rate_hz,
                channels=chunk.channels,
                codec=chunk.codec,
            )
        speech = peak >= _MIC_SPEECH_PEAK_REARM
        # Unmute on the first PCM frame (even silence). Seeduplex VAD cannot hear
        # while input_audio_mute.commit is latched; waiting for a speech peak left
        # whole handoffs with events_processed=1 and no downlink.
        should_unmute = False
        with self._state_lock:
            self._mic_peak_last = int(peak)
            if peak > self._mic_peak_max:
                self._mic_peak_max = int(peak)
            if gained_applied:
                self._mic_soft_gain_frames += 1
            if not self._mic_pcm_seen:
                self._mic_pcm_seen = True
                if self._input_muted:
                    self._input_muted = False
                    should_unmute = True
            if speech:
                self._user_speech_seen = True
                self._last_speech_mono = time.monotonic()
                self._awaiting_endpoint_commit = True
                self._endpoint_commit_sent_for_utt = False
                if self._input_muted:
                    self._input_muted = False
                    should_unmute = True
        if should_unmute:
            try:
                await self._set_input_audio_muted(False)
            except Exception:
                logger.warning("Realtime input unmute failed", exc_info=True)

        frames = slice_pcm_frames(
            chunk,
            frame_duration_ms=self._config.uplink_frame_duration_ms,
            pad_last=self._config.pad_last_uplink_frame,
        )
        if not frames:
            await self._maybe_commit_after_silence(speech=speech)
            return 0

        if self._send_lock is None:
            self._send_lock = asyncio.Lock()

        sent_count = 0
        sent_bytes = 0
        async with self._send_lock:
            for frame in frames:
                with self._state_lock:
                    if not self._running or self._stopping:
                        break
                await self._backend.send_audio(frame)
                sent_count += 1
                sent_bytes += len(frame.data)

        if sent_count > 0:
            with self._state_lock:
                self._mic_frames_sent += sent_count
                self._mic_bytes_sent += sent_bytes
                if speech:
                    self._user_speech_seen = True
            # Silent frames must not keep a stuck session alive. Speech does,
            # otherwise a 30s idle armed at the previous turn cuts the user off.
            if speech:
                with self._state_lock:
                    # Ambient noise above the VAD threshold is not a user turn: until a
                    # transcript / reply exists, keep the no-input ceiling instead of
                    # re-arming a fresh idle window on every noisy frame (stuck-session bug).
                    noise_only = (
                        self._config.defer_idle_until_user_audio
                        and not self._user_text.strip()
                        and not self._assistant_text.strip()
                        and self._turns_completed == 0
                        and self._audio_chunks_played == 0
                    )
                if not noise_only:
                    self._arm_idle_timer(self._config.idle_timeout_seconds)

        # Local endpoint: after speech, a short stretch of quiet means the user
        # finished an utterance. Seeduplex server VAD often never fires on the
        # late/quiet LX04 uplink, so force input_audio_buffer.commit.
        await self._maybe_commit_after_silence(speech=speech)
        return sent_count

    async def push_mic_pcm(
        self,
        pcm_bytes: bytes,
        *,
        sample_rate_hz: int = DEFAULT_INPUT_SAMPLE_RATE_HZ,
        channels: int = 1,
        codec: str = "pcm16",
    ) -> int:
        """Convenience wrapper pushing raw PCM bytes into ``push_mic_audio()``."""
        return await self.push_mic_audio(
            RealtimeAudioChunk(
                data=pcm_bytes,
                sample_rate_hz=sample_rate_hz,
                channels=channels,
                codec=codec,
            )
        )

    async def interrupt(self) -> None:
        """Host-initiated barge-in: halt local playback immediately and notify the backend."""
        self._cancel_thinking_timer()
        self._cancel_early_filler(for_formal=False)
        self._playback.stop()
        with self._state_lock:
            if not self._running:
                return
            self._interrupted_preserve_ai = True
            user_txt = self._user_text
            ai_txt = self._assistant_text
        self._set_orb("listening", subtitle=ai_txt, user_text=user_txt, tts_done=True, keep_orb=True)
        await self._backend.interrupt()

    async def _uplink_loop(self, mic_source: RealtimeMicSource) -> None:
        try:
            async for chunk in mic_source.frames():
                with self._state_lock:
                    if not self._running or self._stopping:
                        break
                await self.push_mic_audio(chunk)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            err_msg = str(exc) or type(exc).__name__
            logger.warning("Realtime uplink error (%s): %s", self.provider_name, err_msg)
            with self._state_lock:
                self._last_error = err_msg

    # -------------------- Event Consumption Loop --------------------

    async def _consume_events_loop(self) -> None:
        try:
            async for event in self._backend.receive_events():
                await self._handle_event(event)
                if self._on_event is not None:
                    await self._invoke_callback(self._on_event, event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            err_msg = str(exc) or type(exc).__name__
            self._cancel_thinking_timer()
            self._cancel_idle_timer()
            self._cancel_early_filler(for_formal=False)
            self._playback.stop()
            with self._state_lock:
                self._last_error = err_msg
                self._ended_with_error = True
                user_txt = self._user_text
            self._set_orb("error", subtitle=err_msg, user_text=user_txt, tts_done=True, keep_orb=False)
        finally:
            self._cancel_thinking_timer()
            self._cancel_idle_timer()
            self._cancel_early_filler(for_formal=False)
            self._playback.stop()
            with self._state_lock:
                self._running = False
                self._ready = False
                should_return_idle = not self._ended_with_error and self._orb_state != "idle"
                user_txt = self._user_text
                ai_txt = self._assistant_text
            if should_return_idle:
                self._set_orb("idle", subtitle=ai_txt, user_text=user_txt, tts_done=True, keep_orb=False)

    async def _handle_event(self, event: RealtimeEvent) -> None:
        kind = (event.kind or "").strip().lower()
        meta = event.metadata if isinstance(event.metadata, dict) else {}

        with self._state_lock:
            self._events_processed += 1

        if kind == "session_ready":
            self._cancel_thinking_timer()
            self._cancel_early_filler(for_formal=False)
            with self._state_lock:
                already_heard = self._user_speech_seen
                self._ready = True
                self._closing = False
                self._ended_with_error = False
                self._session_id = str(meta.get("session_id") or self._session_id)
                self._user_text = ""
                self._assistant_text = ""
                self._turn_has_user_text = False
                self._turn_has_assistant_text = False
                self._interrupted_preserve_ai = False
                self._audio_chunks_at_turn_start = self._audio_chunks_played
                # PCM can arrive while open_session is still connecting. Do not
                # forget that speech and then mute the socket over it.
            self._set_orb(
                "listening",
                subtitle="",
                user_text="",
                clear_captions=True,
                keep_orb=True,
            )
            if self._config.defer_idle_until_user_audio and not already_heard:
                # Do not treat "session is up, user has not spoken" as a finished turn.
                # Speech (or a transcript) replaces this with idle_timeout_seconds.
                # no_input_timeout_seconds is the ceiling for "nobody spoke"; do not
                # stretch it to idle_timeout_seconds.
                no_input = float(self._config.no_input_timeout_seconds)
                self._arm_idle_timer(
                    no_input if no_input > 0 else float(self._config.idle_timeout_seconds)
                )
            else:
                self._arm_idle_timer(self._config.idle_timeout_seconds)
            if self._config.mute_input_until_mic and not already_heard:
                with self._state_lock:
                    mic_already = self._mic_pcm_seen or self._mic_frames_sent > 0
                if mic_already:
                    # Continuous mic won the race; never latch mute over live PCM.
                    try:
                        await self._set_input_audio_muted(False)
                    except Exception:
                        logger.warning("Realtime input unmute on ready failed", exc_info=True)
                else:
                    await self._set_input_audio_muted(True)
            return

        if kind == "user_transcript":
            text = event.text or ""
            if not text:
                return
            is_final = bool(meta.get("final") or meta.get("finished"))
            ev_type = str(meta.get("event_type") or "")
            is_delta = bool(meta.get("delta") is True or meta.get("append") is True or ev_type.endswith(".delta"))
            is_explicit_partial = is_delta or (meta.get("final") is False) or (meta.get("finished") is False)
            provider = str(meta.get("provider") or self._backend.provider_name)

            self._cancel_idle_timer()
            self._cancel_thinking_timer()

            with self._state_lock:
                self._user_speech_seen = True
                if not self._turn_has_user_text:
                    self._user_text = text
                    self._turn_has_user_text = True
                    if not self._interrupted_preserve_ai:
                        self._assistant_text = ""
                    self._turn_has_assistant_text = False
                elif provider == "doubao_seeduplex":
                    # Seeduplex ASR deltas are cumulative snapshots, not suffixes.
                    self._user_text = text
                elif is_delta:
                    self._user_text = self._user_text + text
                elif provider == "gemini_live" and meta.get("finished") is False and not text.startswith(self._user_text):
                    self._user_text = self._user_text + text
                else:
                    self._user_text = text
                user_txt = self._user_text
                ai_txt = self._assistant_text if self._interrupted_preserve_ai else ""
                preserve_ai = self._interrupted_preserve_ai

            ef_enabled = bool(self._early_feedback_cfg.enabled)
            delay = float(self._config.thinking_delay_seconds)
            enter_thinking_now = (
                ef_enabled
                and delay == 0.0
                and (is_final or (not is_explicit_partial and not preserve_ai))
            )
            if enter_thinking_now:
                self._enter_thinking(stage="waiting_realtime", schedule_filler=True)
            else:
                # Never mirror recognized user text onto the assistant line (subtitle).
                self._set_orb("listening", subtitle=ai_txt, user_text=user_txt, keep_orb=True)
                if delay > 0:
                    self._arm_thinking_timer(delay)
                elif (
                    delay == 0.0
                    and ef_enabled
                    and is_explicit_partial
                    and float(self._config.partial_thinking_delay_seconds) > 0
                ):
                    self._arm_thinking_timer(float(self._config.partial_thinking_delay_seconds))
            return

        if kind in {"user_speech_stopped", "thinking"}:
            self._cancel_idle_timer()
            self._cancel_thinking_timer()
            custom_think = (event.text or "").strip() if kind == "thinking" else ""
            self._enter_thinking(
                stage="waiting_realtime",
                text=custom_think or None,
                schedule_filler=(kind == "user_speech_stopped"),
            )
            return

        if kind == "assistant_text":
            text = event.text or ""
            if not text:
                return
            self._cancel_thinking_timer()
            self._cancel_idle_timer()
            self._cancel_early_filler(for_formal=True)

            ev_type = str(meta.get("event_type") or "")
            is_final_replace = bool(
                meta.get("replace") is True or (meta.get("final") is True and ev_type.endswith(".done"))
            )

            with self._state_lock:
                self._interrupted_preserve_ai = False
                if not self._turn_has_assistant_text or is_final_replace:
                    self._assistant_text = text
                    self._turn_has_assistant_text = True
                else:
                    self._assistant_text = self._assistant_text + text
                user_txt = self._user_text
                ai_txt = self._assistant_text

            self._set_orb("speaking", subtitle=ai_txt, user_text=user_txt, keep_orb=True)
            return

        if kind == "assistant_audio":
            self._cancel_thinking_timer()
            self._cancel_idle_timer()
            self._cancel_early_filler(for_formal=True)
            chunk = event.audio
            if chunk is not None and chunk.data:
                self._playback.play_pcm(chunk)
                with self._state_lock:
                    self._audio_chunks_played += 1
                    self._audio_bytes_played += len(chunk.data)

            with self._state_lock:
                self._interrupted_preserve_ai = False
                need_speaking_orb = self._orb_state != "speaking"
                user_txt = self._user_text
                ai_txt = self._assistant_text
            if need_speaking_orb:
                # Pass assistant text (possibly ""), NEVER user_text, onto subtitle.
                self._set_orb("speaking", subtitle=ai_txt, user_text=user_txt, keep_orb=True)
            return

        if kind == "assistant_audio_done":
            self._playback.flush()
            return

        if kind == "interrupted":
            # Immediate synchronous barge-in stop; keep BOTH green user and white assistant captions visible.
            self._cancel_early_filler(for_formal=False)
            self._playback.stop()
            self._cancel_thinking_timer()
            self._cancel_idle_timer()
            with self._state_lock:
                self._interrupt_count += 1
                self._interrupted_preserve_ai = True
                self._turn_has_user_text = False
                self._turn_has_assistant_text = False
                user_txt = self._user_text
                ai_txt = self._assistant_text
            self._set_orb("listening", subtitle=ai_txt, user_text=user_txt, tts_done=True, keep_orb=True)
            self._arm_idle_timer(self._config.idle_timeout_seconds)
            return

        if kind == "turn_complete":
            self._cancel_thinking_timer()
            self._cancel_early_filler(for_formal=False)
            self._playback.flush()
            with self._state_lock:
                audio_this_turn = self._audio_chunks_played > self._audio_chunks_at_turn_start
                empty_usage_only = (
                    (not self._turn_has_assistant_text)
                    and (not (self._assistant_text or "").strip())
                    and (not audio_this_turn)
                    and (not self._turn_has_user_text)
                )
                user_txt = self._user_text
                ai_txt = self._assistant_text
                if empty_usage_only:
                    # Seeduplex may emit billing-only response.done with no TTS.
                    # Do not mark Agent end / inflate turns_completed — keep listening.
                    logger.info(
                        "Realtime ignored empty response.done (no assistant audio/text); stay listening"
                    )
            if empty_usage_only:
                self._set_orb(
                    "listening",
                    subtitle=ai_txt,
                    user_text=user_txt,
                    tts_done=False,
                    keep_orb=True,
                )
                self._arm_idle_timer(self._config.idle_timeout_seconds)
                return

            with self._state_lock:
                self._turns_completed += 1
                self._turn_has_user_text = False
                self._turn_has_assistant_text = False
                self._interrupted_preserve_ai = False
                self._audio_chunks_at_turn_start = self._audio_chunks_played
                user_txt = self._user_text
                ai_txt = self._assistant_text

            mark_fn = getattr(self._orb, "mark_turn_complete", None)
            if callable(mark_fn):
                try:
                    mark_fn(reason=self._turn_source)
                except Exception:
                    pass

            post_idle = (
                self._config.idle_timeout_seconds
                if self._config.post_turn_idle_seconds is None
                else self._config.post_turn_idle_seconds
            )
            if self._config.return_to_idle_on_turn_complete or post_idle <= 0:
                self._set_orb("idle", subtitle=ai_txt, user_text=user_txt, tts_done=True, keep_orb=False)
            else:
                self._set_orb("listening", subtitle=ai_txt, user_text=user_txt, tts_done=True, keep_orb=True)
                self._arm_idle_timer(post_idle)
            return

        if kind == "tool_call":
            self._cancel_idle_timer()
            tool_call = _parse_tool_call_event(event, default_provider=self._backend.provider_name)
            with self._state_lock:
                self._tool_calls_count += 1
                self._tool_calls.append(
                    {
                        "name": tool_call.name,
                        "call_id": tool_call.call_id,
                        "arguments": tool_call.arguments,
                        "provider": tool_call.provider,
                    }
                )
                handler = self._on_tool_call
                should_think = self._orb_state != "speaking"
            if should_think:
                self._enter_thinking(stage="tool_call")
            if handler is not None:
                await self._invoke_callback(handler, tool_call)
            return

        if kind == "session_closing":
            self._cancel_thinking_timer()
            self._cancel_idle_timer()
            self._cancel_early_filler(for_formal=False)
            self._playback.stop()
            with self._state_lock:
                self._closing = True
                user_txt = self._user_text
                ai_txt = self._assistant_text
            self._set_orb("idle", subtitle=ai_txt, user_text=user_txt, tts_done=True, keep_orb=False)
            return

        if kind == "session_closed":
            self._cancel_thinking_timer()
            self._cancel_idle_timer()
            self._cancel_early_filler(for_formal=False)
            self._playback.stop()
            with self._state_lock:
                self._ready = False
                self._closing = False
                user_txt = self._user_text
                ai_txt = self._assistant_text
            self._set_orb("idle", subtitle=ai_txt, user_text=user_txt, tts_done=True, keep_orb=False)
            return

        if kind == "error":
            self._cancel_thinking_timer()
            self._cancel_idle_timer()
            self._cancel_early_filler(for_formal=False)
            self._playback.stop()
            err_text = (event.text or "realtime session error").strip()
            with self._state_lock:
                self._last_error = err_text
                self._ended_with_error = True
                user_txt = self._user_text
            self._set_orb("error", subtitle=err_text, user_text=user_txt, tts_done=True, keep_orb=False)
            return

        if kind == "user_audio_received":
            self._arm_idle_timer(self._config.idle_timeout_seconds)
            return

    # -------------------- Helpers & Timers --------------------

    def _set_orb(
        self,
        state_name: str,
        *,
        subtitle: str | None = None,
        user_text: str | None = None,
        clear_captions: bool = False,
        audio_url: str | None = None,
        tts_duration_ms: int | None = None,
        tts_done: bool = False,
        keep_orb: bool | None = None,
        thinking_text: str | None = None,
        thinking_stage: str | None = None,
        thinking_detail: str | None = None,
    ) -> dict[str, Any]:
        with self._state_lock:
            self._orb_state = state_name
        return self._orb.set_preview_orb_state(
            state_name,
            subtitle=subtitle,
            user_text=user_text,
            clear_captions=clear_captions,
            turn_source=self._turn_source,
            audio_url=audio_url,
            tts_duration_ms=tts_duration_ms,
            tts_done=tts_done,
            keep_orb=keep_orb,
            thinking_text=thinking_text,
            thinking_stage=thinking_stage,
            thinking_detail=thinking_detail,
        )

    def _get_filler_cache(self) -> FillerAudioCache:
        with self._state_lock:
            if self._filler_cache is None:
                out_dir = (
                    f"{self._tts_config.output_dir}/early_filler"
                    if self._tts_config is not None and self._tts_config.output_dir
                    else "audio_cache/early_filler"
                )
                self._filler_cache = FillerAudioCache(cache_dir=out_dir)
            return self._filler_cache

    def _play_filler_clip_on_sink(self, clip: FillerAudioClip) -> bool:
        play_url_fn = getattr(self._playback, "play_wav_url", None)
        if callable(play_url_fn) and clip.audio_url:
            return bool(play_url_fn(clip.audio_url, clip.duration_ms))
        if clip.wav_path is None or not clip.wav_path.is_file():
            return False
        parsed = read_wav_pcm16(clip.wav_path)
        if parsed is None:
            return False
        pcm, rate, channels, _dur_ms = parsed
        self._playback.play_pcm(
            RealtimeAudioChunk(
                data=pcm,
                sample_rate_hz=rate,
                channels=channels,
                codec="pcm16",
            )
        )
        self._playback.flush()
        return True

    def _cancel_early_filler(self, *, for_formal: bool) -> bool:
        with self._state_lock:
            gen = self._active_early_turn_gen
            self._active_early_turn_gen = 0
        if for_formal:
            return self._early_feedback.cancel_for_formal_audio(gen or None)
        return self._early_feedback.cancel(gen or None)

    def _enter_thinking(
        self,
        *,
        stage: str = "waiting_realtime",
        text: str | None = None,
        schedule_filler: bool = False,
    ) -> None:
        with self._state_lock:
            if not self._running or self._stopping or self._orb_state == "speaking":
                return
            self._interrupted_preserve_ai = False
            self._turn_has_assistant_text = False
            user_txt = self._user_text
            already_has_filler = self._active_early_turn_gen > 0 and self._early_feedback.is_generation_active(
                self._active_early_turn_gen
            )
        think_copy = (text or self._config.thinking_text or "思考中…").strip() or "思考中…"
        self._set_orb(
            "thinking",
            subtitle=think_copy,
            user_text=user_txt,
            keep_orb=True,
            thinking_text=think_copy,
            thinking_stage=stage,
            thinking_detail=think_copy,
        )
        if (
            schedule_filler
            and not already_has_filler
            and self._early_feedback_cfg.enabled
            and self._early_feedback_cfg.realtime_speak_filler
            and user_txt.strip()
        ):
            turn = self._early_feedback.begin_turn(
                user_txt,
                stage=stage,
                thinking_label=think_copy,
            )
            with self._state_lock:
                self._active_early_turn_gen = turn.generation
            cache = self._get_filler_cache()
            tts_cfg = self._tts_config
            self._early_feedback.schedule_filler(
                turn,
                synth_fn=lambda phrase: cache.get_or_synthesize(phrase, tts_config=tts_cfg),
                play_fn=self._play_filler_clip_on_sink,
                stop_fn=self._playback.stop,
                speak_enabled=True,
            )

    def _arm_thinking_timer(self, delay_seconds: float | None = None) -> None:
        self._cancel_thinking_timer()
        delay = float(self._config.thinking_delay_seconds if delay_seconds is None else delay_seconds)
        if delay <= 0:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._thinking_timer = loop.call_later(delay, self._on_thinking_timeout)

    def _on_thinking_timeout(self) -> None:
        self._thinking_timer = None
        self._enter_thinking(stage="waiting_realtime", schedule_filler=True)

    def _cancel_thinking_timer(self) -> None:
        handle = self._thinking_timer
        self._thinking_timer = None
        if handle is not None:
            handle.cancel()


    async def _maybe_commit_after_silence(self, *, speech: bool) -> None:
        """Force Seeduplex endpoint detection after speech followed by short quiet."""
        if speech:
            return
        with self._state_lock:
            waiting = self._awaiting_endpoint_commit and not self._endpoint_commit_sent_for_utt
            last_speech = self._last_speech_mono
            heard = self._user_speech_seen
        if not waiting or not heard or last_speech <= 0:
            return
        # ~750ms of sub-threshold frames after a syllable.
        if (time.monotonic() - last_speech) < 0.75:
            return
        with self._state_lock:
            if self._endpoint_commit_sent_for_utt or not self._awaiting_endpoint_commit:
                return
            self._endpoint_commit_sent_for_utt = True
            self._awaiting_endpoint_commit = False
        try:
            ok = await self.commit_input_audio()
            logger.info('Realtime local endpoint commit after silence ok=%s', ok)
        except Exception:
            logger.warning('Realtime local endpoint commit failed', exc_info=True)
            with self._state_lock:
                self._endpoint_commit_sent_for_utt = False
                self._awaiting_endpoint_commit = True

    async def commit_input_audio(self) -> bool:
        """Ask the backend to force end-of-speech if it supports commit."""
        fn = getattr(self._backend, "commit_input_audio", None)
        if not callable(fn):
            return False
        await fn()
        with self._state_lock:
            self._commit_sent = True
        return True

    async def _set_input_audio_muted(self, muted: bool) -> None:
        fn = getattr(self._backend, "set_input_audio_muted", None)
        if not callable(fn):
            return
        await fn(bool(muted))
        with self._state_lock:
            self._input_muted = bool(muted)

    async def _downlink_watch_loop(self) -> None:
        """Leave the call alone until a real event arrives.

        An empty ``input_audio_buffer.commit`` used to end a silent turn before
        the continuous mic was open. Hangup stays on ``close_on_idle_timeout``
        after a real pause. Official ASR text is not a substitute for that mic.
        """
        try:
            while True:
                await asyncio.sleep(0.5)
                with self._state_lock:
                    if not self._running or self._stopping:
                        return
                    events = self._events_processed
                    user_text = self._user_text
                if events > 1 or user_text.strip():
                    return
        except asyncio.CancelledError:
            raise

    def _arm_idle_timer(self, timeout_seconds: float) -> None:
        self._cancel_idle_timer()
        delay = float(timeout_seconds)
        if delay <= 0:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._idle_timer = loop.call_later(delay, self._on_idle_timeout)

    def _on_idle_timeout(self) -> None:
        self._idle_timer = None
        with self._state_lock:
            if not self._running or self._stopping:
                return
            if self._orb_state in {"speaking", "thinking"}:
                return
            user_txt = self._user_text
            ai_txt = self._assistant_text
        self._set_orb("idle", subtitle=ai_txt, user_text=user_txt, tts_done=True, keep_orb=False)
        if self._config.close_on_idle_timeout:
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self.stop(), name=f"realtime-idle-close-{self.provider_name}")
            except RuntimeError:
                pass

    def _cancel_idle_timer(self) -> None:
        handle = self._idle_timer
        self._idle_timer = None
        if handle is not None:
            handle.cancel()

    async def _invoke_callback(self, callback: Callable[[Any], Any], payload: Any) -> None:
        try:
            result = callback(payload)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            logger.warning("Realtime callback error (%s): %s", self.provider_name, exc)
