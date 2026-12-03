"""Tests for the turn-based Q&A pipeline state machine."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from lx04_onebot.config import OneBotConfig, PipelineConfig
from lx04_onebot.models import DeviceEvent, DeviceEventType, PipelineState
from lx04_onebot.onebot import MockOneBotClient
from lx04_onebot.pipeline import TurnBasedPipeline
from lx04_onebot.tts import ConsoleStubTTS


def test_ignores_asr_when_only_wake_heard_without_arbitration_win() -> None:
    async def _run() -> None:
        gateway = MockOneBotClient()
        tts = ConsoleStubTTS(echo_stdout=False)
        pipeline = TurnBasedPipeline(
            pipeline_config=PipelineConfig(),
            onebot_config=OneBotConfig(),
            gateway=gateway,
            tts=tts,
        )
        await gateway.start()
        try:
            t0 = datetime(2026, 12, 3, 10, 0, 0, tzinfo=timezone.utc)
            await pipeline.handle_event(
                DeviceEvent(DeviceEventType.WAKE_HEARD, "lx04-desk-01", timestamp=t0)
            )
            assert pipeline.state == PipelineState.WAKE_HEARD

            rec = await pipeline.handle_event(
                DeviceEvent(
                    DeviceEventType.ASR_FINAL,
                    "lx04-desk-01",
                    text="不应该抢答",
                    timestamp=t0 + timedelta(seconds=1),
                )
            )
            assert rec is None
            assert gateway.sent_transcripts == []
            assert tts.spoken_texts == []
        finally:
            await gateway.stop()

    asyncio.run(_run())


def test_full_turn_and_dedup_window() -> None:
    async def _run() -> None:
        gateway = MockOneBotClient(responder=lambda text: f"回答：{text}")
        tts = ConsoleStubTTS(echo_stdout=False)
        pipeline = TurnBasedPipeline(
            pipeline_config=PipelineConfig(asr_dedup_window_seconds=3.0),
            onebot_config=OneBotConfig(),
            gateway=gateway,
            tts=tts,
        )
        await gateway.start()
        try:
            t0 = datetime(2026, 12, 3, 10, 0, 0, tzinfo=timezone.utc)
            await pipeline.handle_event(
                DeviceEvent(DeviceEventType.WAKE_HEARD, "lx04-desk-01", timestamp=t0)
            )
            await pipeline.handle_event(
                DeviceEvent(
                    DeviceEventType.ARBITRATION_WON,
                    "lx04-desk-01",
                    timestamp=t0 + timedelta(milliseconds=200),
                )
            )
            assert pipeline.state == PipelineState.ARBITRATION_WON

            rec1 = await pipeline.handle_event(
                DeviceEvent(
                    DeviceEventType.ASR_FINAL,
                    "lx04-desk-01",
                    text="今天吃什么",
                    timestamp=t0 + timedelta(seconds=1),
                )
            )
            assert rec1 is not None
            assert rec1.user_text == "今天吃什么"
            assert rec1.reply_text == "回答：今天吃什么"
            assert rec1.spoken is True
            assert pipeline.state == PipelineState.IDLE
            assert tts.spoken_texts == ["回答：今天吃什么"]

            # Identical ASR inside dedup window should be skipped
            await pipeline.handle_event(
                DeviceEvent(
                    DeviceEventType.ARBITRATION_WON,
                    "lx04-desk-01",
                    timestamp=t0 + timedelta(seconds=2),
                )
            )
            rec2 = await pipeline.handle_event(
                DeviceEvent(
                    DeviceEventType.ASR_FINAL,
                    "lx04-desk-01",
                    text="今天吃什么",
                    timestamp=t0 + timedelta(seconds=2.5),
                )
            )
            assert rec2 is None
            assert len(gateway.sent_transcripts) == 1
        finally:
            await gateway.stop()

    asyncio.run(_run())


def test_drops_asr_after_arbitration_timeout() -> None:
    async def _run() -> None:
        gateway = MockOneBotClient()
        tts = ConsoleStubTTS(echo_stdout=False)
        pipeline = TurnBasedPipeline(
            pipeline_config=PipelineConfig(asr_timeout_seconds=5.0),
            onebot_config=OneBotConfig(),
            gateway=gateway,
            tts=tts,
        )
        await gateway.start()
        try:
            t0 = datetime(2026, 12, 3, 10, 0, 0, tzinfo=timezone.utc)
            await pipeline.handle_event(
                DeviceEvent(DeviceEventType.ARBITRATION_WON, "lx04-desk-01", timestamp=t0)
            )
            rec = await pipeline.handle_event(
                DeviceEvent(
                    DeviceEventType.ASR_FINAL,
                    "lx04-desk-01",
                    text="超时后的文本",
                    timestamp=t0 + timedelta(seconds=6),
                )
            )
            assert rec is None
            assert pipeline.state == PipelineState.IDLE
            assert gateway.sent_transcripts == []
        finally:
            await gateway.stop()

    asyncio.run(_run())
