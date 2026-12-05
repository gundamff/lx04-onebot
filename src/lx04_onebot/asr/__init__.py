"""Stock ASR text extraction package."""

from lx04_onebot.asr.base import AsrExtractor, AsrLineParser
from lx04_onebot.asr.host_stt import (
    MAX_SPEECH_ZCR_MEAN,
    SHORT_EN_WHITELIST,
    HostSttResult,
    WavInfo,
    apply_high_pass_pcm16_wav,
    filter_zh_stt_text,
    inspect_wav_bytes,
    is_high_zcr_noise_wav,
    is_mostly_ascii_latin,
    is_short_en_whitelist,
    is_speech_like_wav,
    prepare_wav_for_stt,
    resample_pcm16_mono,
    save_asr_debug_pcm,
    save_asr_debug_wav,
    transcribe_wav_bytes,
)
from lx04_onebot.asr.lx04_logcat_stub import (
    Lx04AsrLogcatExtractorStub,
    Lx04AsrLogcatParser,
)

__all__ = [
    "AsrExtractor",
    "AsrLineParser",
    "MAX_SPEECH_ZCR_MEAN",
    "SHORT_EN_WHITELIST",
    "HostSttResult",
    "WavInfo",
    "Lx04AsrLogcatParser",
    "Lx04AsrLogcatExtractorStub",
    "apply_high_pass_pcm16_wav",
    "filter_zh_stt_text",
    "inspect_wav_bytes",
    "is_high_zcr_noise_wav",
    "is_mostly_ascii_latin",
    "is_short_en_whitelist",
    "is_speech_like_wav",
    "prepare_wav_for_stt",
    "resample_pcm16_mono",
    "save_asr_debug_pcm",
    "save_asr_debug_wav",
    "transcribe_wav_bytes",
]
