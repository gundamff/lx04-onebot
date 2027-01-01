"""Tests for Mode 2 wake Q&A fallback (/api/asr/chat), bridge simulation, and reverse-WS stability."""

from __future__ import annotations

import asyncio
import json
import platform
import struct
import sys
import threading
import urllib.error
import urllib.request
import wave
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.asr.host_stt import HostSttResult
from lx04_onebot.config import OneBotConfig, PipelineConfig
from lx04_onebot.models import AsrTranscript
from lx04_onebot.onebot import (
    OneBotReverseWSClient,
    StdlibWebSocketConnection,
    StdlibWebSocketServer,
    extract_plain_text,
)
from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge  # noqa: E402


def _make_dummy_wav(duration_ms: int = 400, sample_rate: int = 16000) -> bytes:
    buf = BytesIO()
    n_samples = int(sample_rate * duration_ms / 1000)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{n_samples}h", *([0] * n_samples)))
    return buf.getvalue()


def _http_post_json(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_reverse_ws_reconnects_after_timeout_and_recovers_next_turn() -> None:
    """First ask() times out -> non-empty TimeoutError + reconnect -> second ask() succeeds."""

    async def _run() -> None:
        conn_counter = 0

        async def _server_handler(conn: StdlibWebSocketConnection) -> None:
            nonlocal conn_counter
            conn_counter += 1
            my_conn_id = conn_counter
            try:
                while True:
                    raw = await conn.recv()
                    pkt = json.loads(raw)
                    if pkt.get("post_type") != "message":
                        continue
                    text = extract_plain_text(pkt.get("message", []))
                    # First connection intentionally stalls to simulate a stuck AstrBot turn.
                    if my_conn_id == 1:
                        await asyncio.sleep(5.0)
                        continue
                    await conn.send(
                        json.dumps(
                            {
                                "action": "send_private_msg",
                                "params": {
                                    "user_id": pkt["user_id"],
                                    "message": f"重连恢复回复(conn={my_conn_id})：{text}",
                                },
                                "echo": f"e-{my_conn_id}",
                            },
                            ensure_ascii=False,
                        )
                    )
            except Exception:
                pass

        server = StdlibWebSocketServer("127.0.0.1", 0, _server_handler)
        port = await server.start()
        cfg = OneBotConfig(
            mode="reverse_ws",
            reverse_ws_url=f"ws://127.0.0.1:{port}/ws",
            heartbeat_interval_seconds=0.0,
            auto_reconnect=True,
        )
        client = OneBotReverseWSClient(cfg)
        try:
            await client.start()
            assert client.connect_count == 1

            with pytest.raises(TimeoutError) as exc_info:
                await client.ask(AsrTranscript(text="第一句超时", device_id="lx04"), timeout_seconds=0.35)
            # Error string must never be empty!
            assert str(exc_info.value).strip() != ""
            assert "超时" in str(exc_info.value)
            # Client must have automatically reconnected after TimeoutError
            assert client.connect_count == 2
            assert client.is_connected is True

            # Subsequent consecutive calls must succeed cleanly on the reconnected socket
            r2 = await client.ask(AsrTranscript(text="第二句恢复", device_id="lx04"), timeout_seconds=3.0)
            r3 = await client.ask(AsrTranscript(text="第三句连续", device_id="lx04"), timeout_seconds=3.0)
            assert "第二句恢复" in r2.text
            assert "第三句连续" in r3.text
            assert client.connect_count == 2  # single healthy connection reused
        finally:
            await client.stop()
            await server.stop()

    asyncio.run(_run())


def test_runtime_reuses_single_reverse_ws_connection_for_consecutive_chats(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Consecutive /api/chat + bridge simulation + /api/asr/chat reuse ONE reverse-WS connection."""
    ws_loop = asyncio.new_event_loop()
    ws_ready = threading.Event()
    server_info: dict[str, Any] = {"connections": 0, "port": 0, "server": None}

    async def _ws_handler(conn: StdlibWebSocketConnection) -> None:
        server_info["connections"] += 1
        try:
            while True:
                raw = await conn.recv()
                pkt = json.loads(raw)
                if pkt.get("post_type") == "message":
                    txt = extract_plain_text(pkt.get("message", []))
                    await conn.send(
                        json.dumps(
                            {
                                "action": "send_private_msg",
                                "params": {
                                    "user_id": pkt["user_id"],
                                    "message": f"AstrBot模拟回复：{txt}",
                                },
                                "echo": f"m-{pkt.get('message_id')}",
                            },
                            ensure_ascii=False,
                        )
                    )
        except Exception:
            pass

    def _run_ws_server() -> None:
        asyncio.set_event_loop(ws_loop)

        async def _boot() -> None:
            srv = StdlibWebSocketServer("127.0.0.1", 0, _ws_handler)
            port = await srv.start()
            server_info["server"] = srv
            server_info["port"] = port
            ws_ready.set()

        ws_loop.create_task(_boot())
        ws_loop.run_forever()

    ws_thread = threading.Thread(target=_run_ws_server, daemon=True)
    ws_thread.start()
    assert ws_ready.wait(timeout=5.0)

    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
        asr_debug_dir=tmp_path / "asr_debug",
    )
    runtime.config = replace(
        runtime.config,
        onebot=replace(
            runtime.config.onebot,
            mode="reverse_ws",
            reverse_ws_url=f"ws://127.0.0.1:{server_info['port']}/ws",
            heartbeat_interval_seconds=0.0,
        ),
        pipeline=PipelineConfig(agent_reply_timeout_seconds=5.0),
        tts=replace(runtime.config.tts, provider="wav_fallback", output_dir=str(tmp_path / "audio"), play_audio=False),
    )

    web_server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, web_port = web_server.server_address
    base = f"http://127.0.0.1:{web_port}"
    web_thread = threading.Thread(target=web_server.serve_forever, daemon=True)
    web_thread.start()

    try:
        # 1. Two consecutive POST /api/chat calls
        code1, res1 = _http_post_json(f"{base}/api/chat", {"text": "第一次提问", "play_on_host_speaker": False})
        code2, res2 = _http_post_json(f"{base}/api/chat", {"text": "第二次提问", "play_on_host_speaker": False})
        assert code1 == 200 and res1["handled"] is True and "第一次提问" in res1["reply_text"]
        assert code2 == 200 and res2["handled"] is True and "第二次提问" in res2["reply_text"]
        assert res1["audio_url"] and res2["audio_url"]

        # 2. Simulated wake ASR via device_wake_bridge.handle_query()
        bridge_res = device_wake_bridge.handle_query(
            "第三次模拟唤醒提问",
            use_adb=False,
            schedule_hangup=False,
            api_base=base,
            bypass_dedup=True,
        )
        assert bridge_res is not None
        assert bridge_res["handled"] is True
        assert "第三次模拟唤醒提问" in bridge_res["reply_text"]

        # 3. Audio WAV upload -> /api/asr/chat (mock host STT so it is fast and OS-independent)
        monkeypatch.setattr(
            "lx04_onebot.web.runtime.transcribe_wav_bytes",
            lambda wav, *, secrets_file: HostSttResult(text="语音识别出的问题", provider="mock_stt", elapsed_ms=12),
        )
        req = urllib.request.Request(
            f"{base}/api/asr/chat",
            data=_make_dummy_wav(),
            headers={"Content-Type": "audio/wav", "X-Play-Host-Speaker": "false"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            assert resp.status == 200
            asr_res = json.loads(resp.read().decode("utf-8"))
        assert asr_res["handled"] is True
        assert asr_res["user_text"] == "语音识别出的问题"
        assert "语音识别出的问题" in asr_res["reply_text"]
        assert asr_res["stt_provider"] == "mock_stt"

        # 4. Connection test reuses the same single persistent connection (no extra socket!)
        code_t, test_res = _http_post_json(f"{base}/api/connection/test", {})
        assert code_t == 200 and test_res["ok"] is True

        # Strictly ONE reverse-WS connection was opened across all 4 turns + connection test!
        assert server_info["connections"] == 1
    finally:
        web_server.shutdown()
        web_server.server_close()
        web_thread.join(timeout=3)
        runtime.close()
        if server_info["server"] is not None:
            asyncio.run_coroutine_threadsafe(server_info["server"].stop(), ws_loop).result(timeout=3)
        ws_loop.call_soon_threadsafe(ws_loop.stop)
        ws_thread.join(timeout=3)
        ws_loop.close()


def test_wake_bridge_extract_wake_speech_log() -> None:
    line = "12-05 16:23:35.120  1234  1234 I Lx04WakeSpeech: postAudioChat ok code=200 user=今天天气"
    assert device_wake_bridge.extract_wake_speech_log(line) == "postAudioChat ok code=200 user=今天天气"
    assert device_wake_bridge.extract_wake_speech_log("12-05 16:23:35.120  1234  1234 I OtherTag: hi") is None


def test_android_wake_speech_helper_has_logging_origin_and_audiorecord_fallback() -> None:
    java_dir = (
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
    )
    helper_src = (java_dir / "WakeSpeechHelper.java").read_text(encoding="utf-8")
    main_src = (java_dir / "MainActivity.java").read_text(encoding="utf-8")

    assert 'TAG = "Lx04WakeSpeech"' in helper_src
    assert "Log.i(TAG," in helper_src
    assert "extractOrigin(" in helper_src
    assert "AudioRecord" in helper_src
    assert "/api/asr/chat" in helper_src
    assert "/api/chat" in helper_src
    assert "MediaPlayer" in helper_src
    assert "upload despite low VAD peak=" in helper_src
    assert "normalizeQuietPcm16InPlace(" in helper_src
    assert "VAD_MIN_THRESHOLD = 65.0" in helper_src
    assert "FALLBACK_UPLOAD_MIN_PEAK = 80" in helper_src
    assert "MAX_WAIT_NO_SPEECH_FRAMES = 90" in helper_src

    assert "MainActivity.onCreate wantOrb -> WakeSpeechHelper.start" in main_src
    assert "extractOrigin(readPersistedServiceUrl())" in main_src
    assert "WakeSpeechHelper.stop(this);" in main_src
    # Speech capture must begin before WebView loads in onCreate
    assert main_src.index("MainActivity.onCreate wantOrb -> WakeSpeechHelper.start") < main_src.index(
        "loadUrlIntoWebView(initialLoadUrl);"
    )


def test_wake_bridge_hangup_waits_for_active_speech_and_tts(monkeypatch: pytest.MonkeyPatch) -> None:
    """WON/show_orb must NOT schedule early hangup; hangup skips while device speech is active."""
    scheduled: list[float] = []
    orb_calls: list[tuple[str, str]] = []
    adb_calls: list[tuple[str, ...]] = []

    monkeypatch.setattr(device_wake_bridge, "set_orb", lambda st, sub, api_base=None: orb_calls.append((st, sub)))
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_calls.append(args))
    monkeypatch.setattr(
        device_wake_bridge,
        "_schedule_hangup",
        lambda delay_seconds=12.0, *, use_adb=True, api_base=None: scheduled.append(delay_seconds),
    )

    device_wake_bridge._device_speech_active = False
    device_wake_bridge._cancel_hangup_timer()

    # 1. WON -> show_orb must NOT schedule hangup
    device_wake_bridge.show_orb(use_adb=False, api_base="http://127.0.0.1:8875")
    assert scheduled == []

    # 2. Device speech starts -> active session blocks premature hangup
    assert (
        device_wake_bridge.handle_wake_speech_event(
            "start() session=9 origin=http://192.168.31.161:8875 recordAudioPerm=true srAvailable=false",
            use_adb=False,
        )
        == "active"
    )
    assert device_wake_bridge.hangup_to_standby(use_adb=False) is False
    assert scheduled == []

    # 3. Low-VAD upload and postAudioChat ok WITH TTS audio -> keep orb active until tts_play completes
    assert (
        device_wake_bridge.handle_wake_speech_event(
            "AudioRecord upload despite low VAD peak=223 minRms=8 threshold=65 avgRms=9 gain=80.0 pcmBytes=176000",
            use_adb=False,
        )
        == "active"
    )
    assert (
        device_wake_bridge.handle_wake_speech_event(
            "postAudioChat ok code=200 handled=true source=onebot user=打开酒馆 reply=好的 audio=/api/audio/a.wav",
            use_adb=False,
        )
        == "active"
    )
    assert scheduled == []

    # 4. TTS completes -> schedules hangup after grace period
    assert (
        device_wake_bridge.handle_wake_speech_event(
            "tts_play completed url=http://192.168.31.161:8875/api/audio/a.wav",
            use_adb=False,
        )
        == "completed_hangup"
    )
    assert len(scheduled) == 1 and scheduled[-1] >= 5.0

    # 5. Speech abort with no audible speech -> sets error subtitle and schedules hangup
    orb_calls.clear()
    assert (
        device_wake_bridge.handle_wake_speech_event(
            "AudioRecord abort no audible speech detected reason=below_noise_floor minRms=2 threshold=65 peak=11 avgRms=2 pcmBytes=288000",
            use_adb=False,
        )
        == "error_hangup"
    )
    assert ("error", "没听清，请再说一次") in orb_calls
    assert len(scheduled) == 2 and scheduled[-1] >= 4.0


def test_asr_chat_empty_stt_returns_chinese_error_subtitle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty host STT on quiet wav returns error orb_state + Chinese subtitle instead of silent fail."""
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
        asr_debug_dir=tmp_path / "asr_debug",
    )
    monkeypatch.setattr(
        "lx04_onebot.web.runtime.transcribe_wav_bytes",
        lambda wav, *, secrets_file: HostSttResult(text="", provider="mock_stt", elapsed_ms=10),
    )
    try:
        res = runtime.run_audio_turn(_make_dummy_wav(), play_on_host_speaker=False)
        assert res["handled"] is False
        assert res["reply_source"] == "stt_empty"
        assert res["reply_text"] == "没听清，请再说一次"
        assert res["orb_state"] == "error"
        snap = runtime.get_orb_snapshot()
        assert snap["orb_state"] == "error"
        assert snap["subtitle"] == "没听清，请再说一次"
    finally:
        runtime.close()


@pytest.mark.skipif(platform.system().lower() != "windows", reason="Windows SAPI STT test")
def test_windows_sapi_host_stt_real_chinese_wav(tmp_path: Path) -> None:
    """Real offline Windows SAPI roundtrip: SAPI TTS WAV -> host_stt.transcribe_wav_bytes()."""
    from lx04_onebot.asr.host_stt import transcribe_wav_bytes
    from lx04_onebot.config import TTSConfig
    from lx04_onebot.tts.system_tts import SystemTTSProvider

    async def _synth() -> Path:
        tts = SystemTTSProvider(
            TTSConfig(provider="system_tts", output_dir=str(tmp_path), play_audio=False, save_audio=True)
        )
        res = await tts.speak("你好今天天气怎么样")
        assert res and res.audio_path
        return Path(res.audio_path)

    wav_path = asyncio.run(_synth())
    raw_wav = wav_path.read_bytes()
    result = transcribe_wav_bytes(raw_wav)
    assert result.provider == "windows_sapi"
    assert len(result.text.strip()) >= 2

    # Also verify attenuated quiet WAV (peak ~223 like LX04 VOICE_RECOGNITION) is auto-boosted and recognized
    with wave.open(BytesIO(raw_wav), "rb") as wf:
        params = wf.getparams()
        frames = wf.readframes(wf.getnframes())
    samples = struct.unpack(f"<{len(frames) // 2}h", frames)
    orig_peak = max(1, max(abs(s) for s in samples))
    scale = 223.0 / orig_peak
    quiet_samples = [max(-32768, min(32767, int(s * scale))) for s in samples]
    quiet_buf = BytesIO()
    with wave.open(quiet_buf, "wb") as wf:
        wf.setparams(params)
        wf.writeframes(struct.pack(f"<{len(quiet_samples)}h", *quiet_samples))
    quiet_result = transcribe_wav_bytes(quiet_buf.getvalue())
    assert quiet_result.provider == "windows_sapi"
    assert len(quiet_result.text.strip()) >= 2
