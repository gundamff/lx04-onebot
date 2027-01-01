"""Optional edge-tts neural TTS adapter + AutoTTSProvider factory with guaranteed disk WAV fallback."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import logging
import time
from pathlib import Path

from lx04_onebot.config import TTSConfig
from lx04_onebot.models import TTSResult
from lx04_onebot.outbound_proxy import configured_proxy
from lx04_onebot.tts.base import TTSProvider
from lx04_onebot.tts.console_stub import ConsoleStubTTS
from lx04_onebot.tts.http_tts import HttpTTSProvider
from lx04_onebot.tts.local_command import LocalCommandTTS
from lx04_onebot.tts.mimo_tts import MiMoTTSProvider
from lx04_onebot.tts.system_tts import SystemTTSProvider
from lx04_onebot.tts.wav_fallback import WavFallbackTTS

logger = logging.getLogger(__name__)


def _rate_to_edge_str(rate: float) -> str:
    pct = int(round((max(0.5, min(2.0, rate)) - 1.0) * 100))
    return f"{pct:+d}%"


def _volume_to_edge_str(volume: int) -> str:
    pct = int(round(max(0, min(100, volume)) - 100))
    return f"{pct:+d}%"


class EdgeTTSProvider(TTSProvider):
    """Optional Microsoft Edge neural TTS (`pip install edge-tts`), saves playable MP3 to disk."""

    supports_segmented_wav = False

    def __init__(self, config: TTSConfig, *, secrets_file: Path | None = None) -> None:
        self._config = config
        self._secrets_file = secrets_file
        self._output_dir = Path(config.output_dir)

    @staticmethod
    def is_installed() -> bool:
        return bool(importlib.util.find_spec("edge_tts"))

    async def speak(self, text: str) -> TTSResult | None:
        cleaned = text.strip()
        if not cleaned:
            return None
        try:
            import edge_tts  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "edge_tts provider requires optional package `edge-tts`. "
                "Install it with: pip install edge-tts (or switch tts.provider to 'auto')."
            ) from exc

        self._output_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1(cleaned.encode("utf-8")).hexdigest()[:10]
        ts = int(time.time() * 1000)
        mp3_path = self._output_dir / f"tts_edge_{ts}_{digest}.mp3"

        voice = self._config.edge_tts_voice or "zh-CN-XiaoxiaoNeural"
        proxy = configured_proxy(self._secrets_file)
        try:
            communicate = edge_tts.Communicate(
                cleaned,
                voice=voice,
                rate=_rate_to_edge_str(self._config.rate),
                volume=_volume_to_edge_str(self._config.volume),
                **({"proxy": proxy} if proxy else {}),
            )
            await communicate.save(str(mp3_path))
        except Exception as exc:
            if not proxy:
                raise
            raise RuntimeError(f"经 LX04 HTTP 代理连接 Edge TTS 失败（{type(exc).__name__}）。") from None
        return TTSResult(
            text=cleaned,
            provider="edge_tts",
            audio_path=str(mp3_path),
            mime_type="audio/mpeg",
            played_locally=False,
            fallback_used=False,
            detail=f"已通过 edge-tts ({voice}) 合成 MP3：{mp3_path.name}",
        )

    async def stop(self) -> None:
        return None


class AutoTTSProvider(TTSProvider):
    """Best-effort real TTS: MiMo (if key) -> SystemTTS -> EdgeTTS -> pure-stdlib WAV.

    Guarantees a playable audio file on disk even when no external speech engine is installed.
    When a Xiaomi MiMo API key is present, prefer mimo-v2.5-tts (官方 TTS 系列限时免费).
    """

    def __init__(self, config: TTSConfig, *, secrets_file: Path | None = None) -> None:
        self._config = config
        self._secrets_file = secrets_file
        self._mimo = MiMoTTSProvider(config, secrets_file=secrets_file)
        self._system = SystemTTSProvider(config)
        self._edge = EdgeTTSProvider(config, secrets_file=secrets_file)
        self._fallback = WavFallbackTTS(
            output_dir=config.output_dir,
            volume=config.volume,
            play_audio=config.play_audio,
        )
        self._active: TTSProvider | None = None

    @property
    def supports_segmented_wav(self) -> bool:
        if MiMoTTSProvider.has_api_key(self._config, secrets_file=self._secrets_file):
            return self._mimo.supports_segmented_wav
        if SystemTTSProvider.is_available():
            return self._system.supports_segmented_wav
        if EdgeTTSProvider.is_installed():
            return False
        return self._fallback.supports_segmented_wav

    async def speak(self, text: str) -> TTSResult | None:
        cleaned = text.strip()
        if not cleaned:
            return None

        if MiMoTTSProvider.has_api_key(self._config, secrets_file=self._secrets_file):
            self._active = self._mimo
            try:
                return await self._mimo.speak(cleaned)
            except Exception as exc:
                logger.warning("MiMoTTSProvider failed (%s); falling back.", exc)

        if SystemTTSProvider.is_available():
            self._active = self._system
            try:
                return await self._system.speak(cleaned)
            except Exception as exc:
                logger.warning("SystemTTSProvider failed (%s); falling back.", exc)

        if EdgeTTSProvider.is_installed():
            self._active = self._edge
            try:
                return await self._edge.speak(cleaned)
            except Exception as exc:
                logger.warning("EdgeTTSProvider failed (%s); falling back to disk WAV.", exc)

        self._active = self._fallback
        return await self._fallback.speak(cleaned)

    async def stop(self) -> None:
        if self._active is not None:
            await self._active.stop()
        await self._fallback.stop()


def create_tts_provider(config: TTSConfig, *, secrets_file: Path | None = None) -> TTSProvider:
    """Create the configured TTSProvider from TTSConfig."""
    provider = config.provider
    if provider == "auto":
        return AutoTTSProvider(config, secrets_file=secrets_file)
    if provider == "system_tts":
        if SystemTTSProvider.is_available():
            return SystemTTSProvider(config)
        logger.warning("System TTS engine unavailable; falling back to disk WavFallbackTTS.")
        return WavFallbackTTS(
            output_dir=config.output_dir,
            volume=config.volume,
            play_audio=config.play_audio,
        )
    if provider == "edge_tts":
        if EdgeTTSProvider.is_installed():
            return EdgeTTSProvider(config, secrets_file=secrets_file)
        logger.warning("edge-tts is not installed; falling back to AutoTTSProvider.")
        return AutoTTSProvider(config, secrets_file=secrets_file)
    if provider == "mimo_tts":
        if MiMoTTSProvider.has_api_key(config, secrets_file=secrets_file):
            return MiMoTTSProvider(config, secrets_file=secrets_file)
        logger.warning("mimo_tts selected but no MiMo API key; falling back to AutoTTSProvider.")
        return AutoTTSProvider(config, secrets_file=secrets_file)
    if provider == "wav_fallback":
        return WavFallbackTTS(
            output_dir=config.output_dir,
            volume=config.volume,
            play_audio=config.play_audio,
        )
    if provider == "local_command":
        return LocalCommandTTS(
            config.local_command,
            pass_stdin=config.local_command_pass_stdin,
        )
    if provider == "http":
        output_dir = Path(config.output_dir)

        async def _save_http_audio(audio_bytes: bytes, content_type: str) -> None:
            output_dir.mkdir(parents=True, exist_ok=True)
            ext = ".mp3" if "mpeg" in content_type or "mp3" in content_type else ".wav"
            out = output_dir / f"tts_http_{int(time.time() * 1000)}{ext}"
            await asyncio.to_thread(out.write_bytes, audio_bytes)

        return HttpTTSProvider(config, audio_player=_save_http_audio, secrets_file=secrets_file)
    if provider == "console_stub":
        return ConsoleStubTTS(echo_stdout=True)
    raise ValueError(f"Unsupported TTS provider: {provider!r}")
