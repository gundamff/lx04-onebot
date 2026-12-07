"""Abstract interfaces for Conversation Mode 3 (Bidirectional Realtime Voice / Bidirectional TTS)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from lx04_onebot.config import RealtimeVoiceConfig


@dataclass(frozen=True)
class RealtimeAudioChunk:
    """Raw PCM/Opus audio frame exchanged with a realtime voice backend."""

    data: bytes
    sample_rate_hz: int = 16000
    channels: int = 1
    codec: str = "pcm16"


@dataclass(frozen=True)
class RealtimeEvent:
    """Normalized event emitted by a realtime voice session."""

    kind: str  # e.g. "session_ready" | "user_transcript" | "assistant_text" | "assistant_audio" | "interrupted" | "turn_complete" | "tool_call"
    text: str = ""
    audio: RealtimeAudioChunk | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RealtimeToolCall:
    """Normalized vendor tool/function call notification (callback hook only)."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    raw_arguments: str = ""
    call_id: str = ""
    provider: str = ""
    raw_event: RealtimeEvent | None = None


@dataclass(frozen=True)
class RealtimeSessionInfo:
    """Diagnostic metadata describing a realtime backend adapter."""

    provider: str
    endpoint_url: str
    implemented: bool
    connected: bool
    has_api_key: bool
    handoff_after_xiaoai_wake: bool
    detail: str


class RealtimeVoiceBackend(ABC):
    """Provider-agnostic contract for Mode 3 bidirectional realtime voice sessions.

    Unlike Mode 2 (OneBot turn-based Q&A), audio/conversation in Mode 3 does NOT
    traverse OneBot. Implementations can target OpenAI Realtime, Gemini Live,
    Doubao Seeduplex, Hermes, or custom realtime endpoints.
    """

    @property
    @abstractmethod
    def provider_name(self) -> str:
        raise NotImplementedError

    @abstractmethod
    async def describe(self) -> RealtimeSessionInfo:
        """Report current configuration, readiness, and connectivity status."""
        raise NotImplementedError

    @abstractmethod
    async def open_session(self) -> None:
        """Open a bidirectional voice session after wake handoff."""
        raise NotImplementedError

    @abstractmethod
    async def send_audio(self, chunk: RealtimeAudioChunk) -> None:
        """Stream microphone audio frames to the realtime backend."""
        raise NotImplementedError

    @abstractmethod
    async def interrupt(self) -> None:
        """Signal full-duplex barge-in interruption to the realtime backend."""
        raise NotImplementedError

    @abstractmethod
    def receive_events(self) -> AsyncIterator[RealtimeEvent]:
        """Yield transcript, status, and synthesized audio frames from the backend."""
        raise NotImplementedError

    @abstractmethod
    async def close_session(self) -> None:
        """Close the realtime session and release audio handles."""
        raise NotImplementedError


class RealtimeVoiceBackendStub(RealtimeVoiceBackend):
    """Honest v1 placeholder for Mode 3 realtime providers before platform adapters land."""

    IMPLEMENTED: bool = False

    def __init__(self, config: RealtimeVoiceConfig) -> None:
        self._config = config

    @property
    def provider_name(self) -> str:
        return self._config.provider

    async def describe(self) -> RealtimeSessionInfo:
        return RealtimeSessionInfo(
            provider=self._config.provider,
            endpoint_url=self._config.endpoint_url,
            implemented=False,
            connected=False,
            has_api_key=bool(self._config.resolve_api_key()),
            handoff_after_xiaoai_wake=self._config.handoff_after_xiaoai_wake,
            detail=(
                f"Mode 3 realtime voice interface for provider={self._config.provider!r} is reserved "
                "(conversation bypasses OneBot). Platform streaming adapter is planned for subsequent iterations."
            ),
        )

    async def open_session(self) -> None:
        raise NotImplementedError(
            f"Realtime voice backend {self._config.provider!r} is not implemented yet in v1. "
            "Configuration and interface contracts are ready for OpenAI Realtime / Gemini Live / "
            "Doubao Seeduplex / Hermes integration."
        )

    async def send_audio(self, chunk: RealtimeAudioChunk) -> None:
        raise NotImplementedError("Realtime audio streaming is not implemented yet in v1.")

    async def interrupt(self) -> None:
        return None

    async def receive_events(self) -> AsyncIterator[RealtimeEvent]:
        raise NotImplementedError("Realtime event streaming is not implemented yet in v1.")
        yield  # pragma: no cover

    async def close_session(self) -> None:
        return None


def create_realtime_backend(config: RealtimeVoiceConfig) -> RealtimeVoiceBackend:
    """Factory returning the configured Mode 3 realtime voice backend."""
    provider = (config.provider or "").strip().lower()
    if provider == "local_loopback":
        from lx04_onebot.realtime.local_loopback import LocalLoopbackRealtimeBackend

        return LocalLoopbackRealtimeBackend(config)
    if provider == "gemini_live":
        from lx04_onebot.realtime.gemini_live import GeminiLiveRealtimeBackend

        return GeminiLiveRealtimeBackend(config)
    if provider == "doubao_seeduplex":
        from lx04_onebot.realtime.doubao_seeduplex import DoubaoSeeduplexRealtimeBackend

        return DoubaoSeeduplexRealtimeBackend(config)
    return RealtimeVoiceBackendStub(config)
