"""Pluggable TTS provider package."""

from lx04_onebot.tts.base import TTSProvider
from lx04_onebot.tts.console_stub import ConsoleStubTTS
from lx04_onebot.tts.factory import AutoTTSProvider, EdgeTTSProvider, create_tts_provider
from lx04_onebot.tts.http_tts import AudioPlayerCallback, HttpTTSProvider
from lx04_onebot.tts.local_command import LocalCommandTTS
from lx04_onebot.tts.mimo_tts import MiMoTTSProvider
from lx04_onebot.tts.spectrum import (
    DEFAULT_FRAME_MS,
    SILENCE_RMS_GATE,
    SPECTRUM_BAND_CENTERS_HZ,
    extract_wav_spectrum_file,
    extract_wav_spectrum_from_bytes,
)
from lx04_onebot.tts.system_tts import SystemTTSProvider, list_system_voices
from lx04_onebot.tts.segmented import (
    SegmentedTTSProvider,
    concat_wav_files,
    provider_supports_segmented_wav,
    speak_plain_segmented,
)
from lx04_onebot.tts.wav_fallback import WavFallbackTTS, synthesize_fallback_wav

__all__ = [
    "AudioPlayerCallback",
    "AutoTTSProvider",
    "ConsoleStubTTS",
    "DEFAULT_FRAME_MS",
    "EdgeTTSProvider",
    "HttpTTSProvider",
    "LocalCommandTTS",
    "MiMoTTSProvider",
    "SILENCE_RMS_GATE",
    "SegmentedTTSProvider",
    "SPECTRUM_BAND_CENTERS_HZ",
    "SystemTTSProvider",
    "TTSProvider",
    "WavFallbackTTS",
    "concat_wav_files",
    "create_tts_provider",
    "extract_wav_spectrum_file",
    "extract_wav_spectrum_from_bytes",
    "list_system_voices",
    "provider_supports_segmented_wav",
    "speak_plain_segmented",
    "synthesize_fallback_wav",
]
