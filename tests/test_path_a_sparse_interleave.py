"""Regression: LX04 live wake WAV sparse-interleave repair (2026-12-05 19:19)."""

from __future__ import annotations

from pathlib import Path

import pytest

from lx04_onebot.asr.host_stt import (
    detect_sparse_interleave_channel,
    inspect_wav_bytes,
    is_high_zcr_noise_wav,
    prepare_wav_for_stt,
    repair_sparse_interleave_pcm16_mono,
    _decode_pcm16_mono_wav,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "asr_20261205_191904_521_p3771_sr16000.wav"


@pytest.mark.skipif(not FIXTURE.exists(), reason="live wake fixture missing")
def test_live_wake_wav_is_sparse_interleaved_even_channel() -> None:
    raw = FIXTURE.read_bytes()
    before = inspect_wav_bytes(raw, strict=True)
    assert before.zcr_mean >= 0.42
    assert is_high_zcr_noise_wav(before)

    samples, _rate = _decode_pcm16_mono_wav(raw)
    assert detect_sparse_interleave_channel(samples) == "even"

    repaired, which = repair_sparse_interleave_pcm16_mono(raw)
    assert which == "even"
    after = inspect_wav_bytes(repaired, strict=True)
    assert after.zcr_mean < 0.25
    assert not is_high_zcr_noise_wav(after)
    # Duration halves when dropping dead channel at same sample rate.
    assert after.duration_ms == pytest.approx(before.duration_ms / 2.0, rel=0.05)


@pytest.mark.skipif(not FIXTURE.exists(), reason="live wake fixture missing")
def test_prepare_wav_repairs_before_zcr_gate() -> None:
    raw = FIXTURE.read_bytes()
    prepared, info, _gain = prepare_wav_for_stt(raw, pad_silence=False)
    assert info.zcr_mean < 0.25
    assert not is_high_zcr_noise_wav(info)
    # Prepared buffer itself must also look speech-like on ZCR.
    prepared_info = inspect_wav_bytes(prepared, strict=False)
    assert prepared_info.zcr_mean < 0.30