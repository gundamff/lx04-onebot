"""Offline Mock OneBot gateway for pre-hardware and unit testing."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from lx04_onebot.models import AgentReply, AsrTranscript
from lx04_onebot.onebot.base import AgentGateway


class MockOneBotClient(AgentGateway):
    """Simulates a OneBot v11 agent reply locally without network or AstrBot."""

    def __init__(
        self,
        responder: Callable[[str], str] | None = None,
        delay_seconds: float = 0.0,
    ) -> None:
        self._responder = responder or (lambda text: f"[Mock OneBot 回复] 已收到：{text}")
        self._delay_seconds = delay_seconds
        self._started = False
        self.sent_transcripts: list[AsrTranscript] = []

    async def start(self) -> None:
        self._started = True

    async def stop(self) -> None:
        self._started = False

    async def ask(self, transcript: AsrTranscript, timeout_seconds: float) -> AgentReply:
        if not self._started:
            raise RuntimeError("MockOneBotClient must be started before calling ask().")
        self.sent_transcripts.append(transcript)
        if self._delay_seconds > 0:
            await asyncio.wait_for(asyncio.sleep(self._delay_seconds), timeout=timeout_seconds)
        return AgentReply(
            text=self._responder(transcript.text),
            source="onebot-mock",
            message_id=f"mock-{len(self.sent_transcripts)}",
        )
