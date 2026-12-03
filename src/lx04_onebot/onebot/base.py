"""Abstract gateway interface for OneBot-compatible AI agents."""

from __future__ import annotations

from abc import ABC, abstractmethod

from lx04_onebot.models import AgentReply, AsrTranscript


class AgentGateway(ABC):
    """Turn-based text gateway bridging recognized utterances to a OneBot agent."""

    @abstractmethod
    async def start(self) -> None:
        """Establish connection or initialize gateway resources."""
        raise NotImplementedError

    @abstractmethod
    async def stop(self) -> None:
        """Close connections and cancel background tasks."""
        raise NotImplementedError

    @abstractmethod
    async def ask(self, transcript: AsrTranscript, timeout_seconds: float) -> AgentReply:
        """Send a recognized user utterance and wait for a text reply."""
        raise NotImplementedError
