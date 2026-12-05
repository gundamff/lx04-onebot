"""Pure-stdlib real 5-band PCM audio spectrum envelope extractor for WAV TTS playback.

Computes honest per-frame (50ms / 20fps) 5-band speech spectrum energy directly
from the synthesized PCM samples. Silent audio or noise below the silence gate
produces strictly [0.0, 0.0, 0.0, 0.0, 0.0] — never decorative/random motion.
"""

from __future__ import annotations

import math
import struct
import wave
from io import BytesIO
from pathlib import Path
from typing import Any

# Five speech-oriented frequency bands (Hz), mapped left-to-right across the 5 orb bars:
# low chest/fundamental -> low-mid -> core vocal formant -> upper formant -> sibilance/air.
SPECTRUM_BAND_CENTERS_HZ: tuple[float, ...] = (220.0, 520.0, 1050.0, 2100.0, 3600.0)
DEFAULT_FRAME_MS = 50
SILENCE_RMS_GATE = 0.005  # ~ -46 dBFS; below this every band is strictly 0.0


def _decode_pcm_mono_float(raw_frames: bytes, *, nchannels: int, sampwidth: int) -> list[float]:
    """Decode interleaved PCM WAV frames into normalized mono floats in [-1.0, 1.0]."""
    if not raw_frames or nchannels <= 0:
        return []
    frame_stride = nchannels * sampwidth
    total_frames = len(raw_frames) // frame_stride
    if total_frames <= 0:
        return []

    out: list[float] = [0.0] * total_frames
    if sampwidth == 2:
        total_samples = total_frames * nchannels
        unpacked = struct.unpack_from(f"<{total_samples}h", raw_frames, 0)
        inv = 1.0 / 32768.0
        if nchannels == 1:
            for i in range(total_frames):
                out[i] = unpacked[i] * inv
        else:
            inv_ch = inv / nchannels
            for i in range(total_frames):
                base = i * nchannels
                acc = 0
                for c in range(nchannels):
                    acc += unpacked[base + c]
                out[i] = acc * inv_ch
    elif sampwidth == 1:
        inv = 1.0 / 128.0
        if nchannels == 1:
            for i in range(total_frames):
                out[i] = (raw_frames[i] - 128) * inv
        else:
            inv_ch = inv / nchannels
            for i in range(total_frames):
                base = i * nchannels
                acc = 0
                for c in range(nchannels):
                    acc += raw_frames[base + c] - 128
                out[i] = acc * inv_ch
    elif sampwidth == 4:
        total_samples = total_frames * nchannels
        unpacked = struct.unpack_from(f"<{total_samples}i", raw_frames, 0)
        inv = 1.0 / 2147483648.0
        inv_ch = inv / nchannels
        for i in range(total_frames):
            base = i * nchannels
            acc = 0
            for c in range(nchannels):
                acc += unpacked[base + c]
            out[i] = acc * inv_ch
    elif sampwidth == 3:
        inv = 1.0 / 8388608.0
        inv_ch = inv / nchannels
        for i in range(total_frames):
            base = i * frame_stride
            acc = 0
            for c in range(nchannels):
                off = base + c * 3
                val = raw_frames[off] | (raw_frames[off + 1] << 8) | (raw_frames[off + 2] << 16)
                if val & 0x800000:
                    val -= 0x1000000
                acc += val
            out[i] = acc * inv_ch
    else:
        return []
    return out


def _goertzel_magnitude(samples: list[float], start: int, length: int, coeff: float) -> float:
    """Compute normalized Goertzel single-bin amplitude magnitude for samples[start:start+length]."""
    if length <= 0:
        return 0.0
    s_prev = 0.0
    s_prev2 = 0.0
    end = start + length
    for idx in range(start, end):
        s = samples[idx] + coeff * s_prev - s_prev2
        s_prev2 = s_prev
        s_prev = s
    power = s_prev2 * s_prev2 + s_prev * s_prev - coeff * s_prev * s_prev2
    if power <= 0.0:
        return 0.0
    return (2.0 * math.sqrt(power)) / length


def extract_wav_spectrum_from_bytes(
    wav_bytes: bytes,
    *,
    frame_ms: int = DEFAULT_FRAME_MS,
    band_centers_hz: tuple[float, ...] = SPECTRUM_BAND_CENTERS_HZ,
) -> dict[str, Any]:
    """Compute a real 5-band audio spectrum envelope from PCM WAV bytes.

    Returns a JSON-serializable dict with:
      - frame_ms, fps, sample_rate, duration_ms, peak_rms, active_frame_ratio
      - frames: list of [b0, b1, b2, b3, b4] floats in [0.0, 1.0]
    """
    frame_ms = max(20, min(200, int(frame_ms)))
    with wave.open(BytesIO(wav_bytes), "rb") as wf:
        nchannels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        nframes = wf.getnframes()
        raw_frames = wf.readframes(nframes)

    if framerate <= 0 or nframes <= 0:
        return {
            "frame_ms": frame_ms,
            "fps": round(1000.0 / frame_ms, 2),
            "sample_rate": framerate,
            "duration_ms": 0,
            "peak_rms": 0.0,
            "active_frame_ratio": 0.0,
            "bands": len(band_centers_hz),
            "frames": [],
        }

    samples = _decode_pcm_mono_float(raw_frames, nchannels=nchannels, sampwidth=sampwidth)
    duration_ms = int(round((len(samples) / float(framerate)) * 1000.0))
    hop = max(1, int(round(framerate * (frame_ms / 1000.0))))

    # Precompute Goertzel coefficients for each band (clamped below Nyquist).
    nyquist_safe = framerate * 0.45
    coeffs: list[float] = []
    for hz in band_centers_hz:
        eff_hz = min(hz, nyquist_safe)
        omega = 2.0 * math.pi * eff_hz / float(framerate)
        coeffs.append(2.0 * math.cos(omega))

    frames_out: list[list[float]] = []
    peak_rms = 0.0
    active_count = 0

    for start in range(0, len(samples), hop):
        length = min(hop, len(samples) - start)
        if length <= 0:
            break
        # Remove per-frame DC offset and measure honest RMS amplitude.
        mean = sum(samples[start : start + length]) / length
        sq_sum = 0.0
        centered = [0.0] * length
        for i in range(length):
            v = samples[start + i] - mean
            centered[i] = v
            sq_sum += v * v
        rms = math.sqrt(sq_sum / length)
        if rms > peak_rms:
            peak_rms = rms

        if rms < SILENCE_RMS_GATE:
            frames_out.append([0.0] * len(coeffs))
            continue

        active_count += 1
        # Honest amplitude envelope relative to normal speech level (never boosts silence).
        amp_norm = min(1.0, max(0.0, (rms - SILENCE_RMS_GATE) / 0.16))
        amp_env = amp_norm ** 0.68

        # Analyze each frequency band (plus slight neighbor sub-bin average for smooth formant capture).
        raw_mags = [_goertzel_magnitude(centered, 0, length, c) for c in coeffs]
        max_mag = max(raw_mags) if raw_mags else 0.0
        bands: list[float] = []
        for idx, mag in enumerate(raw_mags):
            # Blend absolute band strength and relative spectral shape so different
            # syllables animate distinct bars while preserving true loudness dynamics.
            rel = (mag / max_mag) if max_mag > 1e-6 else 0.0
            abs_band = min(1.0, (mag / 0.09) ** 0.7) if mag > 1e-6 else 0.0
            level = amp_env * (0.28 + 0.44 * rel + 0.36 * abs_band)
            level = max(0.0, min(1.0, level))
            bands.append(round(level, 3))
        frames_out.append(bands)

    active_ratio = (active_count / float(len(frames_out))) if frames_out else 0.0
    return {
        "frame_ms": frame_ms,
        "fps": round(1000.0 / frame_ms, 2),
        "sample_rate": framerate,
        "duration_ms": duration_ms,
        "peak_rms": round(peak_rms, 4),
        "active_frame_ratio": round(active_ratio, 3),
        "bands": len(band_centers_hz),
        "frames": frames_out,
    }


def extract_wav_spectrum_file(path: str | Path, *, frame_ms: int = DEFAULT_FRAME_MS) -> dict[str, Any]:
    """Extract a real 5-band audio spectrum envelope from a WAV file on disk."""
    wav_path = Path(path)
    return extract_wav_spectrum_from_bytes(wav_path.read_bytes(), frame_ms=frame_ms)
