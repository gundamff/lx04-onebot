"""Host-side WAV speech-to-text fallback for Mode 2 wake Q&A without stock cloud ASR.

When Android SpeechRecognizer is unavailable on LX04 (China ROM Android 8.1 without GMS)
and stock XiaoAI cloud ASR is intentionally loopbacked (persist.mi.aivs.ip=127.0.0.1),
WakeSpeechHelper records 16kHz mono PCM WAV via AudioRecord and POSTs it to /api/asr/chat.

Provider selection (env LX04_STT_PROVIDER=auto|http|command|windows_sapi):
1. `http` (when LX04_STT_HTTP_URL is set): OpenAI-compatible multipart /v1/audio/transcriptions.
2. `command` (when LX04_STT_COMMAND is set): external CLI template receiving `{wav}`.
3. `windows_sapi` (default on Windows): built-in offline Microsoft Speech Recognizer (zh-CN,
   with mild high-pass second pass and optional en-US fallback on empty).
"""

from __future__ import annotations

import io
import json
import logging
import math
import os
import platform
import re
import shlex
import struct
import subprocess
import tempfile
import time
import urllib.request
import uuid
import wave
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

TARGET_SAMPLE_RATE = 16000
MAX_SPEECH_ZCR_MEAN = 0.35
MIN_SPEECH_ZCR_STD = 0.030
MIN_SPEECH_DYN_RANGE = 2.0
SHORT_EN_WHITELIST: frozenset[str] = frozenset({"hi", "hello", "ok", "okay", "bye"})
_PUNCT_EDGE_RE = re.compile(r"^[\s.,!?;:\"'`~()\[\]{}。，！？；：“”‘’、]+|[\s.,!?;:\"'`~()\[\]{}。，！？；：“”‘’、]+$")


@dataclass(frozen=True)
class WavInfo:
    nchannels: int
    sampwidth: int
    framerate: int
    nframes: int
    comptype: str
    duration_ms: int
    peak: int
    rms: float
    dc_offset: int
    zcr_mean: float = 0.0
    active_zcr: float = 0.0
    zcr_std: float = 0.0
    rms_dynamic_range: float = 1.0


def is_short_en_whitelist(text: str) -> bool:
    """Return True only for exact short English greeting/ack tokens (hi/hello/ok/bye)."""
    cleaned = _PUNCT_EDGE_RE.sub("", (text or "").strip()).lower()
    return bool(cleaned) and cleaned in SHORT_EN_WHITELIST


def is_mostly_ascii_latin(text: str) -> bool:
    """Return True when transcript is predominantly ASCII Latin without meaningful CJK."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    cjk_count = sum(1 for ch in cleaned if "\u4e00" <= ch <= "\u9fff")
    latin_count = sum(1 for ch in cleaned if ("a" <= ch <= "z") or ("A" <= ch <= "Z"))
    if latin_count == 0:
        return False
    if cjk_count == 0:
        return True
    return (latin_count / float(latin_count + cjk_count)) > 0.85 and cjk_count <= 1 and latin_count >= 10


def filter_zh_stt_text(text: str, *, culture: str = "zh-CN") -> str:
    """Reject non-whitelisted mostly-ASCII Latin hallucinations on zh-* device paths."""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    cult = (culture or "zh-CN").strip().lower()
    if cult.startswith("zh") and is_mostly_ascii_latin(cleaned) and not is_short_en_whitelist(cleaned):
        return ""
    return cleaned



def detect_sparse_interleave_channel(samples: list[int]) -> str | None:
    """Detect LX04 HAL mono buffers that are actually L/R interleaved with one dead channel.

    Live 2026-12-05 19:19 capture showed mono zcr≈0.50, even samples zcr≈0.06 (speech-like),
    odd samples near silence, acf(lag2)≈0.98 / acf(lag1)≈0. Return "even" or "odd" to keep.
    """
    n = len(samples)
    if n < 64:
        return None
    even = samples[0::2]
    odd = samples[1::2]
    if not even or not odd:
        return None

    def _peak(seq: list[int]) -> int:
        return max((abs(x) for x in seq), default=0)

    def _zcr(seq: list[int]) -> float:
        if len(seq) < 2:
            return 0.0
        flips = sum(1 for i in range(1, len(seq)) if (seq[i - 1] >= 0) != (seq[i] >= 0))
        return flips / float(len(seq))

    def _acf(seq: list[int], lag: int) -> float:
        if len(seq) <= lag:
            return 0.0
        a = seq[:-lag]
        b = seq[lag:]
        ma = sum(a) / len(a)
        mb = sum(b) / len(b)
        num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
        den = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)) or 1.0
        return num / den

    peak_e, peak_o = _peak(even), _peak(odd)
    zcr_e, zcr_o = _zcr(even), _zcr(odd)
    zcr_m = _zcr(samples)
    ac1, ac2 = _acf(samples, 1), _acf(samples, 2)

    # Strong signature from the live wake WAV.
    interleaved_like = (ac2 >= 0.85 and ac1 <= 0.25) or (zcr_m >= 0.42 and min(zcr_e, zcr_o) <= 0.20)
    if not interleaved_like:
        return None

    # Prefer the energetic / low-ZCR channel.
    if peak_e >= max(40, peak_o * 6) and zcr_e <= 0.25:
        return "even"
    if peak_o >= max(40, peak_e * 6) and zcr_o <= 0.25:
        return "odd"
    if peak_e >= peak_o * 3 and zcr_e + 0.08 < zcr_o:
        return "even"
    if peak_o >= peak_e * 3 and zcr_o + 0.08 < zcr_e:
        return "odd"
    return None


def repair_sparse_interleave_pcm16_mono(
    wav_bytes: bytes,
) -> tuple[bytes, str | None]:
    """If mono PCM looks like dead-channel interleave, keep the live channel at the same sample rate."""
    try:
        samples, rate = _decode_pcm16_mono_wav(wav_bytes)
    except Exception:
        return wav_bytes, None
    which = detect_sparse_interleave_channel(samples)
    if which is None:
        return wav_bytes, None
    kept = samples[0::2] if which == "even" else samples[1::2]
    if len(kept) < 32:
        return wav_bytes, None
    repaired = _encode_pcm16_mono_wav(kept, rate)
    logger.info(
        "Repaired sparse-interleave mono WAV: keep=%s in_samples=%d out_samples=%d sr=%d",
        which,
        len(samples),
        len(kept),
        rate,
    )
    return repaired, which


def is_high_zcr_noise_wav(info: WavInfo) -> bool:
    """Return True when WAV ZCR metrics indicate high-frequency/quiet-room white noise rather than speech."""
    if info.active_zcr > MAX_SPEECH_ZCR_MEAN:
        return True
    if info.zcr_mean > MAX_SPEECH_ZCR_MEAN:
        # Only exempt short voiced speech surrounded by noisy silence when active frames are clearly low-ZCR voiced.
        voiced_in_silence = (
            info.active_zcr <= 0.25
            and info.rms_dynamic_range >= 3.5
            and info.peak >= 250
        )
        return not voiced_in_silence
    return False


def is_speech_like_wav(info: WavInfo) -> bool:
    """Return True when WAV amplitude and ZCR/dynamic-range metrics resemble speech (safe for STT/fallback)."""
    if info.peak < 40:
        return False
    if is_high_zcr_noise_wav(info):
        return False
    return (info.zcr_std >= MIN_SPEECH_ZCR_STD) or (info.rms_dynamic_range >= MIN_SPEECH_DYN_RANGE)


@dataclass(frozen=True)
class HostSttResult:
    text: str
    provider: str
    elapsed_ms: int
    detail: str = ""
    wav_info: WavInfo | None = None
    gain: float = 1.0
    second_pass: bool = False
    prepared_wav: bytes | None = None


def inspect_wav_bytes(wav_bytes: bytes, *, strict: bool = True) -> WavInfo:
    """Validate RIFF/WAVE PCM16 mono format and compute peak/RMS/DC metadata."""
    if not wav_bytes or len(wav_bytes) < 44:
        raise ValueError("WAV 音频数据为空或格式不完整（至少需要 44 字节 RIFF/WAVE 头）。")
    if wav_bytes[:4] != b"RIFF" or wav_bytes[8:12] != b"WAVE":
        raise ValueError("仅支持标准 RIFF/WAVE (PCM WAV) 音频格式。")

    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            params = wf.getparams()
            raw_frames = wf.readframes(params.nframes)
    except (wave.Error, EOFError, struct.error) as exc:
        raise ValueError(f"WAV 文件解析失败：{exc}") from exc

    nchannels = int(params.nchannels)
    sampwidth = int(params.sampwidth)
    framerate = int(params.framerate)
    nframes = int(params.nframes)
    comptype = str(params.comptype)

    if strict:
        if comptype != "NONE":
            raise ValueError(f"不支持压缩 WAV 格式：{comptype}（需要未压缩 PCM）。")
        if nchannels != 1:
            raise ValueError(f"仅支持单声道 WAV（nchannels=1），收到 nchannels={nchannels}。")
        if sampwidth != 2:
            raise ValueError(f"仅支持 16-bit PCM WAV（sampwidth=2），收到 sampwidth={sampwidth}。")
        if framerate < 8000 or framerate > 96000:
            raise ValueError(f"WAV 采样率异常：rate={framerate}Hz（需在 8000..96000Hz）。")

    sample_count = len(raw_frames) // 2 if sampwidth == 2 else 0
    dc_offset = 0
    peak = 0
    rms = 0.0
    zcr_mean = 0.0
    active_zcr = 0.0
    zcr_std = 0.0
    rms_dynamic_range = 1.0
    if sample_count > 0 and sampwidth == 2:
        samples = struct.unpack(f"<{sample_count}h", raw_frames[: sample_count * 2])
        dc_offset = sum(samples) // sample_count
        centered = [s - dc_offset for s in samples]
        sq_sum = 0
        for c in centered:
            a = -c if c < 0 else c
            if a > peak:
                peak = a
            sq_sum += c * c
        rms = math.sqrt(sq_sum / float(sample_count))

        sub_len = max(80, framerate // 50) if framerate > 0 else 320
        num_subs = sample_count // sub_len
        if num_subs >= 2:
            sub_rms: list[float] = []
            sub_zcr: list[float] = []
            denom_zc = float(max(1, sub_len - 1))
            for f in range(num_subs):
                start = f * sub_len
                end = start + sub_len
                sub_sq = 0
                zc = 0
                prev = centered[start]
                sub_sq += prev * prev
                for j in range(start + 1, end):
                    cur = centered[j]
                    sub_sq += cur * cur
                    if (cur >= 0 and prev < 0) or (cur < 0 and prev >= 0):
                        zc += 1
                    prev = cur
                sub_rms.append(math.sqrt(sub_sq / float(sub_len)))
                sub_zcr.append(zc / denom_zc)

            zcr_mean = sum(sub_zcr) / float(num_subs)
            zcr_var = sum((z - zcr_mean) ** 2 for z in sub_zcr) / float(num_subs)
            zcr_std = math.sqrt(zcr_var)
            energy_sum = sum(r * r for r in sub_rms)
            if energy_sum > 0.0:
                active_zcr = sum((r * r) * z for r, z in zip(sub_rms, sub_zcr)) / energy_sum
            else:
                active_zcr = zcr_mean
            sorted_rms = sorted(sub_rms)
            p20 = sorted_rms[min(num_subs - 1, int(num_subs * 0.20))]
            p95 = sorted_rms[min(num_subs - 1, int(num_subs * 0.95))]
            rms_dynamic_range = p95 / max(1.0, p20)
        elif sample_count >= 2:
            zc = 0
            prev = centered[0]
            for cur in centered[1:]:
                if (cur >= 0 and prev < 0) or (cur < 0 and prev >= 0):
                    zc += 1
                prev = cur
            zcr_mean = zc / float(sample_count - 1)
            active_zcr = zcr_mean

    duration_ms = int(round((nframes * 1000.0) / framerate)) if framerate > 0 else 0
    info = WavInfo(
        nchannels=nchannels,
        sampwidth=sampwidth,
        framerate=framerate,
        nframes=nframes,
        comptype=comptype,
        duration_ms=duration_ms,
        peak=peak,
        rms=rms,
        dc_offset=dc_offset,
        zcr_mean=zcr_mean,
        active_zcr=active_zcr,
        zcr_std=zcr_std,
        rms_dynamic_range=rms_dynamic_range,
    )
    logger.info(
        "WAV inspected: ch=%d sw=%d sr=%d frames=%d dur_ms=%d peak=%d rms=%.1f dc=%d zcr=%.3f active_zcr=%.3f zcr_std=%.3f dyn=%.2f",
        info.nchannels,
        info.sampwidth,
        info.framerate,
        info.nframes,
        info.duration_ms,
        info.peak,
        info.rms,
        info.dc_offset,
        info.zcr_mean,
        info.active_zcr,
        info.zcr_std,
        info.rms_dynamic_range,
    )
    return info


def save_asr_debug_wav(
    wav_bytes: bytes,
    debug_dir: str | Path = "asr_debug",
    info: WavInfo | None = None,
    *,
    stage: str | None = None,
    prefix: str = "asr",
) -> Path | None:
    """Persist an incoming or normalized WAV buffer under asr_debug/ for offline inspection."""
    try:
        out_dir = Path(debug_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        safe_prefix = re.sub(r"[^A-Za-z0-9_-]", "", prefix or "asr") or "asr"
        safe_stage = re.sub(r"[^A-Za-z0-9_-]", "", stage) if stage else ""
        stage_part = f"_{safe_stage}" if safe_stage else ""
        if info is not None:
            name = f"{safe_prefix}_{stamp}{stage_part}_p{info.peak}_sr{info.framerate}.wav"
        else:
            name = f"{safe_prefix}_{stamp}{stage_part or '_raw'}.wav"
        out_path = out_dir / name
        out_path.write_bytes(wav_bytes)
        return out_path
    except OSError as exc:
        logger.warning("Failed to save asr_debug wav: %s", exc)
        return None


def save_asr_debug_pcm(
    wav_bytes: bytes,
    debug_dir: str | Path = "asr_debug",
    info: WavInfo | None = None,
    *,
    stage: str = "pre_gain",
    prefix: str = "pcm",
) -> Path | None:
    """Extract raw PCM payload from a WAV buffer and persist it under asr_debug/."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            raw_frames = wf.readframes(wf.getnframes())
    except (wave.Error, EOFError, struct.error):
        return None
    if not raw_frames:
        return None
    try:
        out_dir = Path(debug_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        safe_prefix = re.sub(r"[^A-Za-z0-9_-]", "", prefix or "pcm") or "pcm"
        safe_stage = re.sub(r"[^A-Za-z0-9_-]", "", stage) if stage else ""
        stage_part = f"_{safe_stage}" if safe_stage else ""
        if info is not None:
            name = f"{safe_prefix}_{stamp}{stage_part}_p{info.peak}_sr{info.framerate}.pcm"
        else:
            name = f"{safe_prefix}_{stamp}{stage_part}.pcm"
        out_path = out_dir / name
        out_path.write_bytes(raw_frames)
        return out_path
    except OSError as exc:
        logger.warning("Failed to save asr_debug pcm: %s", exc)
        return None


def resample_pcm16_mono(
    samples: list[int] | tuple[int, ...],
    src_rate: int,
    dst_rate: int = TARGET_SAMPLE_RATE,
) -> list[int]:
    """Pure-Python PCM16 mono resampler (works across Python 3.11-3.13+ without audioop)."""
    n_in = len(samples)
    if src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate or n_in < 2:
        return list(samples)

    ratio = src_rate / float(dst_rate)
    n_out = max(1, int(round(n_in / ratio)))
    out: list[int] = [0] * n_out
    last_idx = n_in - 1

    if ratio > 1.5:
        # Mild box/triangle anti-aliasing window when downsampling (e.g., 48k/44.1k -> 16k).
        half_win = max(1, int(ratio * 0.5))
        for i in range(n_out):
            center = i * ratio
            lo = max(0, int(center) - half_win)
            hi = min(last_idx, int(center) + half_win)
            acc = 0.0
            w_sum = 0.0
            span = half_win + 1.0
            for j in range(lo, hi + 1):
                w = span - abs(j - center)
                if w > 0.0:
                    acc += samples[j] * w
                    w_sum += w
            val = int(round(acc / w_sum)) if w_sum > 0.0 else samples[min(last_idx, int(center))]
            if val > 32767:
                val = 32767
            elif val < -32768:
                val = -32768
            out[i] = val
        return out

    for i in range(n_out):
        pos = i * ratio
        idx = int(pos)
        if idx >= last_idx:
            out[i] = samples[last_idx]
        else:
            frac = pos - idx
            val = int(round(samples[idx] + (samples[idx + 1] - samples[idx]) * frac))
            if val > 32767:
                val = 32767
            elif val < -32768:
                val = -32768
            out[i] = val
    return out


def _encode_pcm16_mono_wav(samples: list[int] | tuple[int, ...], sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


def _decode_pcm16_mono_wav(wav_bytes: bytes) -> tuple[list[int], int]:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        params = wf.getparams()
        raw_frames = wf.readframes(params.nframes)
    sample_count = len(raw_frames) // 2
    if sample_count <= 0:
        return [], int(params.framerate)
    return list(struct.unpack(f"<{sample_count}h", raw_frames[: sample_count * 2])), int(params.framerate)


def apply_high_pass_pcm16_wav(
    wav_bytes: bytes,
    *,
    cutoff_hz: float = 120.0,
    renormalize: bool = False,
) -> bytes:
    """Apply a mild 1st-order high-pass filter to remove DC drift / AC hum / enclosure rumble."""
    samples, sample_rate = _decode_pcm16_mono_wav(wav_bytes)
    if len(samples) < 16 or sample_rate <= 0:
        return wav_bytes

    rc = 1.0 / (2.0 * math.pi * max(20.0, cutoff_hz))
    dt = 1.0 / float(sample_rate)
    alpha = rc / (rc + dt)

    filtered: list[float] = [0.0] * len(samples)
    prev_y = 0.0
    prev_x = float(samples[0])
    peak_f = 0.0
    for i in range(1, len(samples)):
        x = float(samples[i])
        y = alpha * (prev_y + x - prev_x)
        filtered[i] = y
        ay = -y if y < 0.0 else y
        if ay > peak_f:
            peak_f = ay
        prev_y = y
        prev_x = x

    gain = 1.0
    if renormalize and 40.0 <= peak_f < 10000.0:
        gain = min(4.0, 16000.0 / peak_f)

    out_samples = [
        max(-32768, min(32767, int(round(v * gain))))
        for v in filtered
    ]
    return _encode_pcm16_mono_wav(out_samples, sample_rate)


def prepare_wav_for_stt(
    wav_bytes: bytes,
    *,
    target_rate: int = TARGET_SAMPLE_RATE,
    pad_silence: bool = True,
    debug_dir: str | Path | None = None,
) -> tuple[bytes, WavInfo, float]:
    """Validate WAV, log pre-normalize quality, resample to 16kHz mono if needed, remove DC, boost quiet audio, and pad margins."""
    # LX04 AudioRecord sometimes returns mono-labeled buffers with one dead interleaved
    # channel (even=speech, odd≈0). Repair before ZCR gating so high_zcr_noise_skip does not
    # discard real speech (evidence: 2026-12-05 19:19 live wake).
    wav_bytes, interleave_keep = repair_sparse_interleave_pcm16_mono(wav_bytes)
    info = inspect_wav_bytes(wav_bytes, strict=True)
    if interleave_keep:
        logger.info(
            "Post-interleave-repair WAV quality: keep=%s peak=%d zcr=%.3f active_zcr=%.3f",
            interleave_keep,
            info.peak,
            info.zcr_mean,
            info.active_zcr,
        )
    logger.info(
        "Pre-normalize WAV quality: peak=%d rms=%.1f zcr=%.3f active_zcr=%.3f zcr_std=%.3f dyn=%.2f high_zcr=%s speech_like=%s",
        info.peak,
        info.rms,
        info.zcr_mean,
        info.active_zcr,
        info.zcr_std,
        info.rms_dynamic_range,
        is_high_zcr_noise_wav(info),
        is_speech_like_wav(info),
    )
    if debug_dir is not None:
        save_asr_debug_wav(wav_bytes, debug_dir, info=info, stage="pre_gain")
        save_asr_debug_pcm(wav_bytes, debug_dir, info=info, stage="pre_gain")

    samples, src_rate = _decode_pcm16_mono_wav(wav_bytes)
    if len(samples) < 16:
        return wav_bytes, info, 1.0

    # Remove DC offset
    dc = info.dc_offset
    if dc != 0:
        samples = [max(-32768, min(32767, s - dc)) for s in samples]

    # Resample to 16kHz if device/source rate differs
    if src_rate != target_rate:
        old_len = len(samples)
        samples = resample_pcm16_mono(samples, src_rate, target_rate)
        logger.info(
            "Resampled WAV for STT: %dHz -> %dHz (%d -> %d samples)",
            src_rate,
            target_rate,
            old_len,
            len(samples),
        )

    peak = 0
    for s in samples:
        a = -s if s < 0 else s
        if a > peak:
            peak = a

    gain = 1.0
    if 40 <= peak < 6000 and not is_high_zcr_noise_wav(info):
        candidate = min(80.0, 18000.0 / float(peak))
        if candidate > 1.05:
            gain = candidate
            samples = [
                max(-32768, min(32767, int(round(s * gain))))
                for s in samples
            ]
            logger.info("Normalized quiet PCM WAV peak=%d gain=%.1fx", peak, gain)

    if pad_silence:
        lead = [0] * int(target_rate * 0.15)
        trail = [0] * int(target_rate * 0.25)
        samples = lead + samples + trail

    prepared = _encode_pcm16_mono_wav(samples, target_rate)
    if debug_dir is not None:
        post_info = inspect_wav_bytes(prepared, strict=False)
        save_asr_debug_wav(prepared, debug_dir, info=post_info, stage="post_gain")
    return prepared, info, gain


def _transcribe_http(wav_bytes: bytes, *, url: str, timeout: float = 25.0) -> HostSttResult:
    started = time.perf_counter()
    boundary = f"----lx04stt{uuid.uuid4().hex}"
    model = os.environ.get("LX04_STT_MODEL", "whisper-1").strip() or "whisper-1"
    language = os.environ.get("LX04_STT_LANGUAGE", "zh").strip() or "zh"
    api_key = os.environ.get("LX04_STT_API_KEY", "").strip()

    chunks: list[bytes] = []
    for name, val in (("model", model), ("language", language)):
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{val}\r\n"
            ).encode("utf-8")
        )
    chunks.append(
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="utterance.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8")
    )
    chunks.append(wav_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(chunks)

    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace").strip()

    text = raw
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            text = str(parsed.get("text") or parsed.get("transcript") or "").strip()
    except json.JSONDecodeError:
        text = raw.strip()

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return HostSttResult(text=text, provider="http", elapsed_ms=elapsed_ms, detail=url)


def _transcribe_command(wav_path: Path, *, cmd_template: str, timeout: float = 30.0) -> HostSttResult:
    started = time.perf_counter()
    if "{wav}" in cmd_template:
        rendered = cmd_template.replace("{wav}", str(wav_path))
        args = shlex.split(rendered, posix=os.name != "nt")
    else:
        args = [*shlex.split(cmd_template, posix=os.name != "nt"), str(wav_path)]
    proc = subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit={proc.returncode}").strip()
        raise RuntimeError(f"STT command failed: {err}")
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return HostSttResult(
        text=proc.stdout.strip(),
        provider="command",
        elapsed_ms=elapsed_ms,
        detail=args[0] if args else "",
    )


def _transcribe_windows_sapi(
    wav_path: Path,
    *,
    culture: str | None = None,
    fallback_en: bool = False,
    timeout: float = 20.0,
) -> HostSttResult:
    started = time.perf_counter()
    primary_culture = (culture or os.environ.get("LX04_STT_CULTURE", "zh-CN")).strip() or "zh-CN"
    wav_escaped = str(wav_path).replace("'", "''")
    culture_escaped = primary_culture.replace("'", "''")
    ps_script = (
        "$ErrorActionPreference = 'Stop'; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Add-Type -AssemblyName System.Speech; "
        "$recognizers = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers(); "
        "if (-not $recognizers -or $recognizers.Count -eq 0) { throw 'No Windows SAPI recognizers installed'; } "
        "function Invoke-SapiPass([string]$cult, [string]$file) { "
        "  $chosen = $recognizers | Where-Object { $_.Culture.Name -ieq $cult } | Select-Object -First 1; "
        "  if (-not $chosen) { return ''; } "
        "  $engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($chosen.Culture); "
        "  try { "
        "    $engine.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar)); "
        "    $engine.SetInputToWaveFile($file); "
        "    $parts = New-Object System.Collections.Generic.List[string]; "
        "    while ($true) { "
        "      try { $res = $engine.Recognize(); } catch [System.InvalidOperationException] { break; } "
        "      if ($null -eq $res) { break; } "
        "      if ($res.Text) { $parts.Add($res.Text); } "
        "    } "
        "    return ($parts -join '').Trim(); "
        "  } finally { $engine.Dispose(); } "
        "} "
        f"$wanted = '{culture_escaped}'; "
        f"$file = '{wav_escaped}'; "
        "$first = $recognizers | Where-Object { $_.Culture.Name -ieq $wanted } | Select-Object -First 1; "
        "if (-not $first) { $wanted = ($recognizers | Select-Object -First 1).Culture.Name; } "
        "$txt = Invoke-SapiPass $wanted $file; "
        "Write-Output $txt;"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit={proc.returncode}").strip()
        raise RuntimeError(f"Windows SAPI STT failed: {err}")
    text = proc.stdout.strip()
    detail = primary_culture

    # Strictly gated optional en-US fallback: only accept exact short English whitelist tokens.
    if not text and fallback_en and not primary_culture.lower().startswith("en"):
        en_res = _transcribe_windows_sapi(wav_path, culture="en-US", fallback_en=False, timeout=timeout)
        candidate = en_res.text.strip()
        if candidate and is_short_en_whitelist(candidate):
            text = candidate
            detail = f"{primary_culture}+en_whitelist"
        elif candidate:
            logger.info("Rejected non-whitelist en-US SAPI fallback candidate: %r", candidate)
            detail = f"{primary_culture}+en_rejected"

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return HostSttResult(
        text=text,
        provider="windows_sapi",
        elapsed_ms=elapsed_ms,
        detail=detail,
    )


def normalize_quiet_pcm_wav(wav_bytes: bytes) -> tuple[bytes, float]:
    """Boost low-gain 16-bit PCM WAV (e.g. LX04 VOICE_RECOGNITION peak ~80-500) for STT."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            params = wf.getparams()
            if params.sampwidth != 2 or params.comptype != "NONE":
                return wav_bytes, 1.0
            raw_frames = wf.readframes(params.nframes)
    except (wave.Error, EOFError, struct.error):
        return wav_bytes, 1.0

    sample_count = len(raw_frames) // 2
    if sample_count < 16:
        return wav_bytes, 1.0

    samples = struct.unpack(f"<{sample_count}h", raw_frames[: sample_count * 2])
    dc = sum(samples) // sample_count
    peak = 0
    for s in samples:
        a = abs(s - dc)
        if a > peak:
            peak = a

    if peak < 40 or peak >= 6000:
        return wav_bytes, 1.0

    gain = min(80.0, 18000.0 / float(peak))
    if gain <= 1.05:
        return wav_bytes, 1.0

    boosted = [
        max(-32768, min(32767, int(round((s - dc) * gain))))
        for s in samples
    ]
    out = io.BytesIO()
    with wave.open(out, "wb") as wf:
        wf.setparams(params)
        wf.writeframes(struct.pack(f"<{sample_count}h", *boosted))
    logger.info("Normalized quiet PCM WAV peak=%d gain=%.1fx", peak, gain)
    return out.getvalue(), gain


def transcribe_wav_bytes(wav_bytes: bytes) -> HostSttResult:
    """Transcribe a PCM WAV audio buffer into plain text using the configured host STT backend."""
    prepared_wav, info, gain = prepare_wav_for_stt(
        wav_bytes,
        target_rate=TARGET_SAMPLE_RATE,
        pad_silence=True,
    )

    provider = os.environ.get("LX04_STT_PROVIDER", "auto").strip().lower() or "auto"
    http_url = os.environ.get("LX04_STT_HTTP_URL", "").strip()
    cmd_tpl = os.environ.get("LX04_STT_COMMAND", "").strip()

    if provider == "http" or (provider == "auto" and http_url):
        if not http_url:
            raise RuntimeError("LX04_STT_PROVIDER=http 但未设置 LX04_STT_HTTP_URL。")
        res = _transcribe_http(prepared_wav, url=http_url)
        return HostSttResult(
            text=res.text,
            provider=res.provider,
            elapsed_ms=res.elapsed_ms,
            detail=res.detail,
            wav_info=info,
            gain=gain,
            prepared_wav=prepared_wav if gain > 1.05 else None,
        )

    with tempfile.NamedTemporaryFile(prefix="lx04_asr_", suffix=".wav", delete=False) as tf:
        tf.write(prepared_wav)
        tmp_path = Path(tf.name)

    hp_path: Path | None = None
    try:
        if provider == "command" or (provider == "auto" and cmd_tpl):
            if not cmd_tpl:
                raise RuntimeError("LX04_STT_PROVIDER=command 但未设置 LX04_STT_COMMAND。")
            res = _transcribe_command(tmp_path, cmd_template=cmd_tpl)
            return HostSttResult(
                text=res.text,
                provider=res.provider,
                elapsed_ms=res.elapsed_ms,
                detail=res.detail,
                wav_info=info,
                gain=gain,
                prepared_wav=prepared_wav if gain > 1.05 else None,
            )

        if provider in {"auto", "windows_sapi"} and platform.system().lower() == "windows":
            primary_culture = os.environ.get("LX04_STT_CULTURE", "zh-CN").strip() or "zh-CN"

            # Avoid burning SAPI CPU or hallucinating on silent or high-ZCR noise buffers.
            if info.peak < 20:
                return HostSttResult(
                    text="",
                    provider="windows_sapi",
                    elapsed_ms=0,
                    detail="silence_skip",
                    wav_info=info,
                    gain=gain,
                )
            if is_high_zcr_noise_wav(info):
                logger.info(
                    "Skipping Windows SAPI on high-ZCR noise WAV: peak=%d zcr=%.3f active_zcr=%.3f dyn=%.2f",
                    info.peak,
                    info.zcr_mean,
                    info.active_zcr,
                    info.rms_dynamic_range,
                )
                return HostSttResult(
                    text="",
                    provider="windows_sapi",
                    elapsed_ms=0,
                    detail=f"high_zcr_noise_skip:zcr={info.zcr_mean:.3f}",
                    wav_info=info,
                    gain=gain,
                )

            res1 = _transcribe_windows_sapi(tmp_path, culture=primary_culture, fallback_en=False)
            text1 = filter_zh_stt_text(res1.text, culture=primary_culture)
            if text1:
                return HostSttResult(
                    text=text1,
                    provider=res1.provider,
                    elapsed_ms=res1.elapsed_ms,
                    detail=res1.detail,
                    wav_info=info,
                    gain=gain,
                    second_pass=False,
                    prepared_wav=prepared_wav if gain > 1.05 else None,
                )

            # Second pass: mild 120Hz high-pass filter in primary culture first (no blind en-US fallback).
            hp_wav = apply_high_pass_pcm16_wav(prepared_wav, cutoff_hz=120.0)
            with tempfile.NamedTemporaryFile(prefix="lx04_asr_hp_", suffix=".wav", delete=False) as tf2:
                tf2.write(hp_wav)
                hp_path = Path(tf2.name)
            res2 = _transcribe_windows_sapi(hp_path, culture=primary_culture, fallback_en=False)
            total_ms = res1.elapsed_ms + res2.elapsed_ms
            text2 = filter_zh_stt_text(res2.text, culture=primary_culture)
            if text2:
                return HostSttResult(
                    text=text2,
                    provider=res2.provider,
                    elapsed_ms=total_ms,
                    detail=f"{res2.detail}+hp120",
                    wav_info=info,
                    gain=gain,
                    second_pass=True,
                    prepared_wav=prepared_wav if gain > 1.05 else None,
                )

            # Strictly gated en-US fallback: ONLY when zh-CN returned empty, audio metrics look like speech
            # (low ZCR + speech dynamics), and the en-US candidate is an exact short whitelist word (hi/hello/ok/bye).
            allow_en = os.environ.get("LX04_STT_FALLBACK_EN", "1").strip().lower() not in {"0", "false", "no"}
            if allow_en and not primary_culture.lower().startswith("en") and is_speech_like_wav(info):
                res_en = _transcribe_windows_sapi(hp_path, culture="en-US", fallback_en=False)
                total_ms += res_en.elapsed_ms
                en_candidate = res_en.text.strip()
                if en_candidate and is_short_en_whitelist(en_candidate):
                    return HostSttResult(
                        text=en_candidate,
                        provider=res_en.provider,
                        elapsed_ms=total_ms,
                        detail=f"{primary_culture}+hp120+en_whitelist",
                        wav_info=info,
                        gain=gain,
                        second_pass=True,
                        prepared_wav=prepared_wav if gain > 1.05 else None,
                    )
                if en_candidate:
                    logger.info(
                        "Rejected non-whitelist en-US STT fallback: %r (zcr=%.3f active_zcr=%.3f peak=%d)",
                        en_candidate,
                        info.zcr_mean,
                        info.active_zcr,
                        info.peak,
                    )
                    return HostSttResult(
                        text="",
                        provider=res_en.provider,
                        elapsed_ms=total_ms,
                        detail=f"{primary_culture}+hp120+en_rejected",
                        wav_info=info,
                        gain=gain,
                        second_pass=True,
                        prepared_wav=prepared_wav if gain > 1.05 else None,
                    )

            return HostSttResult(
                text="",
                provider=res2.provider,
                elapsed_ms=total_ms,
                detail=f"{res2.detail}+hp120",
                wav_info=info,
                gain=gain,
                second_pass=True,
                prepared_wav=prepared_wav if gain > 1.05 else None,
            )

        raise RuntimeError(
            "当前宿主机未配置可用的离线/HTTP STT 后端。"
            "在 Windows 上默认使用内置 System.Speech (zh-CN)，其他平台请配置 LX04_STT_HTTP_URL 或 LX04_STT_COMMAND。"
        )
    finally:
        for p in (tmp_path, hp_path):
            if p is not None:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
