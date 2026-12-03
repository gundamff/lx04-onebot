"""PLACEHOLDER / UNVERIFIED ON REAL LX04 (SP5.5) HARDWARE.

Stock ASR transcript extraction skeleton planned to reuse & adapt the logcat
bypass approach from `Goldloli/xiaoai-deepseek-lx04` (Apache 2.0), routing the
extracted transcript by selected conversation mode (OneBot vs Realtime handoff)
instead of a hardcoded DeepSeek endpoint.

CRITICAL WARNING:
Goldloli's logcat bypass was ONLY verified on stock firmware `2.42.118`.
On community mod `SP5.5` ("2.99.99 dev"), exact log tags/paths/fields MAY DIFFER
and MUST be verified on real LX04 hardware before live use.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator

from lx04_onebot.asr.base import AsrExtractor
from lx04_onebot.config import LogcatPatternConfig
from lx04_onebot.models import AsrTranscript


class Lx04AsrLogcatParser:
    """Configurable regex parser for future calibrated LX04 ASR log lines."""

    VERIFIED_ON_HARDWARE: bool = False

    def __init__(self, asr_final_regex: str) -> None:
        self._pattern = re.compile(asr_final_regex) if asr_final_regex else None

    @property
    def is_configured(self) -> bool:
        return self._pattern is not None

    def parse_line(self, line: str, device_id: str) -> AsrTranscript | None:
        """Extract final ASR text using a user-calibrated regex with group `text` or group 1."""
        if self._pattern is None:
            return None

        stripped = line.strip()
        if not stripped:
            return None

        match = self._pattern.search(stripped)
        if not match:
            return None

        if "text" in match.groupdict():
            extracted = (match.group("text") or "").strip()
        elif match.groups():
            extracted = (match.group(1) or "").strip()
        else:
            return None

        if not extracted:
            return None

        return AsrTranscript(
            text=extracted,
            device_id=device_id,
            is_final=True,
            raw_line=stripped,
            metadata={"verified_on_hardware": False},
        )


class Lx04AsrLogcatExtractorStub(AsrExtractor):
    """Stub extractor blocking live device streaming until real LX04 ASR logs are verified."""

    VERIFIED_ON_HARDWARE: bool = False

    def __init__(self, device_id: str, patterns: LogcatPatternConfig) -> None:
        self.device_id = device_id
        self.parser = Lx04AsrLogcatParser(patterns.asr_final_regex)

    def parse_line(self, line: str) -> AsrTranscript | None:
        return self.parser.parse_line(line, device_id=self.device_id)

    async def stream_transcripts(self) -> AsyncIterator[AsrTranscript]:
        raise NotImplementedError(
            "Lx04AsrLogcatExtractorStub is a pre-hardware placeholder. "
            "Capture real LX04 logcat ASR lines and configure asr_final_regex first "
            "(see docs/hardware-notes.md)."
        )
        yield  # pragma: no cover

    async def close(self) -> None:
        return None
