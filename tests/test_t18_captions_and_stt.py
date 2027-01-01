"""Tests for T-18: sticky tavern caption lifecycle fixes, bridge guards, and LX04 STT pipeline."""

from __future__ import annotations

import asyncio
import json
import math
import platform
import random
import shutil
import struct
import subprocess
import sys
import threading
import urllib.request
import wave
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.asr.host_stt import (
    HostSttResult,
    apply_high_pass_pcm16_wav,
    filter_zh_stt_text,
    inspect_wav_bytes,
    is_high_zcr_noise_wav,
    is_mostly_ascii_latin,
    is_short_en_whitelist,
    is_speech_like_wav,
    prepare_wav_for_stt,
    transcribe_wav_bytes,
)
from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge  # noqa: E402


def _make_pcm16_wav(
    samples: list[int],
    *,
    sample_rate: int = 16000,
    nchannels: int = 1,
    sampwidth: int = 2,
) -> bytes:
    buf = BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(nchannels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        if sampwidth == 2:
            wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
        else:
            wf.writeframes(bytes(samples))
    return buf.getvalue()


def _http_json(url: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json; charset=utf-8"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_caption_clear_on_listening_and_stt_empty_with_asr_debug_dump(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stale history[0].user_text must NOT stick after new listening or stt_empty; WAV is dumped to asr_debug/."""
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
        # 1. Seed history[0] with an earlier turn
        code, res1 = _http_json(f"{base}/api/chat", {"text": "上一轮历史提问", "play_on_host_speaker": False})
        assert code == 200 and res1["handled"] is True
        _, snap1 = _http_json(f"{base}/api/orb")
        assert snap1["caption_user"] == "上一轮历史提问"
        assert snap1["user_text"] == "上一轮历史提问"
        assert snap1["history"][0]["user_text"] == "上一轮历史提问"

        # 2. New wake enters listening -> user caption cleared on /api/orb even though history[0] remains
        code, snap_listen = _http_json(
            f"{base}/api/orb/state",
            {"state": "listening", "subtitle": "我在", "clear_captions": True},
        )
        assert code == 200
        assert snap_listen["orb_state"] == "listening"
        assert snap_listen["caption_user"] == ""
        assert snap_listen["user_text"] == ""
        assert snap_listen["subtitle"] == "我在"
        assert snap_listen["caption_ai"] == "我在"
        assert snap_listen["history"][0]["user_text"] == "上一轮历史提问"

        # 3. Audio upload returns empty STT -> captions cleared/marked stt_empty, WAV dumped, log has metadata
        monkeypatch.setattr(
            "lx04_onebot.web.runtime.transcribe_wav_bytes",
            lambda wav, *, secrets_file: HostSttResult(text="", provider="mock_stt", elapsed_ms=15),
        )
        wav = _make_pcm16_wav([0, 320, -320, 0] * 1000, sample_rate=16000)
        req = urllib.request.Request(
            f"{base}/api/asr/chat",
            data=wav,
            headers={"Content-Type": "audio/wav", "X-Play-Host-Speaker": "false"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            assert resp.status == 200
            asr_res = json.loads(resp.read().decode("utf-8"))

        assert asr_res["handled"] is False
        assert asr_res["reply_source"] == "stt_empty"
        assert asr_res["user_text"] == ""
        assert asr_res["reply_text"] == "没听清，请再说一次"
        assert asr_res["asr_debug_path"]

        saved_files = list(debug_dir.glob("asr_*.wav"))
        assert len(saved_files) == 1
        assert saved_files[0].read_bytes()[:4] == b"RIFF"

        _, snap_err = _http_json(f"{base}/api/orb")
        assert snap_err["orb_state"] == "error"
        assert snap_err["caption_user"] == ""
        assert snap_err["user_text"] == ""
        assert snap_err["caption_ai"] == "没听清，请再说一次"
        assert snap_err["last_turn_source"] == "stt_empty"

        # Verify serve logs include metadata line: [Host STT/...] bytes= peak= sr= text=
        logs = [entry["message"] for entry in runtime.get_logs()]
        stt_logs = [m for m in logs if "[Host STT/mock_stt]" in m]
        assert stt_logs
        assert "bytes=" in stt_logs[-1]
        assert "peak=320" in stt_logs[-1]
        assert "sr=16000" in stt_logs[-1]
        assert "text=''" in stt_logs[-1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        runtime.close()


def test_frontend_update_dialog_captions_never_resurrects_stale_history() -> None:
    """Verify app.js updateDialogCaptionsFromOrb clears #orbUserLine on listening/thinking/error/stt_empty."""
    app_js = (REPO_ROOT / "src" / "lx04_onebot" / "web" / "static" / "app.js").read_text(encoding="utf-8")
    assert "function clearDialogCaptions()" in app_js
    assert 'if (st === "listening")' in app_js
    assert 'else if (st === "thinking")' in app_js
    assert 'else if (st === "error" || lastSource === "stt_empty")' in app_js

    node = shutil.which("node")
    if node:
        # Execute the real updateDialogCaptionsFromOrb logic inside Node with mock DOM elements.
        start_idx = app_js.index("/* === mode2 dialog captions + orb poll")
        end_idx = app_js.index("var _orbPollTimer = null;", start_idx)
        snippet = app_js[start_idx:end_idx] + "\n})();"
        test_js = (
            "const els = {\n"
            "  orbUserLine: { textContent: '旧酒馆字幕', hidden: false, setAttribute(k){if(k==='hidden')this.hidden=true;}, removeAttribute(k){if(k==='hidden')this.hidden=false;} },\n"
            "  orbAiLine: { textContent: '旧回复', hidden: false, setAttribute(k){if(k==='hidden')this.hidden=true;}, removeAttribute(k){if(k==='hidden')this.hidden=false;} },\n"
            "};\n"
            "global.document = { getElementById: (id) => els[id] || null };\n"
            "global.window = { Lx04WebApp: {} };\n"
            + snippet
            + "\nconst fn = window.Lx04WebApp.updateDialogCaptionsFromOrb;\n"
            "const staleHist = [{ user_text: '打开电脑上的酒馆（已在电脑尝试启动 DSH 酒馆）', reply_text: '好的' }];\n"
            "// 1. listening with stale history -> user line must be cleared & hidden\n"
            "fn({ orb_state: 'listening', subtitle: '我在', history: staleHist });\n"
            "if (els.orbUserLine.textContent !== '' || !els.orbUserLine.hidden) throw new Error('listening leaked user line');\n"
            "if (els.orbAiLine.textContent !== '我在') throw new Error('listening ai line wrong');\n"
            "// 2. thinking without explicit user_text -> user line stays cleared\n"
            "fn({ orb_state: 'thinking', subtitle: '正在识别语音…', user_text: '', history: staleHist });\n"
            "if (els.orbUserLine.textContent !== '' || !els.orbUserLine.hidden) throw new Error('thinking leaked user line');\n"
            "// 3. error / stt_empty -> user line stays cleared, AI shows 没听清\n"
            "fn({ orb_state: 'error', subtitle: '没听清，请再说一次', user_text: '', last_turn_source: 'stt_empty', history: staleHist });\n"
            "if (els.orbUserLine.textContent !== '' || !els.orbUserLine.hidden) throw new Error('stt_empty leaked user line');\n"
            "if (els.orbAiLine.textContent !== '没听清，请再说一次') throw new Error('stt_empty ai line wrong');\n"
            "// 4. completed turn with explicit caption_user/caption_ai -> both displayed\n"
            "fn({ orb_state: 'idle', caption_user: '今天天气怎么样', caption_ai: '今天晴', history: staleHist });\n"
            "if (els.orbUserLine.textContent !== '今天天气怎么样' || els.orbUserLine.hidden) throw new Error('completed user wrong');\n"
            "if (els.orbAiLine.textContent !== '今天晴' || els.orbAiLine.hidden) throw new Error('completed ai wrong');\n"
            "console.log('JS_CAPTION_OK');\n"
        )
        proc = subprocess.run([node, "-e", test_js], capture_output=True, text=True, check=True, timeout=10)
        assert "JS_CAPTION_OK" in proc.stdout


def test_bridge_clears_captions_before_adb_and_tavern_only_on_match(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bridge clears orb captions on WON before ADB start; maybe_open_tavern only fires on matching text."""
    fake_dsh = tmp_path / "start-dsh.ps1"
    fake_dsh.write_text("# mock dsh script\n", encoding="utf-8")
    monkeypatch.setattr(device_wake_bridge, "DSH_START", fake_dsh)

    popen_calls: list[list[str]] = []
    monkeypatch.setattr(
        device_wake_bridge.subprocess,
        "Popen",
        lambda cmd, **kwargs: popen_calls.append(list(cmd)),
    )

    # Non-matching text must NEVER launch DSH
    assert device_wake_bridge.maybe_open_tavern("") is False
    assert device_wake_bridge.maybe_open_tavern("今天天气怎么样") is False
    assert device_wake_bridge.maybe_open_tavern("现在几点了") is False
    assert popen_calls == []

    # Matching text launches DSH (mocked)
    assert device_wake_bridge.maybe_open_tavern("打开电脑上的酒馆") is True
    assert len(popen_calls) == 1

    # Verify show_orb clears orb captions BEFORE running adb am start
    events: list[str] = []
    posted_payloads: list[tuple[str, dict[str, Any]]] = []

    def fake_api_json(path: str, payload: dict[str, Any] | None = None, *, api_base: str | None = None) -> dict[str, Any]:
        events.append(f"api:{path}:{payload.get('state') if payload else ''}")
        posted_payloads.append((path, dict(payload or {})))
        if path == "/api/chat":
            return {"handled": True, "reply_source": "mock", "reply_text": "回复内容"}
        return {"ok": True}

    monkeypatch.setattr(device_wake_bridge, "api_json", fake_api_json)
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: events.append(f"adb:{args[0]}"))
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)

    device_wake_bridge.show_orb(use_adb=True, api_base="http://127.0.0.1:8875")
    assert events[0] == "api:/api/orb/state:listening"
    assert events[1] == "adb:shell"
    assert posted_payloads[0][1]["clear_captions"] is True
    assert posted_payloads[0][1]["user_text"] == ""

    # Verify handle_query with normal text sends clean payload without tavern suffix
    popen_calls.clear()
    posted_payloads.clear()
    device_wake_bridge.handle_query(
        "今天天气怎么样",
        use_adb=False,
        schedule_hangup=False,
        api_base="http://127.0.0.1:8875",
        bypass_dedup=True,
    )
    assert popen_calls == []
    chat_payloads = [p for path, p in posted_payloads if path == "/api/chat"]
    assert len(chat_payloads) == 1
    assert chat_payloads[0]["text"] == "今天天气怎么样"
    assert "酒馆" not in chat_payloads[0]["text"]


def test_android_wake_speech_helper_t18_fixes() -> None:
    """Verify Android WakeSpeechHelper clears captions, prefers MIC, logs rate, resamples, dumps, and checks quality."""
    helper_path = (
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
    src = helper_path.read_text(encoding="utf-8")

    # 1. MIC preferred before VOICE_RECOGNITION
    mic_idx = src.index("MediaRecorder.AudioSource.MIC,")
    vr_idx = src.index("MediaRecorder.AudioSource.VOICE_RECOGNITION,")
    assert mic_idx < vr_idx

    # 2. Sample rate logged + resampling + debug dump + speech quality + longer pre-roll/silence
    assert "rec.getSampleRate()" in src
    assert "resamplePcm16Mono(" in src
    assert "dumpDebugWav(" in src
    assert "analyzeSpeechQuality(" in src
    assert "PRE_ROLL_FRAMES = 8" in src
    assert "SILENCE_STOP_FRAMES = 18" in src

    # 3. eval() clears and hides #orbUserLine and #orbAiLine when empty, and start() syncs server clear
    assert "else{u.textContent='';u.setAttribute('hidden','');}" in src
    assert "else{a.textContent='';a.setAttribute('hidden','');}" in src
    assert "postOrbStateAsync(" in src

    # 4. High-ZCR noise rejected (zcrMean > 0.35 -> likelySpeech=false), never uploaded despite low VAD
    assert "QUALITY_MAX_ZCR_MEAN = 0.35" in src
    assert "activeZcr" in src
    assert "rejectLowVadNoise" in src
    assert "rejectLowPeakNonSpeech" in src
    assert '"high_zcr_noise"' in src
    assert 'postOrbStateAsync(mySession, origin, "error", "没听清，请再说一次", "", true, "stt_empty")' in src


def test_host_stt_wav_validation_resampling_and_high_pass() -> None:
    """Validate WAV header checks, 48kHz->16kHz resampling, and 120Hz high-pass attenuation of 50Hz hum."""
    # Invalid headers / formats rejected
    with pytest.raises(ValueError):
        inspect_wav_bytes(b"NOT_A_WAV" * 10, strict=True)
    stereo_wav = _make_pcm16_wav([0, 0] * 100, sample_rate=16000, nchannels=2)
    with pytest.raises(ValueError):
        inspect_wav_bytes(stereo_wav, strict=True)
    eight_bit_wav = _make_pcm16_wav([128] * 200, sample_rate=16000, nchannels=1, sampwidth=1)
    with pytest.raises(ValueError):
        inspect_wav_bytes(eight_bit_wav, strict=True)

    # 48kHz mono PCM16 resampled cleanly to 16kHz
    samples_48k = [int(400 * math.sin(2.0 * math.pi * 440.0 * i / 48000.0)) for i in range(4800)]
    wav_48k = _make_pcm16_wav(samples_48k, sample_rate=48000)
    prepared, info, gain = prepare_wav_for_stt(wav_48k, target_rate=16000, pad_silence=False)
    assert info.framerate == 48000
    assert info.nchannels == 1
    assert info.sampwidth == 2
    assert gain > 10.0
    out_info = inspect_wav_bytes(prepared, strict=True)
    assert out_info.framerate == 16000
    assert abs(out_info.nframes - 1600) <= 2

    # High-pass filter strongly attenuates 50Hz hum vs 1kHz speech-band signal
    hum_50hz = _make_pcm16_wav(
        [int(12000 * math.sin(2.0 * math.pi * 50.0 * i / 16000.0)) for i in range(16000)],
        sample_rate=16000,
    )
    tone_1khz = _make_pcm16_wav(
        [int(12000 * math.sin(2.0 * math.pi * 1000.0 * i / 16000.0)) for i in range(16000)],
        sample_rate=16000,
    )
    hum_hp = inspect_wav_bytes(apply_high_pass_pcm16_wav(hum_50hz, cutoff_hz=120.0))
    tone_hp = inspect_wav_bytes(apply_high_pass_pcm16_wav(tone_1khz, cutoff_hz=120.0))
    assert hum_hp.rms < tone_hp.rms * 0.6


@pytest.mark.skipif(platform.system().lower() != "windows", reason="Windows SAPI STT matrix test")
def test_windows_sapi_attenuated_stt_matrix(tmp_path: Path) -> None:
    """Attenuated TTS matrix: 今天天气怎么样 / 现在几点了 / 你好 / ok transcribe; silence & high-ZCR noise stay empty."""
    from lx04_onebot.config import TTSConfig
    from lx04_onebot.tts.system_tts import SystemTTSProvider

    async def _synth(phrase: str) -> bytes:
        tts = SystemTTSProvider(
            TTSConfig(provider="system_tts", output_dir=str(tmp_path), play_audio=False, save_audio=True)
        )
        res = await tts.speak(phrase)
        assert res and res.audio_path
        raw = Path(res.audio_path).read_bytes()
        with wave.open(BytesIO(raw), "rb") as wf:
            params = wf.getparams()
            frames = wf.readframes(wf.getnframes())
        samples = struct.unpack(f"<{len(frames) // 2}h", frames)
        orig_peak = max(1, max(abs(s) for s in samples))
        scale = 250.0 / orig_peak
        quiet = [max(-32768, min(32767, int(s * scale))) for s in samples]
        buf = BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setparams(params)
            wf.writeframes(struct.pack(f"<{len(quiet)}h", *quiet))
        return buf.getvalue()

    for phrase in ("今天天气怎么样", "现在几点了", "你好", "ok"):
        attenuated_wav = asyncio.run(_synth(phrase))
        res = transcribe_wav_bytes(attenuated_wav)
        assert res.provider == "windows_sapi"
        assert len(res.text.strip()) >= 2, f"STT failed on attenuated {phrase!r}: {res}"

    # Pure silence must never be treated as recognized speech
    sil = _make_pcm16_wav([0] * 16000, sample_rate=16000)
    sil_res = transcribe_wav_bytes(sil)
    assert sil_res.text.strip() == ""

    # Quiet-room high-ZCR white noise (zcrMean~0.49, peak~110-140) must NEVER produce en-US hallucinations
    rng = random.Random(20261205)
    noise_samples = [max(-140, min(140, int(rng.gauss(0, 26)))) for _ in range(16000 * 3)]
    noise_wav = _make_pcm16_wav(noise_samples, sample_rate=16000)
    noise_res = transcribe_wav_bytes(noise_wav)
    assert noise_res.text.strip() == ""
    assert "high_zcr_noise_skip" in noise_res.detail


def test_host_stt_rejects_high_zcr_noise_and_gates_en_us_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """High-ZCR noise skips boost/STT; en-US fallback only accepts short whitelist on speech-like audio."""
    # 1. Text filter helpers
    assert is_mostly_ascii_latin("And who should have more") is True
    assert is_mostly_ascii_latin("And myaunt") is True
    assert is_mostly_ascii_latin("今天天气怎么样") is False
    assert is_mostly_ascii_latin("打开 DSH 酒馆") is False

    assert is_short_en_whitelist("hi") is True
    assert is_short_en_whitelist("Hello!") is True
    assert is_short_en_whitelist("OK.") is True
    assert is_short_en_whitelist("bye") is True
    assert is_short_en_whitelist("And who should have more") is False
    assert is_short_en_whitelist("And myaunt") is False

    assert filter_zh_stt_text("And who should have more", culture="zh-CN") == ""
    assert filter_zh_stt_text("And myaunt", culture="zh-CN") == ""
    assert filter_zh_stt_text("hi", culture="zh-CN") == "hi"
    assert filter_zh_stt_text("hello", culture="zh-CN") == "hello"
    assert filter_zh_stt_text("OK", culture="zh-CN") == "OK"
    assert filter_zh_stt_text("bye", culture="zh-CN") == "bye"
    assert filter_zh_stt_text("今天天气怎么样", culture="zh-CN") == "今天天气怎么样"
    assert filter_zh_stt_text("打开 DSH 酒馆", culture="zh-CN") == "打开 DSH 酒馆"

    # 2. High-ZCR quiet-room noise clip (zcrMean ~0.49, peak ~120) must NOT be 80x boosted or sent to SAPI
    rng = random.Random(7)
    noise_samples = [max(-140, min(140, int(rng.gauss(0, 26)))) for _ in range(16000 * 2)]
    noise_wav = _make_pcm16_wav(noise_samples, sample_rate=16000)
    noise_info = inspect_wav_bytes(noise_wav, strict=True)
    assert noise_info.zcr_mean > 0.35
    assert is_high_zcr_noise_wav(noise_info) is True
    assert is_speech_like_wav(noise_info) is False

    _, _, noise_gain = prepare_wav_for_stt(noise_wav, pad_silence=False)
    assert noise_gain == 1.0

    # 3. Speech-like low-ZCR WAV: mocked SAPI en-US hallucination must be rejected, short whitelist accepted
    speech_like_samples = (
        [0] * 4000
        + [int(300 * math.sin(2.0 * math.pi * 300.0 * i / 16000.0)) for i in range(8000)]
        + [0] * 4000
    )
    speech_like_wav = _make_pcm16_wav(speech_like_samples, sample_rate=16000)
    speech_info = inspect_wav_bytes(speech_like_wav, strict=True)
    assert speech_info.zcr_mean < 0.35
    assert is_speech_like_wav(speech_info) is True

    monkeypatch.setattr("lx04_onebot.asr.host_stt.platform.system", lambda: "Windows")
    monkeypatch.setenv("LX04_STT_PROVIDER", "windows_sapi")
    monkeypatch.setenv("LX04_STT_CULTURE", "zh-CN")
    monkeypatch.setenv("LX04_STT_FALLBACK_EN", "1")

    # 3a. Noise clip never invokes _transcribe_windows_sapi at all
    sapi_calls: list[str] = []

    def _sapi_should_not_run(wav_path: Path, *, culture: str | None = None, fallback_en: bool = False, timeout: float = 20.0) -> HostSttResult:
        sapi_calls.append(culture or "default")
        return HostSttResult(text="And who should have more", provider="windows_sapi", elapsed_ms=5, detail=culture or "zh-CN")

    monkeypatch.setattr("lx04_onebot.asr.host_stt._transcribe_windows_sapi", _sapi_should_not_run)
    res_noise = transcribe_wav_bytes(noise_wav)
    assert res_noise.text == ""
    assert "high_zcr_noise_skip" in res_noise.detail
    assert sapi_calls == []

    # 3b. On speech-like WAV, zh-CN empty + en-US returns long hallucination -> rejected to empty!
    sapi_calls.clear()

    def _sapi_en_hallucination(wav_path: Path, *, culture: str | None = None, fallback_en: bool = False, timeout: float = 20.0) -> HostSttResult:
        cult = culture or "zh-CN"
        sapi_calls.append(cult)
        if cult.lower().startswith("en"):
            return HostSttResult(text="And who should have more", provider="windows_sapi", elapsed_ms=5, detail=cult)
        return HostSttResult(text="", provider="windows_sapi", elapsed_ms=5, detail=cult)

    monkeypatch.setattr("lx04_onebot.asr.host_stt._transcribe_windows_sapi", _sapi_en_hallucination)
    res_halluc = transcribe_wav_bytes(speech_like_wav)
    assert res_halluc.text == ""
    assert "en_rejected" in res_halluc.detail
    assert sapi_calls == ["zh-CN", "zh-CN", "en-US"]

    # 3c. On speech-like WAV, zh-CN empty + en-US returns short whitelist "hi" -> accepted!
    sapi_calls.clear()

    def _sapi_en_hi(wav_path: Path, *, culture: str | None = None, fallback_en: bool = False, timeout: float = 20.0) -> HostSttResult:
        cult = culture or "zh-CN"
        sapi_calls.append(cult)
        if cult.lower().startswith("en"):
            return HostSttResult(text="hi", provider="windows_sapi", elapsed_ms=5, detail=cult)
        return HostSttResult(text="", provider="windows_sapi", elapsed_ms=5, detail=cult)

    monkeypatch.setattr("lx04_onebot.asr.host_stt._transcribe_windows_sapi", _sapi_en_hi)
    res_hi = transcribe_wav_bytes(speech_like_wav)
    assert res_hi.text == "hi"
    assert "en_whitelist" in res_hi.detail

    # 3d. On stationary non-speech hum (low ZCR but flat dynamics), en-US fallback must NOT even run
    hum_samples = [int(300 * math.sin(2.0 * math.pi * 60.0 * i / 16000.0)) for i in range(16000)]
    hum_wav = _make_pcm16_wav(hum_samples, sample_rate=16000)
    assert is_speech_like_wav(inspect_wav_bytes(hum_wav, strict=True)) is False
    sapi_calls.clear()
    res_hum = transcribe_wav_bytes(hum_wav)
    assert res_hum.text == ""
    assert sapi_calls == ["zh-CN", "zh-CN"]


def test_runtime_audio_turn_rejects_ascii_latin_hallucinations_but_allows_whitelist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """runtime.run_audio_turn treats non-whitelist mostly-ASCII Latin as stt_empty on zh-CN path without calling OneBot."""
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
        asr_debug_dir=tmp_path / "asr_debug",
    )
    runtime.config = replace(
        runtime.config,
        onebot=replace(runtime.config.onebot, mode="mock"),
        tts=replace(runtime.config.tts, provider="wav_fallback", output_dir=str(tmp_path / "audio"), play_audio=False),
    )
    monkeypatch.setenv("LX04_STT_CULTURE", "zh-CN")
    wav = _make_pcm16_wav([0, 320, -320, 0] * 1000, sample_rate=16000)

    try:
        # Hallucinated English phrases must NOT reach OneBot and must clear captions / return stt_empty
        for bad_text in ("And who should have more", "And myaunt", "What do you mean"):
            monkeypatch.setattr(
                "lx04_onebot.web.runtime.transcribe_wav_bytes",
                lambda _wav, t=bad_text, *, secrets_file: HostSttResult(text=t, provider="windows_sapi", elapsed_ms=10, detail="zh-CN+hp120"),
            )
            res = runtime.run_audio_turn(wav, play_on_host_speaker=False)
            assert res["handled"] is False
            assert res["reply_source"] == "stt_empty"
            assert res["user_text"] == ""
            assert res["reply_text"] == "没听清，请再说一次"
            assert res["orb_state"] == "error"
            snap = runtime.get_orb_snapshot()
            assert snap["caption_user"] == ""
            assert snap["caption_ai"] == "没听清，请再说一次"
            assert snap["last_turn_source"] == "stt_empty"
            assert snap["history"] == []

        # Short English whitelist (hi/hello/ok/bye) and Chinese phrases still work normally
        for good_text in ("hi", "hello", "ok", "bye", "今天天气怎么样"):
            monkeypatch.setattr(
                "lx04_onebot.web.runtime.transcribe_wav_bytes",
                lambda _wav, t=good_text, *, secrets_file: HostSttResult(text=t, provider="windows_sapi", elapsed_ms=10, detail="zh-CN"),
            )
            res = runtime.run_audio_turn(wav, play_on_host_speaker=False)
            assert res["handled"] is True
            assert res["user_text"] == good_text
    finally:
        runtime.close()
