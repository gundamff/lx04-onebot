"""Pluggable Text-to-Speech (TTS) provider interface."""

from __future__ import annotations

from abc import ABC, abstractmethod

from lx04_onebot.models import TTSResult


class TTSProvider(ABC):
    """Synthesizes and plays reply text (supports on-device, host-local, or LAN TTS backends)."""

    # Providers that produce disk WAV files without direct local speaker playback
    # can safely participate in parallel sentence-segmented synthesis + WAV concat.
    supports_segmented_wav: bool = True

    @abstractmethod
    async def speak(self, text: str) -> TTSResult | None:
        """Speak and/or synthesize the given plain text reply to a playable audio file."""
        raise NotImplementedError

    @abstractmethod
    async def stop(self) -> None:
        """Best-effort interruption of current playback (turn-based basic barge-in)."""
        raise NotImplementedError
