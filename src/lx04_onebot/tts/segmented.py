"""Sentence-segmented TTS: synthesize clauses in parallel, concat for Path B playback.

Design:
- Split plain speaker text into sentences, synthesize each via the wrapped TTSProvider.
- Prefer parallel synthesis (bounded concurrency) so long replies finish closer to the
  slowest segment instead of the sum of all segments.
- Concatenate compatible PCM WAVs into one file so existing STREAM_ALARM single-URL
  playback / mute / tts_done gating stays unchanged.
- Expose per-segment paths + first-segment timing for metrics and future early-start.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import math
import os
import struct
import time
import uuid
import wave
from dataclasses import dataclass
from pathlib import Path

from lx04_onebot.models import TTSResult, TTSSegment
from lx04_onebot.text import split_speaker_sentences
from lx04_onebot.tts.base import TTSProvider

logger = logging.getLogger(__name__)

DEFAULT_MAX_PARALLEL = 3
DEFAULT_TTS_LEADING_SILENCE_MS = max(
    0,
    min(500, int(os.environ.get("LX04_TTS_LEADING_SILENCE_MS", "180") or "180")),
)


@dataclass(frozen=True)
class SegmentedSpeakStats:
    seg_count: int
    first_segment_ms: int
    total_synth_ms: int
    concat_used: bool


def _wav_params(data: bytes) -> tuple[int, int, int, bytes] | None:
    try:
        with wave.open(io.BytesIO(data), "rb") as wf:
            return wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.readframes(wf.getnframes())
    except Exception:
        return None


def _pcm_chunk_rms_norm(chunk: bytes, sampwidth: int) -> float:
    """Compute normalized [0, 1] RMS amplitude for a PCM byte slice (pure stdlib)."""
    if not chunk or sampwidth not in (1, 2, 4):
        return 0.0
    n_samples = len(chunk) // sampwidth
    if n_samples <= 0:
        return 0.0
    if sampwidth == 2:
        samples = struct.unpack(f"<{n_samples}h", chunk[: n_samples * 2])
        sq = sum(s * s for s in samples)
        return math.sqrt(sq / n_samples) / 32768.0
    if sampwidth == 1:
        sq = sum((b - 128) * (b - 128) for b in chunk[:n_samples])
        return math.sqrt(sq / n_samples) / 128.0
    samples32 = struct.unpack(f"<{n_samples}i", chunk[: n_samples * 4])
    sq = sum(s * s for s in samples32)
    return math.sqrt(sq / n_samples) / 2147483648.0


def measure_wav_leading_silence_ms(
    raw_wav: bytes,
    *,
    rms_threshold: float = 0.008,
    window_ms: int = 10,
) -> int:
    """Measure how many leading milliseconds of a PCM WAV are near-silent."""
    parsed = _wav_params(raw_wav)
    if parsed is None:
        return 0
    ch, sw, rate, pcm = parsed
    if ch <= 0 or sw not in (1, 2, 4) or rate <= 0 or not pcm:
        return 0
    frame_bytes = ch * sw
    total_frames = len(pcm) // frame_bytes
    win_frames = max(1, int(rate * max(1, window_ms) / 1000))
    silent_frames = 0
    pos = 0
    while pos < total_frames:
        end = min(total_frames, pos + win_frames)
        seg = pcm[pos * frame_bytes : end * frame_bytes]
        if _pcm_chunk_rms_norm(seg, sw) > rms_threshold:
            break
        silent_frames = end
        pos = end
    return int(silent_frames * 1000 / rate)


def prepend_wav_leading_silence_bytes(
    raw_wav: bytes,
    *,
    min_lead_ms: int = DEFAULT_TTS_LEADING_SILENCE_MS,
    rms_threshold: float = 0.008,
) -> tuple[bytes, int]:
    """Ensure a PCM WAV starts with at least ``min_lead_ms`` of silence without altering speech/tail.

    Idempotent: if the WAV already starts with >= ``min_lead_ms`` of near-silence, returns
    ``(raw_wav, 0)`` untouched. Never trims or modifies the speech payload or tail frames.
    """
    target_ms = max(0, int(min_lead_ms))
    if target_ms <= 0:
        return raw_wav, 0
    parsed = _wav_params(raw_wav)
    if parsed is None:
        return raw_wav, 0
    ch, sw, rate, pcm = parsed
    if ch <= 0 or sw not in (1, 2, 3, 4) or rate <= 0:
        return raw_wav, 0

    existing_ms = measure_wav_leading_silence_ms(raw_wav, rms_threshold=rms_threshold) if sw in (1, 2, 4) else 0
    if existing_ms >= target_ms:
        return raw_wav, 0

    pad_ms = target_ms - existing_ms
    pad_frames = max(1, int(round(rate * pad_ms / 1000.0)))
    silence_byte = b"\x80" if sw == 1 else b"\x00"
    pad_bytes = silence_byte * (pad_frames * ch * sw)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(ch)
        wf.setsampwidth(sw)
        wf.setframerate(rate)
        wf.writeframes(pad_bytes + pcm)
    return buf.getvalue(), pad_ms


def ensure_wav_leading_silence(
    wav_path: Path | str | None,
    *,
    min_lead_ms: int = DEFAULT_TTS_LEADING_SILENCE_MS,
) -> int:
    """Atomically ensure a disk WAV file has at least ``min_lead_ms`` of leading silence."""
    if not wav_path or min_lead_ms <= 0:
        return 0
    path = Path(wav_path)
    if not path.is_file() or path.suffix.lower() != ".wav":
        return 0
    try:
        raw = path.read_bytes()
    except OSError:
        return 0
    padded, added_ms = prepend_wav_leading_silence_bytes(raw, min_lead_ms=min_lead_ms)
    if added_ms <= 0 or padded is raw:
        return 0
    tmp_path = path.with_name(f".tmp_pad_{uuid.uuid4().hex[:8]}_{path.name}")
    try:
        tmp_path.write_bytes(padded)
        os.replace(tmp_path, path)
        return added_ms
    except OSError as exc:
        logger.debug("Failed to apply leading silence pad to %s: %s", path, exc)
        return 0
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def concat_wav_files(paths: list[Path], output: Path) -> bool:
    """Concat compatible PCM WAV files. Returns False if formats differ or empty."""
    if not paths:
        return False
    frames: list[bytes] = []
    params: tuple[int, int, int] | None = None
    for path in paths:
        raw = path.read_bytes()
        parsed = _wav_params(raw)
        if parsed is None:
            return False
        ch, sw, rate, pcm = parsed
        if params is None:
            params = (ch, sw, rate)
        elif params != (ch, sw, rate):
            return False
        frames.append(pcm)
    if params is None:
        return False
    output.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output), "wb") as wf:
        wf.setnchannels(params[0])
        wf.setsampwidth(params[1])
        wf.setframerate(params[2])
        wf.writeframes(b"".join(frames))
    return True


def _duration_ms_for_path(path: Path | None) -> int:
    if path is None or not path.is_file():
        return 0
    try:
        with wave.open(str(path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate() or 1
            return int(frames * 1000 / rate)
    except Exception:
        return 0


def provider_supports_segmented_wav(tts: TTSProvider) -> bool:
    """Return True when the provider produces disk WAV files safe for parallel segmented concat."""
    return bool(getattr(tts, "supports_segmented_wav", True))


def _wrap_single_result(cleaned: str, res: TTSResult | None, elapsed_ms: int) -> TTSResult | None:
    if res is None:
        return None
    if res.segments:
        return res
    segments: tuple[TTSSegment, ...] = ()
    if res.audio_path:
        seg = TTSSegment(
            text=cleaned,
            audio_path=res.audio_path,
            mime_type=res.mime_type,
            duration_ms=_duration_ms_for_path(Path(res.audio_path)),
        )
        segments = (seg,)
    return TTSResult(
        text=res.text,
        provider=res.provider,
        audio_path=res.audio_path,
        mime_type=res.mime_type,
        played_locally=res.played_locally,
        fallback_used=res.fallback_used,
        detail=res.detail,
        segments=segments,
        first_segment_ms=res.first_segment_ms or elapsed_ms,
        total_synth_ms=res.total_synth_ms or elapsed_ms,
        concat_used=res.concat_used,
    )


async def speak_plain_segmented(
    tts: TTSProvider,
    text: str,
    *,
    output_dir: str | Path | None = None,
    max_parallel: int = DEFAULT_MAX_PARALLEL,
    enable_segmented: bool = True,
    leading_silence_ms: int | None = None,
) -> TTSResult | None:
    """Speak plain text with optional sentence segmentation + WAV concat.

    Single-sentence / disabled / non-WAV or non-file providers fall back to one-shot ``tts.speak(text)``.
    Applies a short idempotent leading silence safety margin on produced WAV files so hardware
    DAC/HAL wake-up on LX04 STREAM_ALARM does not clip leading syllables (never touches the tail).
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    eff_lead_ms = DEFAULT_TTS_LEADING_SILENCE_MS if leading_silence_ms is None else max(0, int(leading_silence_ms))

    if not enable_segmented:
        res = await tts.speak(cleaned)
        if res is not None and res.audio_path and eff_lead_ms > 0:
            ensure_wav_leading_silence(res.audio_path, min_lead_ms=eff_lead_ms)
        return res

    if not provider_supports_segmented_wav(tts):
        t0 = time.perf_counter()
        res = await tts.speak(cleaned)
        elapsed = int((time.perf_counter() - t0) * 1000)
        if res is not None and res.audio_path and eff_lead_ms > 0:
            ensure_wav_leading_silence(res.audio_path, min_lead_ms=eff_lead_ms)
        return _wrap_single_result(cleaned, res, elapsed)

    sentences = split_speaker_sentences(cleaned)
    if len(sentences) <= 1:
        t0 = time.perf_counter()
        res = await tts.speak(cleaned)
        elapsed = int((time.perf_counter() - t0) * 1000)
        if res is not None and res.audio_path and eff_lead_ms > 0:
            ensure_wav_leading_silence(res.audio_path, min_lead_ms=eff_lead_ms)
        return _wrap_single_result(cleaned, res, elapsed)

    sem = asyncio.Semaphore(max(1, int(max_parallel or DEFAULT_MAX_PARALLEL)))
    results: list[TTSResult | None] = [None] * len(sentences)
    first_ms_box = {"ms": 0}
    t_all = time.perf_counter()

    async def _one(idx: int, sentence: str) -> None:
        async with sem:
            results[idx] = await tts.speak(sentence)
            if idx == 0 and first_ms_box["ms"] == 0:
                first_ms_box["ms"] = int((time.perf_counter() - t_all) * 1000)

    await asyncio.gather(*(_one(i, s) for i, s in enumerate(sentences)))
    total_ms = int((time.perf_counter() - t_all) * 1000)

    has_any_audio = any(r is not None and bool(r.audio_path) for r in results)
    if not has_any_audio:
        # Provider does not produce audio files (e.g., custom test/console stub):
        # all segments were already delivered once, so do NOT invoke one-shot again.
        if all(r is None for r in results):
            return None
        non_none = [r for r in results if r is not None]
        first_res = non_none[0]
        return TTSResult(
            text=cleaned,
            provider=first_res.provider,
            audio_path=None,
            mime_type=first_res.mime_type,
            played_locally=any(r.played_locally for r in non_none),
            fallback_used=any(r.fallback_used for r in non_none),
            detail=first_res.detail,
            segments=(),
            first_segment_ms=int(first_ms_box["ms"]) or total_ms,
            total_synth_ms=total_ms,
            concat_used=False,
        )

    missing_indices = [i for i, r in enumerate(results) if r is None or not r.audio_path]
    if missing_indices:
        logger.warning(
            "segmented TTS partial failure (%s/%s segments missing audio); falling back to one-shot",
            len(missing_indices),
            len(sentences),
        )
        one = await tts.speak(cleaned)
        total_with_fallback = int((time.perf_counter() - t_all) * 1000)
        if one is None:
            return None
        if one.audio_path and eff_lead_ms > 0:
            ensure_wav_leading_silence(one.audio_path, min_lead_ms=eff_lead_ms)
        fallback_segs: tuple[TTSSegment, ...] = ()
        if one.audio_path:
            fallback_segs = (
                TTSSegment(
                    text=cleaned,
                    audio_path=one.audio_path,
                    mime_type=one.mime_type,
                    duration_ms=_duration_ms_for_path(Path(one.audio_path)),
                ),
            )
        return TTSResult(
            text=one.text,
            provider=one.provider,
            audio_path=one.audio_path,
            mime_type=one.mime_type,
            played_locally=one.played_locally,
            fallback_used=True,
            detail=(one.detail or "") + " (segmented fallback one-shot)",
            segments=fallback_segs,
            first_segment_ms=int(first_ms_box["ms"]) or total_with_fallback,
            total_synth_ms=total_with_fallback,
            concat_used=False,
        )

    ok_paths: list[Path] = []
    segments: list[TTSSegment] = []
    provider = ""
    fallback_used = False
    for sentence, res in zip(sentences, results):
        assert res is not None and res.audio_path
        provider = provider or res.provider
        fallback_used = fallback_used or res.fallback_used
        path = Path(res.audio_path)
        ok_paths.append(path)
        segments.append(
            TTSSegment(
                text=sentence,
                audio_path=str(path),
                mime_type=res.mime_type or "audio/wav",
                duration_ms=_duration_ms_for_path(path),
            )
        )

    out_dir = Path(output_dir) if output_dir else ok_paths[0].parent
    out_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(cleaned.encode("utf-8")).hexdigest()[:10]
    nonce = uuid.uuid4().hex[:6]
    concat_path = out_dir / f"tts_segcat_{int(time.time() * 1000)}_{digest}_{nonce}.wav"
    concat_used = concat_wav_files(ok_paths, concat_path)
    if not concat_used:
        logger.warning(
            "WAV concat failed (non-WAV or format mismatch across %s segments); falling back to one-shot",
            len(ok_paths),
        )
        one = await tts.speak(cleaned)
        total_with_fallback = int((time.perf_counter() - t_all) * 1000)
        if one is not None and one.audio_path:
            if eff_lead_ms > 0:
                ensure_wav_leading_silence(one.audio_path, min_lead_ms=eff_lead_ms)
            return TTSResult(
                text=cleaned,
                provider=one.provider or provider or "segmented",
                audio_path=one.audio_path,
                mime_type=one.mime_type,
                played_locally=one.played_locally,
                fallback_used=True,
                detail=(one.detail or "") + " (concat fallback one-shot)",
                segments=tuple(segments),
                first_segment_ms=int(first_ms_box["ms"]),
                total_synth_ms=total_with_fallback,
                concat_used=False,
            )
        final_path = str(ok_paths[0])
        final_mime = segments[0].mime_type or "audio/wav"
    else:
        if eff_lead_ms > 0:
            ensure_wav_leading_silence(concat_path, min_lead_ms=eff_lead_ms)
        final_path = str(concat_path)
        final_mime = "audio/wav"

    detail = (
        f"segmented TTS seg_count={len(segments)} first_ms={first_ms_box['ms']} "
        f"total_ms={total_ms} concat={concat_used} provider={provider}"
    )
    logger.info(
        "tts segmented seg_count=%s first_seg_ms=%s total_synth_ms=%s reply_chars=%s concat=%s",
        len(segments),
        first_ms_box["ms"],
        total_ms,
        len(cleaned),
        concat_used,
    )
    return TTSResult(
        text=cleaned,
        provider=provider or "segmented",
        audio_path=final_path,
        mime_type=final_mime,
        played_locally=False,
        fallback_used=fallback_used,
        detail=detail,
        segments=tuple(segments),
        first_segment_ms=int(first_ms_box["ms"]),
        total_synth_ms=total_ms,
        concat_used=concat_used,
    )


class SegmentedTTSProvider(TTSProvider):
    """Wrapper that applies sentence-segmented synthesis around another provider."""

    supports_segmented_wav = False

    def __init__(
        self,
        inner: TTSProvider,
        *,
        output_dir: str | Path | None = None,
        max_parallel: int = DEFAULT_MAX_PARALLEL,
        enable_segmented: bool = True,
    ) -> None:
        self._inner = inner
        self._output_dir = output_dir
        self._max_parallel = max_parallel
        self._enable_segmented = enable_segmented

    async def speak(self, text: str) -> TTSResult | None:
        return await speak_plain_segmented(
            self._inner,
            text,
            output_dir=self._output_dir,
            max_parallel=self._max_parallel,
            enable_segmented=self._enable_segmented,
        )

    async def stop(self) -> None:
        await self._inner.stop()
