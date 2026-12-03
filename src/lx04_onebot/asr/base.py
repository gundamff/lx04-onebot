"""Stock ASR text extraction interfaces."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Protocol

from lx04_onebot.models import AsrTranscript


class AsrLineParser(Protocol):
    """Parse a raw device log/IPC line into a final AsrTranscript if present."""

    def parse_line(self, line: str, device_id: str) -> AsrTranscript | None: ...


class AsrExtractor(ABC):
    """Extracts recognized speech text from the stock XiaoAI ASR pipeline without grabbing the mic."""

    @abstractmethod
    def stream_transcripts(self) -> AsyncIterator[AsrTranscript]:
        """Yield final ASR transcripts produced by the stock system."""
        raise NotImplementedError

    @abstractmethod
    async def close(self) -> None:
        """Release any underlying device resources."""
        raise NotImplementedError
