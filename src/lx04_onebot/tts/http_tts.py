"""Local/LAN HTTP TTS adapter (pure stdlib urllib, zero hardcoded credentials)."""

from __future__ import annotations

import asyncio
import json
import urllib.request
from collections.abc import Awaitable, Callable
from pathlib import Path

from lx04_onebot.config import TTSConfig
from lx04_onebot.outbound_proxy import configured_proxy, open_outbound_http
from lx04_onebot.tts.base import TTSProvider

AudioPlayerCallback = Callable[[bytes, str], Awaitable[None]]


class HttpTTSProvider(TTSProvider):
    """Fetches synthesized audio from a configurable HTTP TTS service and passes it to a player.

    NOTE: On-device LX04 audio playback wiring is NOT implemented yet and must wait
    for real hardware verification (see docs/hardware-notes.md).
    """

    supports_segmented_wav = False

    def __init__(
        self,
        config: TTSConfig,
        *,
        audio_player: AudioPlayerCallback | None = None,
        secrets_file: Path | None = None,
    ) -> None:
        self._config = config
        self._audio_player = audio_player
        self._secrets_file = secrets_file
        self._cancelled = False

    def _synthesize_sync(self, text: str) -> tuple[bytes, str]:
        body = json.dumps(
            {"text": text, "voice": self._config.http_voice},
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        api_key = self._config.resolve_http_api_key(secrets_file=self._secrets_file)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        req = urllib.request.Request(
            self._config.http_endpoint,
            data=body,
            headers=headers,
            method="POST",
        )
        proxy = configured_proxy(self._secrets_file)
        with open_outbound_http(req, self._config.http_timeout_seconds, proxy=proxy) as resp:
            content_type = resp.headers.get("Content-Type", "audio/wav")
            return resp.read(), content_type

    async def synthesize(self, text: str) -> tuple[bytes, str]:
        """Synthesize text into audio bytes and MIME content-type."""
        return await asyncio.to_thread(self._synthesize_sync, text)

    async def speak(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        if self._audio_player is None:
            raise NotImplementedError(
                "HttpTTSProvider requires an audio_player callback for actual speaker playback. "
                "LX04 on-device playback wiring is pending hardware verification."
            )
        self._cancelled = False
        audio_bytes, content_type = await self.synthesize(cleaned)
        if not self._cancelled:
            await self._audio_player(audio_bytes, content_type)

    async def stop(self) -> None:
        self._cancelled = True
