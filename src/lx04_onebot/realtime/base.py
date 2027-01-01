"""Abstract interfaces for Conversation Mode 3 (Bidirectional Realtime Voice / Bidirectional TTS)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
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
class RealtimeSessionOptions:
    """Provider-agnostic session initialization options derived from RealtimeVoiceConfig.

    Each realtime provider adapter projects these neutral fields into its own wire
    protocol without hardcoding vendor field names in shared config:
    - Doubao Seeduplex -> ``session.create`` / ``session.instructions``
    - Gemini Live      -> ``setup.systemInstruction`` (reserved mapping)
    - OpenAI Realtime  -> ``session.update`` / ``session.instructions`` (future)
    """

    system_prompt: str = ""
    model: str = ""
    voice: str = ""

    @classmethod
    def from_config(cls, config: RealtimeVoiceConfig) -> RealtimeSessionOptions:
        return cls(
            system_prompt=config.resolve_system_prompt(),
            model=(config.model or "").strip(),
            voice=(config.voice or "").strip(),
        )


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

    @property
    def session_options(self) -> RealtimeSessionOptions:
        """Provider-agnostic session options (including system_prompt) for this backend."""
        cfg = getattr(self, "_config", None)
        if isinstance(cfg, RealtimeVoiceConfig):
            return RealtimeSessionOptions.from_config(cfg)
        return RealtimeSessionOptions()

    def build_system_prompt_payload(self) -> dict[str, Any]:
        """Map neutral ``session_options.system_prompt`` into a provider-specific wire fragment.

        Concrete adapters override this hook to emit their own protocol field (for example,
        Doubao Seeduplex emits ``{"instructions": ...}`` and Gemini Live emits
        ``{"systemInstruction": {"parts": [{"text": ...}]}}``). Returns ``{}`` when no
        prompt is configured or when a provider has not implemented wire mapping yet.
        """
        return {}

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


def create_realtime_backend(
    config: RealtimeVoiceConfig, *, secrets_file: Path | None = None
) -> RealtimeVoiceBackend:
    """Factory returning the configured Mode 3 realtime voice backend."""
    provider = (config.provider or "").strip().lower()
    if provider == "local_loopback":
        from lx04_onebot.realtime.local_loopback import LocalLoopbackRealtimeBackend

        return LocalLoopbackRealtimeBackend(config)
    if provider == "gemini_live":
        from lx04_onebot.realtime.gemini_live import GeminiLiveRealtimeBackend

        return GeminiLiveRealtimeBackend(config, secrets_file=secrets_file)
    if provider == "doubao_seeduplex":
        from lx04_onebot.realtime.doubao_seeduplex import DoubaoSeeduplexRealtimeBackend

        return DoubaoSeeduplexRealtimeBackend(config, secrets_file=secrets_file)
    return RealtimeVoiceBackendStub(config)
