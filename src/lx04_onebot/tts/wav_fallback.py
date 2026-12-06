"""Pure-stdlib WAV audio fallback TTS (always writes a real playable .wav file to disk).

Used when no speech synthesis engine (Windows SAPI / macOS say / espeak-ng / edge-tts / Piper)
is installed on the host, so the pipeline NEVER silently degrades to a print-only stub.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import struct
import sys
import time
import uuid
import wave
from pathlib import Path

from lx04_onebot.models import TTSResult
from lx04_onebot.tts.base import TTSProvider


def _build_chime_wav_bytes(text: str, *, volume: int = 85, sample_rate: int = 22050) -> bytes:
    """Generate a gentle multi-tone WAV cadence proportional to text length."""
    notes = [523.25, 659.25, 783.99, 659.25]  # C5 - E5 - G5 - E5
    syllables = max(2, min(6, len(text.strip()) // 4 + 2))
    note_dur = 0.14
    gap_dur = 0.04
    amp = int(12000 * max(0.05, min(1.0, volume / 100.0)))

    frames = bytearray()
    for idx in range(syllables):
        freq = notes[idx % len(notes)]
        n_samples = int(sample_rate * note_dur)
        attack = max(1, int(sample_rate * 0.015))
        release = max(1, int(sample_rate * 0.03))
        for i in range(n_samples):
            env = 1.0
            if i < attack:
                env = i / attack
            elif i > n_samples - release:
                env = max(0.0, (n_samples - i) / release)
            t = i / sample_rate
            sample = math.sin(2.0 * math.pi * freq * t) + 0.25 * math.sin(4.0 * math.pi * freq * t)
            val = int(max(-32767, min(32767, amp * env * sample * 0.8)))
            frames.extend(struct.pack("<h", val))
        gap_samples = int(sample_rate * gap_dur)
        frames.extend(b"\x00\x00" * gap_samples)

    return bytes(frames)


def synthesize_fallback_wav(text: str, output_path: Path, *, volume: int = 85) -> Path:
    """Write a valid 16-bit PCM mono WAV file to output_path."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pcm = _build_chime_wav_bytes(text, volume=volume, sample_rate=22050)
    with wave.open(str(output_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(22050)
        wf.writeframes(pcm)
    return output_path


class WavFallbackTTS(TTSProvider):
    """Guaranteed disk-backed playable WAV fallback using only Python standard library."""

    def __init__(
        self,
        *,
        output_dir: str | Path = "audio_cache",
        volume: int = 85,
        play_audio: bool = True,
    ) -> None:
        self._output_dir = Path(output_dir)
        self._volume = volume
        self._play_audio = play_audio
        self._stopped = False

    @property
    def supports_segmented_wav(self) -> bool:
        return not self._play_audio

    def _make_path(self, text: str) -> Path:
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]
        ts = int(time.time() * 1000)
        nonce = uuid.uuid4().hex[:6]
        return self._output_dir / f"tts_fallback_{ts}_{digest}_{nonce}.wav"

    def _play_sync(self, wav_path: Path) -> bool:
        if not self._play_audio:
            return False
        if sys.platform == "win32":
            try:
                import winsound

                winsound.PlaySound(str(wav_path), winsound.SND_FILENAME)
                return True
            except Exception:
                return False
        return False

    async def speak(self, text: str) -> TTSResult | None:
        cleaned = text.strip()
        if not cleaned:
            return None
        self._stopped = False
        out_path = self._make_path(cleaned)
        await asyncio.to_thread(synthesize_fallback_wav, cleaned, out_path, volume=self._volume)
        played = False
        if not self._stopped and self._play_audio:
            played = await asyncio.to_thread(self._play_sync, out_path)
        return TTSResult(
            text=cleaned,
            provider="wav_fallback",
            audio_path=str(out_path),
            mime_type="audio/wav",
            played_locally=played,
            fallback_used=True,
            detail=(
                "未检测到系统语音引擎，已使用纯标准库生成可播放提示音 WAV 文件。"
                "可安装 edge-tts 或系统离线语音包获得人声播报。"
            ),
        )

    async def stop(self) -> None:
        self._stopped = True
        if sys.platform == "win32":
            try:
                import winsound

                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
