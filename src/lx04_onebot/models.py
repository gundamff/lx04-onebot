"""Core domain models and state definitions for lx04-onebot."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def utc_now() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class ConversationMode(str, Enum):
    """Legacy derived mode (backend × dialogue). Prefer four axes in settings UI."""

    STOCK_XIAOAI = "stock_xiaoai"
    ONEBOT = "onebot"  # turn pipeline + onebot backend
    REALTIME_VOICE = "realtime_voice"  # realtime pipeline + realtime_adapter


class WakeSource(str, Enum):
    """Wake axis: native XiaoAI vs custom KWS."""

    NATIVE_XIAOAI = "native_xiaoai"
    CUSTOM_KWS = "custom_kws"


class DialoguePipeline(str, Enum):
    """Dialogue axis: turn-based vs realtime full-duplex."""

    TURN = "turn"
    REALTIME = "realtime"


class BackendKind(str, Enum):
    """Backend axis: stock passthrough, OneBot plugins, or realtime adapter."""

    STOCK = "stock"
    ONEBOT = "onebot"
    REALTIME_ADAPTER = "realtime_adapter"


class ProactiveMode(str, Enum):
    """Proactive-dialogue axis (may start without user wake)."""

    TURN = "turn"
    REALTIME = "realtime"


class PipelineState(str, Enum):
    """Turn-based Q&A pipeline states."""

    IDLE = "idle"
    WAKE_HEARD = "wake_heard"
    ARBITRATION_WON = "arbitration_won"
    WAITING_AGENT = "waiting_agent"
    SPEAKING = "speaking"


class OrbDisplayState(str, Enum):
    """Visual state rendered by the on-device and browser-preview emotion orb."""

    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    ERROR = "error"


def pipeline_to_orb_state(state: PipelineState) -> OrbDisplayState:
    """Map internal pipeline state to user-facing emotion orb state."""
    if state in {PipelineState.WAKE_HEARD, PipelineState.ARBITRATION_WON}:
        return OrbDisplayState.LISTENING
    if state == PipelineState.WAITING_AGENT:
        return OrbDisplayState.THINKING
    if state == PipelineState.SPEAKING:
        return OrbDisplayState.SPEAKING
    return OrbDisplayState.IDLE


class DeviceEventType(str, Enum):
    """Normalized device-side events emitted by wake/arbitration and ASR sources."""

    WAKE_HEARD = "wake_heard"
    ARBITRATION_WON = "arbitration_won"
    ARBITRATION_LOST = "arbitration_lost"
    TTS_CARD_OBSERVED = "tts_card_observed"
    ASR_FINAL = "asr_final"


@dataclass(frozen=True)
class WakeEvent:
    """Wake or nearby-arbitration signal from the speaker."""

    event_type: DeviceEventType
    device_id: str
    timestamp: datetime = field(default_factory=utc_now)
    raw_line: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AsrTranscript:
    """Final recognized utterance text extracted from stock ASR."""

    text: str
    device_id: str
    is_final: bool = True
    timestamp: datetime = field(default_factory=utc_now)
    raw_line: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DeviceEvent:
    """Unified event wrapper consumed by TurnBasedPipeline."""

    event_type: DeviceEventType
    device_id: str
    text: str = ""
    timestamp: datetime = field(default_factory=utc_now)
    raw_line: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_wake(cls, wake: WakeEvent) -> DeviceEvent:
        return cls(
            event_type=wake.event_type,
            device_id=wake.device_id,
            timestamp=wake.timestamp,
            raw_line=wake.raw_line,
            metadata=dict(wake.metadata),
        )

    @classmethod
    def from_asr(cls, transcript: AsrTranscript) -> DeviceEvent:
        return cls(
            event_type=DeviceEventType.ASR_FINAL,
            device_id=transcript.device_id,
            text=transcript.text,
            timestamp=transcript.timestamp,
            raw_line=transcript.raw_line,
            metadata=dict(transcript.metadata),
        )


@dataclass(frozen=True)
class AgentReply:
    """Text reply returned by a OneBot agent (e.g. AstrBot) or future bridge."""

    text: str
    source: str = "onebot"
    message_id: str | None = None
    timestamp: datetime = field(default_factory=utc_now)
    metadata: dict[str, Any] = field(default_factory=dict)
    turn_complete: bool = True


@dataclass(frozen=True)
class TTSSegment:
    """One sentence-sized TTS audio segment (Path B may concat these for STREAM_ALARM)."""

    text: str
    audio_path: str | None = None
    mime_type: str = "audio/wav"
    duration_ms: int = 0


@dataclass(frozen=True)
class TTSResult:
    """Outcome of a TTS synthesis / playback request."""

    text: str
    provider: str
    audio_path: str | None = None
    mime_type: str = "audio/wav"
    played_locally: bool = False
    fallback_used: bool = False
    detail: str = ""
    segments: tuple[TTSSegment, ...] = ()
    first_segment_ms: int = 0
    total_synth_ms: int = 0
    concat_used: bool = False


@dataclass(frozen=True)
class TurnRecord:
    """Completed turn summary produced by the turn-based pipeline."""

    user_text: str
    reply_text: str
    reply_source: str
    spoken: bool
    started_at: datetime
    finished_at: datetime = field(default_factory=utc_now)
    audio_path: str | None = None
    tts_provider: str = ""
    tts_detail: str = ""
    tts_segments: tuple[TTSSegment, ...] = ()
    tts_first_segment_ms: int = 0
    tts_total_synth_ms: int = 0
    tts_concat_used: bool = False
    turn_complete: bool = True
