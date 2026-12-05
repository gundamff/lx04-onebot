"""Path A tests: AudioSource A/B order, pre/post-gain asr_debug dumps, settle/flush, and quality heuristics."""

from __future__ import annotations

import json
import logging
import math
import random
import re
import struct
import threading
import urllib.request
import wave
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest

from lx04_onebot.asr.host_stt import (
    HostSttResult,
    inspect_wav_bytes,
    is_high_zcr_noise_wav,
    is_speech_like_wav,
    prepare_wav_for_stt,
    transcribe_wav_bytes,
)
from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
HELPER_JAVA = (
    REPO_ROOT
    / "device"
    / "android-webview-kiosk"
    / "app"
    / "src"
    / "main"
    / "java"
    / "io"
    / "github"
    / "gundamff"
    / "lx04onebot"
    / "WakeSpeechHelper.java"
)
APP_BUILD_GRADLE = REPO_ROOT / "device" / "android-webview-kiosk" / "app" / "build.gradle"


def _make_pcm16_wav(samples: list[int], *, sample_rate: int = 16000) -> bytes:
    buf = BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


def test_path_a_wake_speech_helper_source_order_probe_and_settle_markers() -> None:
    """Verify Path A AudioSource A/B order, quick probe, settle/flush, feature flag, and pre/post-gain dumps."""
    gradle_src = APP_BUILD_GRADLE.read_text(encoding="utf-8")
    assert "PATH_A_AUDIO_SOURCE_ORDER" in gradle_src
    assert "UNPROCESSED,VOICE_COMMUNICATION,MIC,DEFAULT,VOICE_RECOGNITION" in gradle_src

    src = HELPER_JAVA.read_text(encoding="utf-8")

    # 1. Feature flag constant documented & wired to BuildConfig
    assert "PATH_A_AUDIO_SOURCE_ORDER" in src
    assert "BuildConfig.PATH_A_AUDIO_SOURCE_ORDER" in src
    assert '"UNPROCESSED,VOICE_COMMUNICATION,MIC,DEFAULT,VOICE_RECOGNITION"' in src
    assert 'System.getenv("PATH_A_AUDIO_SOURCE_ORDER")' in src

    # 2. Default source trial order: UNPROCESSED (API 24+) -> VOICE_COMMUNICATION -> MIC -> DEFAULT -> VOICE_RECOGNITION
    assert "Build.VERSION.SDK_INT >= Build.VERSION_CODES.N" in src
    default_fn_start = src.index("static int[] defaultAudioSourceOrder()")
    default_fn_end = src.index("static int[] resolveAudioSourceOrder(", default_fn_start)
    default_block = src[default_fn_start:default_fn_end]
    order_tokens = [
        "MediaRecorder.AudioSource.UNPROCESSED,",
        "MediaRecorder.AudioSource.VOICE_COMMUNICATION,",
        "MediaRecorder.AudioSource.MIC,",
        "MediaRecorder.AudioSource.DEFAULT,",
        "MediaRecorder.AudioSource.VOICE_RECOGNITION,",
    ]
    positions = [default_block.index(tok) for tok in order_tokens]
    assert positions == sorted(positions), f"Expected AudioSource order {order_tokens}, got positions {positions}"

    # 3. Quick probe logs source + actualRate + peak + zcr on open attempts
    assert "analyzeShortsQuick(" in src
    assert '"AudioRecord probe session="' in src
    assert '" actualRate="' in src
    assert '" peak="' in src
    assert '" zcr="' in src

    # 4. Longer settle after wake + optional brief flush of initial frames
    settle_match = re.search(r"SETTLE_DELAY_MS\s*=\s*(\d+)L", src)
    assert settle_match is not None
    assert int(settle_match.group(1)) >= 200
    assert "INITIAL_FLUSH_FRAMES" in src
    assert '"AudioRecord flush session="' in src

    # 5. Pre-gain quality logged AND pre-gain PCM/WAV dumped BEFORE normalize; post-gain dumped AFTER normalize
    pre_quality_idx = src.index('"AudioRecord quality pre_gain session="')
    pre_dump_idx = src.index('dumpDebugAudio(activity, mySession, opened.sourceName, "pre_gain", chosenPcm, preGainWav)')
    norm_idx = src.index("normalizeQuietPcm16InPlace(chosenPcm)")
    post_quality_idx = src.index('"AudioRecord quality post_gain session="')
    post_dump_idx = src.index("dumpDebugWav(activity, mySession, opened.sourceName, wav)")
    assert pre_quality_idx < pre_dump_idx < norm_idx < post_quality_idx < post_dump_idx

    # 6. Pre-gain raw PCM + WAV written into asr_debug
    assert 'getExternalFilesDir("asr_debug")' in src
    assert 'last_" + safeStage + ".pcm"' in src
    assert 'last_" + safeStage + ".wav"' in src

    # 7. Diagnostic headers forwarded to /api/asr/chat
    assert '"X-Audio-Source"' in src
    assert '"X-Pre-Gain-Peak"' in src
    assert '"X-Pre-Gain-Zcr"' in src


def test_path_a_quality_heuristic_pre_and_post_gain_separation(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """High-ZCR (~0.5) noise is rejected & unboosted; speech-like (zcr 0.03-0.09) boosts cleanly and dumps pre+post."""
    # 1. Device-like high-ZCR white noise (zcr ~ 0.5)
    rng = random.Random(42)
    noise_samples = [max(-160, min(160, int(rng.gauss(0, 32)))) for _ in range(16000 * 2)]
    noise_wav = _make_pcm16_wav(noise_samples, sample_rate=16000)
    noise_info = inspect_wav_bytes(noise_wav, strict=True)
    assert 0.40 <= noise_info.zcr_mean <= 0.60
    assert is_high_zcr_noise_wav(noise_info) is True
    assert is_speech_like_wav(noise_info) is False

    _, _, noise_gain = prepare_wav_for_stt(noise_wav, pad_silence=False)
    assert noise_gain == 1.0

    # 2. Speech-like quiet waveform (voiced 240Hz-420Hz syllables + pauses -> zcr ~ 0.03-0.09, high dyn range)
    sr = 16000
    speech_samples: list[int] = []
    for seg in range(6):
        if seg % 2 == 0:
            speech_samples.extend([0] * (sr // 4))
        else:
            freq = 240.0 + seg * 35.0
            for i in range(sr // 3):
                env = math.sin(math.pi * i / (sr // 3))
                val = int(round(220.0 * env * math.sin(2.0 * math.pi * freq * i / sr)))
                speech_samples.append(val)
    speech_wav = _make_pcm16_wav(speech_samples, sample_rate=sr)
    pre_info = inspect_wav_bytes(speech_wav, strict=True)
    assert 0.02 <= pre_info.zcr_mean <= 0.12
    assert is_high_zcr_noise_wav(pre_info) is False
    assert is_speech_like_wav(pre_info) is True

    debug_dir = tmp_path / "asr_debug"
    with caplog.at_level(logging.INFO, logger="lx04_onebot.asr.host_stt"):
        prepared, info, gain = prepare_wav_for_stt(speech_wav, pad_silence=False, debug_dir=debug_dir)

    assert info.peak == pre_info.peak
    assert gain > 10.0
    post_info = inspect_wav_bytes(prepared, strict=True)
    assert post_info.peak > 10000
    assert 0.02 <= post_info.zcr_mean <= 0.12

    # Pre-normalize quality must be logged BEFORE normalization gain message
    msgs = [rec.getMessage() for rec in caplog.records]
    pre_log_idx = next(i for i, m in enumerate(msgs) if "Pre-normalize WAV quality:" in m)
    norm_log_idx = next(i for i, m in enumerate(msgs) if "Normalized quiet PCM WAV" in m)
    assert pre_log_idx < norm_log_idx

    # Both pre_gain (WAV + PCM) and post_gain WAV dumped to debug_dir
    assert len(list(debug_dir.glob("*_pre_gain_*.wav"))) == 1
    assert len(list(debug_dir.glob("*_pre_gain_*.pcm"))) == 1
    assert len(list(debug_dir.glob("*_post_gain_*.wav"))) == 1


def test_path_a_server_logs_device_audio_headers_and_dumps_pre_and_post_gain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/asr/chat records Android diagnostic headers and dumps raw PCM + post-gain WAV when boosted."""
    debug_dir = tmp_path / "asr_debug"
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
        asr_debug_dir=debug_dir,
    )
    runtime.config = replace(
        runtime.config,
        onebot=replace(runtime.config.onebot, mode="mock"),
        tts=replace(runtime.config.tts, provider="wav_fallback", output_dir=str(tmp_path / "audio"), play_audio=False),
    )

    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        quiet_wav = _make_pcm16_wav(
            [0] * 1600 + [int(220 * math.sin(2.0 * math.pi * 320.0 * i / 16000.0)) for i in range(4800)],
            sample_rate=16000,
        )
        boosted_wav, info, gain = prepare_wav_for_stt(quiet_wav, pad_silence=False)
        assert gain > 10.0

        monkeypatch.setattr(
            "lx04_onebot.web.runtime.transcribe_wav_bytes",
            lambda _wav: HostSttResult(
                text="今天天气怎么样",
                provider="windows_sapi",
                elapsed_ms=25,
                detail="zh-CN",
                wav_info=info,
                gain=gain,
                prepared_wav=boosted_wav,
            ),
        )

        req = urllib.request.Request(
            f"{base}/api/asr/chat",
            data=quiet_wav,
            headers={
                "Content-Type": "audio/wav",
                "X-Play-Host-Speaker": "false",
                "X-Audio-Source": "UNPROCESSED",
                "X-Audio-Sample-Rate": "16000",
                "X-Pre-Gain-Peak": "220",
                "X-Pre-Gain-Zcr": "0.0410",
                "X-Applied-Gain": "25.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            assert resp.status == 200
            body = json.loads(resp.read().decode("utf-8"))

        assert body["handled"] is True
        assert body["user_text"] == "今天天气怎么样"
        assert len(list(debug_dir.glob("asr_*.wav"))) == 1
        assert len(list(debug_dir.glob("pcm_*_pre_gain_*.pcm"))) == 1
        assert len(list(debug_dir.glob("post_*_post_gain_*.wav"))) == 1

        stt_logs = [entry["message"] for entry in runtime.get_logs() if "[Host STT/windows_sapi]" in entry["message"]]
        assert stt_logs
        line = stt_logs[-1]
        assert "dev_src=UNPROCESSED" in line
        assert "dev_sr=16000" in line
        assert "dev_pre_peak=220" in line
        assert "dev_pre_zcr=0.0410" in line
        assert "dev_gain=25.0" in line
        assert "post_gain_saved=" in line
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        runtime.close()


def test_path_a_no_unrequested_whisper_unless_http_url_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without LX04_STT_HTTP_URL, high-ZCR noise skips SAPI cleanly and never invokes HTTP Whisper."""
    monkeypatch.delenv("LX04_STT_HTTP_URL", raising=False)
    monkeypatch.delenv("LX04_STT_COMMAND", raising=False)
    monkeypatch.setenv("LX04_STT_PROVIDER", "auto")
    monkeypatch.setattr("lx04_onebot.asr.host_stt.platform.system", lambda: "Windows")

    http_called = False

    def _fail_http(*args, **kwargs):
        nonlocal http_called
        http_called = True
        raise AssertionError("HTTP STT must not run when LX04_STT_HTTP_URL is unset")

    monkeypatch.setattr("lx04_onebot.asr.host_stt._transcribe_http", _fail_http)

    rng = random.Random(99)
    noise_wav = _make_pcm16_wav([max(-140, min(140, int(rng.gauss(0, 28)))) for _ in range(16000 * 2)])
    res = transcribe_wav_bytes(noise_wav)
    assert res.text == ""
    assert res.provider == "windows_sapi"
    assert "high_zcr_noise_skip" in res.detail
    assert http_called is False
