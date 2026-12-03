"""Wake-word and nearby-arbitration monitoring interfaces."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Protocol

from lx04_onebot.models import WakeEvent


class WakeSignalParser(Protocol):
    """Parse a raw log or IPC line into a normalized WakeEvent if relevant."""

    def parse_line(self, line: str, device_id: str) -> WakeEvent | None: ...


class WakeArbitrationMonitor(ABC):
    """Observes stock XiaoAI wake and nearby-arbitration outcomes without custom wake-word DSP."""

    @abstractmethod
    def stream_events(self) -> AsyncIterator[WakeEvent]:
        """Yield normalized WakeEvent objects as the stock system emits them."""
        raise NotImplementedError

    @abstractmethod
    async def close(self) -> None:
        """Release any underlying file handles or device streams."""
        raise NotImplementedError
