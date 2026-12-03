"""Tests verifying honest pre-hardware stubs and reserved bridge placeholders."""

from __future__ import annotations

import asyncio

import pytest

from lx04_onebot.asr import Lx04AsrLogcatExtractorStub, Lx04AsrLogcatParser
from lx04_onebot.bridge import (
    BridgeRequest,
    DailyManagementBridgeStub,
    should_route_to_bridge,
)
from lx04_onebot.config import DailyManagementBridgeConfig, LogcatPatternConfig
from lx04_onebot.models import DeviceEventType
from lx04_onebot.wake import Lx04WakeLogcatMonitorStub, Lx04WakeLogcatParser


def test_wake_logcat_parser_matches_unverified_public_clues() -> None:
    parser = Lx04WakeLogcatParser(LogcatPatternConfig())
    assert parser.VERIFIED_ON_HARDWARE is False

    ev_heard = parser.parse_line("12-03 18:00:00.001 D VPM: from(0)=VPM wakeup", "lx04-desk-01")
    assert ev_heard is not None
    assert ev_heard.event_type == DeviceEventType.WAKE_HEARD
    assert ev_heard.metadata["verified_on_hardware"] is False

    ev_won = parser.parse_line(
        "12-03 18:00:00.120 I Speech: from(1)=MDSPPECH status=WAKEUP_NORMAL",
        "lx04-desk-01",
    )
    assert ev_won is not None
    assert ev_won.event_type == DeviceEventType.ARBITRATION_WON

    ev_tts_card = parser.parse_line("12-03 18:00:01.000 I Card: TtsCard created", "lx04-desk-01")
    assert ev_tts_card is not None
    assert ev_tts_card.event_type == DeviceEventType.TTS_CARD_OBSERVED


def test_asr_logcat_parser_is_unconfigured_by_default_and_works_when_calibrated() -> None:
    default_parser = Lx04AsrLogcatParser("")
    assert default_parser.is_configured is False
    assert default_parser.parse_line("any log line", "lx04-desk-01") is None

    calibrated = Lx04AsrLogcatParser(r"FINAL_ASR:\s*(?P<text>.+)$")
    assert calibrated.is_configured is True
    transcript = calibrated.parse_line("12-03 18:00:02.000 I ASR: FINAL_ASR: 打开台灯", "lx04-desk-01")
    assert transcript is not None
    assert transcript.text == "打开台灯"
    assert transcript.metadata["verified_on_hardware"] is False


def test_hardware_stubs_refuse_live_streaming_before_real_device_verification() -> None:
    async def _run() -> None:
        wake_stub = Lx04WakeLogcatMonitorStub("lx04-desk-01", LogcatPatternConfig())
        with pytest.raises(NotImplementedError):
            async for _ in wake_stub.stream_events():
                pass

        asr_stub = Lx04AsrLogcatExtractorStub("lx04-desk-01", LogcatPatternConfig())
        with pytest.raises(NotImplementedError):
            async for _ in asr_stub.stream_transcripts():
                pass

    asyncio.run(_run())


def test_daily_management_bridge_stub_is_explicitly_unimplemented() -> None:
    async def _run() -> None:
        cfg = DailyManagementBridgeConfig()
        stub = DailyManagementBridgeStub(cfg)
        assert stub.is_connected is False
        assert should_route_to_bridge("日程：明天上午开会", cfg.route_prefixes) is True
        assert should_route_to_bridge("给我讲个冷笑话", cfg.route_prefixes) is False

        health = await stub.health_check()
        assert health.connected is False
        assert health.implemented is False

        with pytest.raises(NotImplementedError):
            await stub.forward(BridgeRequest(text="日程：测试", device_id="lx04-desk-01", user_id=1))

    asyncio.run(_run())
