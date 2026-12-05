"""Stock ASR text extraction package."""

from lx04_onebot.asr.base import AsrExtractor, AsrLineParser
from lx04_onebot.asr.host_stt import (
    HostSttResult,
    WavInfo,
    apply_high_pass_pcm16_wav,
    inspect_wav_bytes,
    prepare_wav_for_stt,
    resample_pcm16_mono,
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
    "HostSttResult",
    "WavInfo",
    "Lx04AsrLogcatParser",
    "Lx04AsrLogcatExtractorStub",
    "apply_high_pass_pcm16_wav",
    "inspect_wav_bytes",
    "prepare_wav_for_stt",
    "resample_pcm16_mono",
    "save_asr_debug_wav",
    "transcribe_wav_bytes",
]
