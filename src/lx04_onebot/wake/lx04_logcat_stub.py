"""PLACEHOLDER / UNVERIFIED ON REAL LX04 (SP5.5) HARDWARE.

Main device-side wake/arbitration bypass path plans to reuse & adapt
`Goldloli/xiaoai-deepseek-lx04` (Apache 2.0): keeping stock "小爱同学" wake-word
and reading wake/ASR signals via logcat bypass without custom wake-word DSP.

CRITICAL WARNING:
Goldloli's logcat bypass was ONLY verified on stock firmware `2.42.118`.
After flashing the recommended community mod `SP5.5` ("2.99.99 dev"), log paths,
tags, and arbitration fields MAY DIFFER and MUST be verified on real hardware!

These regexes are configurable placeholders and MUST be calibrated against real
LX04 SP5.5 logcat dumps after the physical device arrives.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator

from lx04_onebot.config import LogcatPatternConfig
from lx04_onebot.models import DeviceEventType, WakeEvent
from lx04_onebot.wake.base import WakeArbitrationMonitor


class Lx04WakeLogcatParser:
    """Line-level parser for wake/arbitration logcat leads (unverified placeholder)."""

    VERIFIED_ON_HARDWARE: bool = False

    def __init__(self, patterns: LogcatPatternConfig) -> None:
        self._wake_heard_re = (
            re.compile(patterns.wake_heard_regex) if patterns.wake_heard_regex else None
        )
        self._arbitration_won_re = (
            re.compile(patterns.arbitration_won_regex) if patterns.arbitration_won_regex else None
        )
        self._tts_card_re = (
            re.compile(patterns.tts_card_regex) if patterns.tts_card_regex else None
        )

    def parse_line(self, line: str, device_id: str) -> WakeEvent | None:
        """Classify a single logcat line according to configured (unverified) patterns."""
        stripped = line.strip()
        if not stripped:
            return None

        # Check arbitration-won before generic wake-heard because arbitration is more specific.
        if self._arbitration_won_re and self._arbitration_won_re.search(stripped):
            return WakeEvent(
                event_type=DeviceEventType.ARBITRATION_WON,
                device_id=device_id,
                raw_line=stripped,
                metadata={"verified_on_hardware": False, "matched_rule": "arbitration_won_regex"},
            )

        if self._tts_card_re and self._tts_card_re.search(stripped):
            return WakeEvent(
                event_type=DeviceEventType.TTS_CARD_OBSERVED,
                device_id=device_id,
                raw_line=stripped,
                metadata={"verified_on_hardware": False, "matched_rule": "tts_card_regex"},
            )

        if self._wake_heard_re and self._wake_heard_re.search(stripped):
            return WakeEvent(
                event_type=DeviceEventType.WAKE_HEARD,
                device_id=device_id,
                raw_line=stripped,
                metadata={"verified_on_hardware": False, "matched_rule": "wake_heard_regex"},
            )

        return None


class Lx04WakeLogcatMonitorStub(WakeArbitrationMonitor):
    """Stub monitor explicitly blocking live capture until real LX04 logcat is verified."""

    VERIFIED_ON_HARDWARE: bool = False

    def __init__(self, device_id: str, patterns: LogcatPatternConfig) -> None:
        self.device_id = device_id
        self.parser = Lx04WakeLogcatParser(patterns)

    def parse_line(self, line: str) -> WakeEvent | None:
        """Helper for offline replay testing once real logcat dumps are collected."""
        return self.parser.parse_line(line, device_id=self.device_id)

    async def stream_events(self) -> AsyncIterator[WakeEvent]:
        raise NotImplementedError(
            "Lx04WakeLogcatMonitorStub is a pre-hardware placeholder. "
            "Verify real LX04 logcat wake/arbitration events first (see docs/hardware-notes.md)."
        )
        yield  # pragma: no cover - keeps method typed as async generator

    async def close(self) -> None:
        return None
