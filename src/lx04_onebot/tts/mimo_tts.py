"""Xiaomi MiMo Open Platform TTS (mimo-v2.5-tts) provider.

Official docs:
- https://mimo.mi.com/docs/zh-CN/api/audio/tts-post
- https://mimo.mi.com/models/zh-CN/mimo-v2.5-tts
- Pricing: https://mimo.mi.com/docs/zh-CN/price/pay-as-you-go

NOTE: As of the Xiaomi pay-as-you-go page (checked 2026-11-18), the TTS series is
"限时免费" (time-limited free). Do NOT document or comment this as permanently free;
the end date has not been published.

API shape is OpenAI-compatible chat/completions (NOT /audio/speech):
POST {base_url}/chat/completions with model mimo-v2.5-tts, assistant message = speak text,
audio={format, voice}. Response audio is choices[0].message.audio.data (base64).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from lx04_onebot.config import TTSConfig
from lx04_onebot.models import TTSResult
from lx04_onebot.outbound_proxy import configured_proxy, open_outbound_http
from lx04_onebot.tts.base import TTSProvider

logger = logging.getLogger(__name__)

DEFAULT_STYLE_PROMPT = (
    "用自然、清晰、温和的中文女声播报，语速适中，适合桌面助手短回复，不要额外发挥。"
)


class MiMoTTSProvider(TTSProvider):
    """Synthesize speech via Xiaomi MiMo `mimo-v2.5-tts` and save a playable WAV on disk.

    Playback on LX04 Path B still goes through the existing device STREAM_ALARM /
    host-push path; this provider only produces the audio file (played_locally=False
    unless the caller later plays it).
    """

    provider_name = "mimo_tts"

    def __init__(self, config: TTSConfig, *, secrets_file: Path | None = None) -> None:
        self._config = config
        self._secrets_file = secrets_file
        self._output_dir = Path(config.output_dir)
        self._cancelled = False

    @property
    def supports_segmented_wav(self) -> bool:
        fmt = (self._config.mimo_audio_format or "wav").strip().lower() or "wav"
        return fmt == "wav"

    @classmethod
    def has_api_key(cls, config: TTSConfig, *, secrets_file: Path | None = None) -> bool:
        return bool(config.resolve_mimo_api_key(secrets_file=secrets_file))

    def _endpoint(self) -> str:
        base = (self._config.mimo_base_url or "https://api.xiaomimimo.com/v1").rstrip("/")
        return f"{base}/chat/completions"

    def _build_payload(self, text: str) -> dict:
        style = (self._config.mimo_style_prompt or DEFAULT_STYLE_PROMPT).strip() or DEFAULT_STYLE_PROMPT
        voice = (self._config.mimo_voice or "茉莉").strip() or "茉莉"
        fmt = (self._config.mimo_audio_format or "wav").strip() or "wav"
        model = (self._config.mimo_model or "mimo-v2.5-tts").strip() or "mimo-v2.5-tts"
        return {
            "model": model,
            "messages": [
                {"role": "user", "content": style},
                {"role": "assistant", "content": text},
            ],
            "audio": {"format": fmt, "voice": voice},
            "stream": False,
        }

    def _synthesize_sync(self, text: str) -> tuple[bytes, str]:
        api_key = self._config.resolve_mimo_api_key(secrets_file=self._secrets_file)
        if not api_key:
            raise RuntimeError(
                "mimo_tts requires an API key. Set env MIMO_API_KEY / LX04_MIMO_API_KEY "
                "or put mimo_api_key / MIMO_API_KEY in gitignored config/secrets.local.json."
            )

        body = json.dumps(self._build_payload(text), ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        req = urllib.request.Request(self._endpoint(), data=body, headers=headers, method="POST")
        timeout = float(self._config.mimo_timeout_seconds or 60.0)
        try:
            with open_outbound_http(req, timeout, proxy=configured_proxy(self._secrets_file)) as resp:
                raw = resp.read()
                status = getattr(resp, "status", 200)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
            raise RuntimeError(f"MiMo TTS HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"MiMo TTS network error: {exc.reason}") from exc

        if status >= 400:
            raise RuntimeError(f"MiMo TTS unexpected HTTP status {status}")

        try:
            payload = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise RuntimeError("MiMo TTS returned non-JSON body") from exc

        try:
            message = payload["choices"][0]["message"]
            audio_obj = message["audio"]
            audio_b64 = audio_obj["data"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("MiMo TTS response missing choices[0].message.audio.data") from exc

        if not isinstance(audio_b64, str) or not audio_b64.strip():
            raise RuntimeError("MiMo TTS audio.data is empty")

        try:
            audio_bytes = base64.b64decode(audio_b64, validate=False)
        except Exception as exc:  # noqa: BLE001 - surface decode failures clearly
            raise RuntimeError("MiMo TTS audio.data is not valid base64") from exc

        if len(audio_bytes) < 44:
            raise RuntimeError("MiMo TTS audio payload too small to be a WAV")

        fmt = (self._config.mimo_audio_format or "wav").strip().lower() or "wav"
        mime = "audio/wav" if fmt == "wav" else ("audio/mpeg" if fmt == "mp3" else f"audio/{fmt}")
        return audio_bytes, mime

    async def synthesize(self, text: str) -> tuple[bytes, str]:
        return await asyncio.to_thread(self._synthesize_sync, text)

    async def speak(self, text: str) -> TTSResult | None:
        cleaned = text.strip()
        if not cleaned:
            return None
        self._cancelled = False
        audio_bytes, mime = await self.synthesize(cleaned)
        if self._cancelled:
            return None

        self._output_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1(cleaned.encode("utf-8")).hexdigest()[:10]
        ts = int(time.time() * 1000)
        nonce = uuid.uuid4().hex[:6]
        ext = ".mp3" if "mpeg" in mime or "mp3" in mime else ".wav"
        out_path = self._output_dir / f"tts_mimo_{ts}_{digest}_{nonce}{ext}"
        await asyncio.to_thread(out_path.write_bytes, audio_bytes)

        voice = (self._config.mimo_voice or "茉莉").strip() or "茉莉"
        model = (self._config.mimo_model or "mimo-v2.5-tts").strip() or "mimo-v2.5-tts"
        return TTSResult(
            text=cleaned,
            provider=self.provider_name,
            audio_path=str(out_path),
            mime_type=mime,
            played_locally=False,
            fallback_used=False,
            detail=(
                f"已通过 Xiaomi MiMo ({model}, voice={voice}) 合成音频：{out_path.name} "
                f"（TTS 系列官方标注为限时免费）"
            ),
        )

    async def stop(self) -> None:
        self._cancelled = True
