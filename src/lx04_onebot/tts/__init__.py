"""Pluggable TTS provider package."""

from lx04_onebot.tts.base import TTSProvider
from lx04_onebot.tts.console_stub import ConsoleStubTTS
from lx04_onebot.tts.factory import AutoTTSProvider, EdgeTTSProvider, create_tts_provider
from lx04_onebot.tts.http_tts import AudioPlayerCallback, HttpTTSProvider
from lx04_onebot.tts.local_command import LocalCommandTTS
from lx04_onebot.tts.system_tts import SystemTTSProvider, list_system_voices
from lx04_onebot.tts.wav_fallback import WavFallbackTTS, synthesize_fallback_wav

__all__ = [
    "AudioPlayerCallback",
    "AutoTTSProvider",
    "ConsoleStubTTS",
    "EdgeTTSProvider",
    "HttpTTSProvider",
    "LocalCommandTTS",
    "SystemTTSProvider",
    "TTSProvider",
    "WavFallbackTTS",
    "create_tts_provider",
    "list_system_voices",
    "synthesize_fallback_wav",
]
