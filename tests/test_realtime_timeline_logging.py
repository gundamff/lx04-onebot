"""Verification for on-device, bridge, and host diagnostic timeline logging (secret-free)."""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
APK_JAVA_DIR = (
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

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge as bridge  # noqa: E402


def test_android_duplex_timeline_logger_and_session_events() -> None:
    logger_src = (APK_JAVA_DIR / "DuplexTimelineLogger.java").read_text(encoding="utf-8")
    assert 'static final String PREFIX = "DUPLEX_TL";' in logger_src
    assert 'static final String LOG_FILE_NAME = "duplex-timeline.log";' in logger_src
    assert "static String quoteTruncate(" in logger_src
    assert "static String safeErrorMessage(" in logger_src

    src = (APK_JAVA_DIR / "DoubaoSeeduplexNativeSession.java").read_text(encoding="utf-8")

    required_events = [
        "duplex_start",
        "duplex_start_ignored",
        "audio_focus_granted",
        "audio_focus_denied",
        "audio_focus_loss",
        "audio_focus_change",
        "audio_focus_abandoned",
        "ws_connect_start",
        "ws_open",
        "ws_closing",
        "ws_failure",
        "ws_closed",
        "session_create_sent",
        "session_created",
        "settle_done",
        "call_route_entered",
        "call_route_restored",
        "audiorecord_ready",
        "audiorecord_start",
        "audiorecord_stop",
        "audiorecord_fail",
        "audiotrack_play",
        "audiotrack_stop",
        "audiotrack_fail",
        "hardware_active",
        "first_pcm_read",
        "first_uplink_sent",
        "uplink_stats",
        "user_speech_start",
        "user_speech_end",
        "user_speech_seen",
        "first_asr_delta",
        "asr_delta",
        "asr_final",
        "response_created",
        "first_model_text_delta",
        "model_text_delta",
        "model_text_done",
        "first_downlink_rx",
        "downlink_rx",
        "response_audio_started",
        "first_downlink_play",
        "play_start",
        "play_end",
        "downlink_play_stats",
        "response_done",
        "response_canceled",
        "server_event",
        "server_error",
        "server_json_error",
        "barge_in",
        "interrupt",
        "stop_ignored",
        "stop_requested",
        "stop_completed",
        "cleanup_done",
        "session_exception",
    ]
    for ev in required_events:
        assert f'"{ev}"' in src, f"missing DUPLEX_TL event {ev!r} in DoubaoSeeduplexNativeSession.java"

    # Every AtomicBoolean one-shot latch must actually guard a logTl call via compareAndSet.
    for latch in (
        "firstPcmReadLogged",
        "firstUplinkLogged",
        "userSpeechSeenLogged",
        "firstAsrDeltaLogged",
        "firstModelTextDeltaLogged",
        "sessionFirstDownlinkRxLogged",
        "sessionFirstDownlinkPlayLogged",
    ):
        assert f"{latch}.compareAndSet(false, true)" in src, f"{latch} missing compareAndSet"

    # session_create_sent must carry promptLen and hasSystemPrompt (never prompt text or secrets).
    create_block = src.split("private void sendSessionCreate(", 1)[1].split("private void handleServerJson(", 1)[0]
    assert "promptLen=" in create_block
    assert "hasSystemPrompt=" in create_block
    assert "apiKey" not in create_block
    assert "accessKey" not in create_block

    # Auxiliary Android wake/service/HTTP entry points stay pure & hooked.
    wake_src = (APK_JAVA_DIR / "WakeSpeechHelper.java").read_text(encoding="utf-8")
    assert '"duplex_arm_received"' in wake_src
    assert '"duplex_accept"' in wake_src
    assert '"duplex_stop_req"' in wake_src
    assert '"duplex_ended_cb"' in wake_src

    keepalive_src = (APK_JAVA_DIR / "KioskKeepAliveService.java").read_text(encoding="utf-8")
    assert "DuplexTimelineLogger.init(this);" in keepalive_src
    assert '"keepalive_cmd"' in keepalive_src

    http_src = (APK_JAVA_DIR / "SpeakerHttpServer.java").read_text(encoding="utf-8")
    assert "import android." not in http_src
    assert "SpeakerHttpServer duplex start req epoch=" in http_src
    assert "SpeakerHttpServer duplex stop req epoch=" in http_src


def test_bridge_realtime_tl_format_secret_redaction_and_file_persistence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    log_file = tmp_path / "bridge-tl.log"
    monkeypatch.setenv("LX04_REALTIME_TL_LOG", str(log_file))
    bridge.log_realtime_tl(
        "duplex_arm_ok",
        epoch=7,
        settleMs=350,
        promptLen=42,
        api_key="SUPER_SECRET_KEY",
        access_key="SUPER_SECRET_ACCESS",
        system_prompt="PRIVATE PROMPT",
        token="SECRET_TOKEN",
        auth_token="SECRET_AUTH_TOKEN",
        authorization="Bearer TOP_SECRET",
        x_secret_hdr="TOP_SECRET_2",
        rawHeader="Bearer INLINE_SECRET",
    )
    out = capsys.readouterr().out.strip()
    assert re.match(r"^\[\d{2}:\d{2}:\d{2}\.\d{3}\] realtime_tl epoch=7 event=duplex_arm_ok ", out)
    assert "settleMs=350" in out
    assert "promptLen=42" in out
    for secret in (
        "SUPER_SECRET_KEY",
        "SUPER_SECRET_ACCESS",
        "PRIVATE PROMPT",
        "SECRET_TOKEN",
        "SECRET_AUTH_TOKEN",
        "TOP_SECRET",
        "TOP_SECRET_2",
        "INLINE_SECRET",
    ):
        assert secret not in out
    persisted = log_file.read_text(encoding="utf-8")
    assert "realtime_tl epoch=7 event=duplex_arm_ok " in persisted
    assert "SUPER_SECRET_KEY" not in persisted
    assert "INLINE_SECRET" not in persisted


def test_bridge_emits_wake_arm_first_pcm_first_audio_and_stop_turn(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bridge.reset_realtime_handoff_state(clear_cached_mode=True)
    bridge.clear_official_alarm_state()

    try:
        # 1. wake_detected + arbitration_won
        monkeypatch.setattr(bridge, "is_realtime_handoff_enabled", lambda **kw: False)
        monkeypatch.setattr(bridge, "show_orb", lambda **kw: {})
        monkeypatch.setattr(bridge, "_schedule_no_asr_hangup", lambda *a, **k: None)
        with bridge._lock:
            bridge._last_won = 0.0
            bridge._wake_epoch = 10
        arb_line = "12-14 16:20:01.123 1000 1001 I MICO.speech: from(1) = MDSPPECH WAKEUP_NORMAL"
        bridge.process_logcat_line(
            arb_line,
            asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=False,
            dispatch_async=False,
        )
        out1 = capsys.readouterr().out
        assert "realtime_tl epoch=10 event=wake_detected " in out1
        assert "realtime_tl epoch=11 event=arbitration_won " in out1

        # 2. duplex_arm_ok (must never leak api_key / system_prompt)
        class _FakeResp:
            status = 200

            def __enter__(self) -> "_FakeResp":
                return self

            def __exit__(self, *args: object) -> None:
                return None

        class _FakeOpener:
            def open(self, req: Any, timeout: float = 2.5) -> _FakeResp:
                return _FakeResp()

        monkeypatch.setattr(bridge, "_ensure_device_mic_http_forward", lambda: 18876)
        monkeypatch.setattr(bridge, "_compute_realtime_min_settle_ms", lambda **kw: 350)
        with monkeypatch.context() as mp:
            mp.setattr(bridge.urllib.request, "build_opener", lambda *a, **k: _FakeOpener())
            armed = bridge.arm_device_realtime_native_duplex(
                duplex_body={
                    "api_key": "DO_NOT_LOG_KEY",
                    "access_key": "DO_NOT_LOG_ACCESS",
                    "system_prompt": "SECRET_SYSTEM_PROMPT",
                },
                epoch=11,
                use_adb=True,
            )
        assert armed is True
        out2 = capsys.readouterr().out
        assert "realtime_tl epoch=11 event=duplex_arm_ok " in out2
        assert "promptLen=20" in out2
        assert "DO_NOT_LOG_KEY" not in out2
        assert "DO_NOT_LOG_ACCESS" not in out2
        assert "SECRET_SYSTEM_PROMPT" not in out2

        # 3. poll_realtime_session_status -> first_pcm_seen & first_audio_played (once each)
        with bridge._lock:
            bridge._realtime_session_active = True
            bridge._realtime_session_epoch = 11
            bridge._realtime_session_started_at = time.monotonic()
            bridge._realtime_tl_first_pcm_logged = False
            bridge._realtime_tl_first_speech_seen_logged = False
            bridge._realtime_tl_first_user_text_logged = False
            bridge._realtime_tl_first_downlink_logged = False
            bridge._realtime_tl_last_orb_state = ""

        polls = iter(
            [
                {
                    "running": True,
                    "ready": True,
                    "orb_state": "listening",
                    "mic_frames_sent": 0,
                    "mic_bytes_sent": 0,
                    "audio_bytes_played": 0,
                },
                {
                    "running": True,
                    "ready": True,
                    "orb_state": "listening",
                    "mic_frames_sent": 5,
                    "mic_bytes_sent": 3200,
                    "audio_bytes_played": 0,
                },
                {
                    "running": True,
                    "ready": True,
                    "orb_state": "speaking",
                    "mic_frames_sent": 12,
                    "mic_bytes_sent": 7680,
                    "audio_bytes_played": 4800,
                    "audio_chunks_played": 2,
                },
                {
                    "running": True,
                    "ready": True,
                    "orb_state": "speaking",
                    "mic_frames_sent": 20,
                    "mic_bytes_sent": 12800,
                    "audio_bytes_played": 9600,
                    "audio_chunks_played": 4,
                },
            ]
        )
        monkeypatch.setattr(bridge, "api_json", lambda *a, **k: next(polls))
        for _ in range(4):
            assert bridge.poll_realtime_session_status(use_adb=False) == "running"

        out3 = capsys.readouterr().out
        assert out3.count("realtime_tl epoch=11 event=first_pcm_seen ") == 1
        assert out3.count("realtime_tl epoch=11 event=first_audio_played ") == 1
        # Ongoing poll transitions & continuous summaries (not limited to first_*):
        assert "realtime_tl epoch=11 event=orb_state " in out3
        assert "prevOrb=listening orb=speaking " in out3
        assert "realtime_tl epoch=11 event=poll_flags_changed " in out3
        assert "recording=True" in out3
        assert "playing=True" in out3
        assert out3.count("realtime_tl epoch=11 event=poll_summary ") >= 3
        assert "micFrames=5 " in out3
        assert "micFrames=12 " in out3
        assert "micFrames=20 " in out3
        assert "audioBytes=4800 " in out3
        assert "audioBytes=9600 " in out3

        # 4. stop_turn + duplex_stop
        monkeypatch.setattr(bridge, "api_json", lambda *a, **k: {"ok": True})
        monkeypatch.setattr(bridge, "hangup_to_standby", lambda **kw: True)
        bridge.stop_active_turn_on_bridge(reason="test_stop", use_adb=False)
        out4 = capsys.readouterr().out
        assert "realtime_tl epoch=11 event=stop_turn " in out4
        assert "realtime_tl epoch=11 event=duplex_stop " in out4
        assert "reason=test_stop" in out4
    finally:
        bridge.reset_realtime_handoff_state(clear_cached_mode=True)
        bridge.clear_official_alarm_state()


def test_bridge_hangup_and_arm_failure_timeline_events(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bridge.reset_realtime_handoff_state(clear_cached_mode=True)
    bridge.clear_official_alarm_state()
    try:
        # 1. duplex_arm_failed carries promptLen/settleMs/costMs and leaks no secrets
        monkeypatch.setattr(bridge, "_ensure_device_mic_http_forward", lambda: 18876)
        monkeypatch.setattr(bridge, "_compute_realtime_min_settle_ms", lambda **kw: 400)

        class _FailOpener:
            def open(self, req: Any, timeout: float = 2.5) -> Any:
                raise OSError("conn refused")

        with monkeypatch.context() as mp:
            mp.setattr(bridge.urllib.request, "build_opener", lambda *a, **k: _FailOpener())
            armed = bridge.arm_device_realtime_native_duplex(
                duplex_body={
                    "api_key": "FAIL_SECRET_KEY",
                    "system_prompt": "FAIL_PRIVATE_PROMPT",
                },
                epoch=22,
                use_adb=True,
            )
        assert armed is False
        out_fail = capsys.readouterr().out
        assert "realtime_tl epoch=22 event=duplex_arm_failed " in out_fail
        assert "settleMs=400" in out_fail
        assert "promptLen=19" in out_fail
        assert "costMs=" in out_fail
        assert "FAIL_SECRET_KEY" not in out_fail
        assert "FAIL_PRIVATE_PROMPT" not in out_fail

        # 2. hangup_to_standby always emits hangup_standby & hangup_done even after duplex already stopped
        monkeypatch.setattr(bridge, "set_orb", lambda *a, **k: {"orb_state": "idle"})
        monkeypatch.setattr(bridge, "_try_phonebox_goto", lambda *a, **k: True)
        monkeypatch.setattr(bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **k: True)
        with bridge._lock:
            bridge._wake_epoch = 22
            bridge._realtime_session_active = False
            bridge._realtime_native_duplex_active = False
        ok = bridge.hangup_to_standby(use_adb=False, force=True, keep_mute_for_phonebox=False)
        assert ok is True
        out_hu = capsys.readouterr().out
        assert "realtime_tl epoch=22 event=hangup_standby " in out_hu
        assert "realtime_tl epoch=22 event=hangup_done " in out_hu
    finally:
        bridge.reset_realtime_handoff_state(clear_cached_mode=True)
        bridge.clear_official_alarm_state()


def test_host_runtime_telemetry_alignment_logs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lx04_onebot.config import load_config, save_config_toml
    from lx04_onebot.realtime.device_native import DeviceNativeDuplexRealtimeBackend
    from lx04_onebot.realtime.host_session import RealtimeHostSession
    from lx04_onebot.web.runtime import PreviewRuntime

    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    local_cfg = tmp_path / "config.local.toml"
    save_config_toml(cfg, local_cfg)
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=local_cfg,
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    backend = DeviceNativeDuplexRealtimeBackend(cfg.realtime)
    session = RealtimeHostSession(backend, orb=runtime)
    with runtime._lock:
        runtime._realtime_session = session

    # Initial zero telemetry -> no transition lines yet
    runtime.ingest_device_native_telemetry(
        {
            "mic_epoch": 9,
            "orb_state": "listening",
            "mic_frames_sent": 0,
            "mic_bytes_sent": 0,
            "audio_bytes_played": 0,
            "running": True,
            "ready": True,
        }
    )
    # mic_frames 0 -> >0
    runtime.ingest_device_native_telemetry(
        {
            "mic_epoch": 9,
            "orb_state": "listening",
            "mic_frames_sent": 4,
            "mic_bytes_sent": 2560,
            "audio_bytes_played": 0,
            "running": True,
            "ready": True,
        }
    )
    # audio_bytes 0 -> >0 and orb -> speaking
    runtime.ingest_device_native_telemetry(
        {
            "mic_epoch": 9,
            "orb_state": "speaking",
            "mic_frames_sent": 8,
            "mic_bytes_sent": 5120,
            "audio_bytes_played": 4800,
            "audio_chunks_played": 2,
            "assistant_text": "你好",
            "running": True,
            "ready": True,
        }
    )
    # Repeat steady-state speaking -> should NOT duplicate transition lines
    runtime.ingest_device_native_telemetry(
        {
            "mic_epoch": 9,
            "orb_state": "speaking",
            "mic_frames_sent": 12,
            "mic_bytes_sent": 7680,
            "audio_bytes_played": 9600,
            "audio_chunks_played": 4,
            "assistant_text": "你好呀",
            "running": True,
            "ready": True,
        }
    )

    out = capsys.readouterr().out
    assert out.count("host_realtime_tl epoch=9 event=telemetry_mic_frames_active ") == 1
    assert out.count("host_realtime_tl epoch=9 event=telemetry_audio_bytes_active ") == 1
    assert out.count("host_realtime_tl epoch=9 event=telemetry_orb_speaking ") == 1
    assert re.search(r"\[\d{2}:\d{2}:\d{2}\.\d{3}\] host_realtime_tl epoch=9 event=telemetry_orb_speaking ", out)
    # Continuous meaningful telemetry updates beyond 0-> >0:
    assert out.count("host_realtime_tl epoch=9 event=telemetry_update ") == 4
    assert "micFrames=4 " in out
    assert "micFrames=8 " in out
    assert "micFrames=12 " in out
    assert "audioBytes=4800 " in out
    assert "audioBytes=9600 " in out
    assert "host_realtime_tl epoch=9 event=telemetry_orb_changed " in out


def test_host_runtime_continuous_telemetry_listening_errors_secrets_and_persistence(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from lx04_onebot.config import load_config, save_config_toml
    from lx04_onebot.realtime.device_native import DeviceNativeDuplexRealtimeBackend
    from lx04_onebot.realtime.host_session import RealtimeHostSession
    from lx04_onebot.web.runtime import PreviewRuntime

    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    local_cfg = tmp_path / "config.local.toml"
    save_config_toml(cfg, local_cfg)
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=local_cfg,
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    host_tl_file = tmp_path / "host-tl.log"
    runtime._host_tl_log_path = host_tl_file

    # 1. Secret redaction in _log_host_realtime_tl
    runtime._log_host_realtime_tl(
        "secret_check",
        epoch=5,
        safeField="ok",
        api_key="HOST_SECRET_1",
        authorization="Bearer HOST_SECRET_2",
        auth_token="HOST_SECRET_3",
        rawVal="Bearer HOST_SECRET_4",
    )
    # 2. Telemetry dropped when no active session
    res_drop = runtime.ingest_device_native_telemetry(
        {"mic_epoch": 5, "orb_state": "listening", "mic_frames_sent": 2}
    )
    assert res_drop["ok"] is False

    # 3. Active session: speaking -> listening (listening_capture False -> True) -> error
    backend = DeviceNativeDuplexRealtimeBackend(cfg.realtime)
    session = RealtimeHostSession(backend, orb=runtime)
    with runtime._lock:
        runtime._realtime_session = session

    runtime.ingest_device_native_telemetry(
        {
            "mic_epoch": 5,
            "orb_state": "speaking",
            "recording": True,
            "playing": True,
            "mic_frames_sent": 10,
            "mic_bytes_sent": 6400,
            "audio_bytes_played": 3200,
            "assistant_text": "回复内容",
            "running": True,
            "ready": True,
        }
    )
    runtime.ingest_device_native_telemetry(
        {
            "mic_epoch": 5,
            "orb_state": "listening",
            "recording": True,
            "playing": False,
            "mic_frames_sent": 15,
            "mic_bytes_sent": 9600,
            "audio_bytes_played": 3200,
            "running": True,
            "ready": True,
        }
    )
    runtime.ingest_device_native_telemetry(
        {
            "mic_epoch": 5,
            "orb_state": "listening",
            "recording": True,
            "playing": False,
            "mic_frames_sent": 20,
            "mic_bytes_sent": 12800,
            "audio_bytes_played": 3200,
            "user_text": "继续说话",
            "running": True,
            "ready": True,
        }
    )
    runtime.ingest_device_native_telemetry(
        {
            "mic_epoch": 5,
            "orb_state": "error",
            "recording": False,
            "playing": False,
            "mic_frames_sent": 20,
            "audio_bytes_played": 3200,
            "last_error": "ws_failure",
            "running": False,
            "ready": False,
        }
    )

    out = capsys.readouterr().out
    assert "host_realtime_tl epoch=5 event=telemetry_dropped " in out
    assert "host_realtime_tl epoch=5 event=telemetry_listening_changed " in out
    assert "host_realtime_tl epoch=5 event=telemetry_error " in out
    assert "error=ws_failure" in out
    assert "HOST_SECRET_1" not in out
    assert "HOST_SECRET_2" not in out
    assert "HOST_SECRET_3" not in out
    assert "HOST_SECRET_4" not in out

    persisted = host_tl_file.read_text(encoding="utf-8")
    assert "host_realtime_tl epoch=5 event=telemetry_update " in persisted
    assert "host_realtime_tl epoch=5 event=telemetry_error " in persisted
    assert "HOST_SECRET_1" not in persisted
