"""Pluggable Text-to-Speech (TTS) provider interface."""

from __future__ import annotations

from abc import ABC, abstractmethod

from lx04_onebot.models import TTSResult


class TTSProvider(ABC):
    """Synthesizes and plays reply text (supports on-device, host-local, or LAN TTS backends)."""

    @abstractmethod
    async def speak(self, text: str) -> TTSResult | None:
        """Speak and/or synthesize the given plain text reply to a playable audio file."""
        raise NotImplementedError

    @abstractmethod
    async def stop(self) -> None:
        """Best-effort interruption of current playback (turn-based basic barge-in)."""
        raise NotImplementedError
