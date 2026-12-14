"""Comprehensive verification of Nabu-aligned Mode 3 realtime crash-fix invariants."""

from __future__ import annotations

import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import load_config
from lx04_onebot.web import PreviewRuntime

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


def _cp(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["adb"], returncode=returncode, stdout=stdout, stderr="")


def test_android_native_duplex_follows_nabu_lifecycle_order() -> None:
    src = (APK_JAVA_DIR / "DoubaoSeeduplexNativeSession.java").read_text(encoding="utf-8")

    # 1. Single-flight + 1800ms debounce + 20s OkHttp pingInterval
    assert "START_DEBOUNCE_MS = 1800L" in src
    assert "duplex single-flight ignore start while active" in src
    assert ".pingInterval(20, TimeUnit.SECONDS)" in src

    # 2. Exact Nabu runSession order:
    # AudioFocus -> WS session.created -> minSettleMs -> setMode(3) -> speakerphone ->
    # AudioRecord(7) -> AEC -> pre-created 24k AudioTrack.play() -> startRecording()
    run_body = src.split("private void runSession(", 1)[1].split("private void runUplinkLoop(", 1)[0]
    idx_focus = run_body.index("AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE")
    idx_ws = run_body.index("connectWebSocket(config, sessionId)")
    idx_settle = run_body.index("config.minSettleMs")
    idx_mode = run_body.index("setMode(AudioManager.MODE_IN_COMMUNICATION)")
    idx_spk = run_body.index("setSpeakerphoneOn(useSpeakerphone)")
    idx_rec = run_body.index("AudioSource.VOICE_COMMUNICATION")
    idx_aec = run_body.index("AcousticEchoCanceler.create(")
    idx_track = run_body.index("new AudioTrack(")
    idx_track_play = run_body.index("playerTrack.play()")
    idx_rec_start = run_body.index("recorder.startRecording()")
    assert idx_focus < idx_ws < idx_settle < idx_mode < idx_spk < idx_rec < idx_aec < idx_track < idx_track_play < idx_rec_start

    # 3. AudioFocus attributes & loss handler + abandon in finally
    assert "USAGE_VOICE_COMMUNICATION" in run_body
    assert "CONTENT_TYPE_SPEECH" in run_body
    assert "AUDIOFOCUS_LOSS" in run_body
    finally_body = run_body.split("} finally {", 1)[1]
    assert "abandonAudioFocusRequest(" in finally_body
    assert "recorder.release()" in finally_body
    assert "aec.release()" in finally_body
    assert "playerTrack.release()" in finally_body
    assert "setMode(savedMode)" in finally_body
    assert "postTelemetry(telemetryOrigin, epoch, true)" in finally_body

    # 4. Non-blocking uplink (128KB backpressure, zero soft gain) & non-blocking downlink (sole track owner)
    assert "READ_NON_BLOCKING" in src
    assert "MAX_WS_QUEUE_BYTES = 131072L" in src
    assert "WRITE_NON_BLOCKING" in src
    assert "WRITE_BLOCKING" not in src
    assert "ArrayDeque<byte[]>" in src

    # 5. Speaking state fix (never locked to PLAYSTATE_PLAYING, never flushes on output_audio.done)
    assert "isSpeakingNow()" in src
    assert "SPEAKING_HOLD_MS = 100L" in src
    done_section = src.split('"response.output_audio.done"', 1)[1][:300]
    assert "requestDownlinkFlush" not in done_section
    assert "flushTrack" not in src

    # 6. LX04 STREAM_VOICE_CALL brownout protection: power-safe downlink gain compensation + idle-flush guard
    assert "MAX_SAFE_DOWNLINK_GAIN = 0.38f" in src
    assert "computeSafeDownlinkGain(audioManager)" in src
    assert "scalePcm16InPlace(chunk, chunk.length, downlinkGain)" in src
    flush_fn = src.split("private void requestDownlinkFlush()", 1)[1].split("private WebSocket connectWebSocket(", 1)[0]
    assert "if (hadQueued || wasSpeaking)" in flush_fn


def test_android_ui_and_soft_gain_cleanups() -> None:
    overlay_src = (APK_JAVA_DIR / "ConversationOverlayHelper.java").read_text(encoding="utf-8")
    # No opaque blue overlay and no 1.8s repeating polling loop
    assert "0xFF141720" not in overlay_src
    assert "PixelFormat.OPAQUE" not in overlay_src
    assert "reassertPhoneBoxRunnable" not in overlay_src
    assert "postDelayed" not in overlay_src
    assert "bringPhoneBoxToFront()" in overlay_src

    helper_src = (APK_JAVA_DIR / "WakeSpeechHelper.java").read_text(encoding="utf-8")
    # Residual 24x soft gain removed from WakeSpeechHelper
    assert "Math.min(24.0" not in helper_src
    assert "9000.0 / (double)" not in helper_src
    assert "public static void stopRealtimeNativeDuplex" in helper_src
    # Legacy speaker stream downlink attenuation retained
    assert "track.setVolume(0.30f)" in helper_src

    keepalive_src = (APK_JAVA_DIR / "KioskKeepAliveService.java").read_text(encoding="utf-8")
    assert "WakeSpeechHelper.stopRealtimeNativeDuplex(epoch)" in keepalive_src

    bridge_src = (SCRIPTS_DIR / "device_wake_bridge.py").read_text(encoding="utf-8")
    # 3s polling storm removed from poll_realtime_session_status
    assert "_realtime_poll_tick % 6 == 0" not in bridge_src


def test_watchdog_never_allows_mico_play_audio_during_realtime_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bridge.reset_realtime_handoff_state(clear_cached_mode=True)
    bridge.clear_official_alarm_state()
    adb_cmds: list[str] = []
    monkeypatch.setattr(bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(bridge, "get_asr_mode", lambda: bridge.ASR_MODE_OFFICIAL_INTERCEPT)

    # Configured in realtime_voice + handoff -> 90s watchdog MUST NOT restore PLAY_AUDIO allow
    with bridge._lock:
        bridge._runtime_conversation_mode = bridge.REALTIME_CONVERSATION_MODE
        bridge._runtime_realtime_handoff = True
    bridge._on_mute_guard_watchdog()
    assert not any("PLAY_AUDIO allow" in cmd for cmd in adb_cmds)

    # Switched back to Path B (onebot) -> watchdog DOES restore PLAY_AUDIO allow as before
    adb_cmds.clear()
    with bridge._lock:
        bridge._runtime_conversation_mode = "onebot"
        bridge._runtime_realtime_handoff = False
    bridge._on_mute_guard_watchdog()
    assert any("PLAY_AUDIO allow" in cmd for cmd in adb_cmds)

    bridge.reset_realtime_handoff_state(clear_cached_mode=True)


def test_secondary_wake_ignored_while_realtime_session_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bridge.reset_realtime_handoff_state(clear_cached_mode=True)
    bridge.clear_official_alarm_state()
    ignores: list[str] = []
    competing: list[str] = []
    show_orb_calls: list[int] = []

    monkeypatch.setattr(bridge, "_ignore_mico_play_audio", lambda reason="": ignores.append(reason) or True)
    monkeypatch.setattr(bridge, "_suppress_competing_playback", lambda: competing.append("pause"))
    monkeypatch.setattr(bridge, "_suppress_phonebox_audio", lambda: None)
    monkeypatch.setattr(bridge, "show_orb", lambda **kw: show_orb_calls.append(1) or {})

    with bridge._lock:
        bridge._realtime_session_active = True
        bridge._realtime_session_epoch = 42
        bridge._in_call = True
        bridge._wake_epoch = 42
        bridge._last_won = 0.0

    accepted = bridge.on_arbitration_won(
        asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
        api_base="http://127.0.0.1:8875",
        use_adb=True,
    )
    assert accepted is False
    assert show_orb_calls == []
    assert bridge.is_realtime_session_active() is True
    assert bridge._wake_epoch == 42
    assert "realtime_secondary_wake" in ignores
    assert competing == ["pause"]

    bridge.reset_realtime_handoff_state(clear_cached_mode=True)


def test_official_alarm_stops_active_realtime_duplex_and_forces_play_audio_allow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bridge.reset_realtime_handoff_state(clear_cached_mode=True)
    bridge.clear_official_alarm_state()
    events: list[str] = []

    monkeypatch.setattr(
        bridge,
        "stop_device_realtime_native_duplex",
        lambda *, epoch=0, use_adb=True, reason="": events.append(f"stop_duplex:{epoch}:{reason}") or True,
    )
    monkeypatch.setattr(
        bridge,
        "_stop_realtime_mic_uplink",
        lambda *, use_adb=True, epoch=None: events.append(f"stop_mic:{epoch}"),
    )
    monkeypatch.setattr(
        bridge,
        "api_json",
        lambda path, *a, **k: events.append(f"api:{path}") or {"ok": True},
    )
    monkeypatch.setattr(
        bridge,
        "_set_mico_play_audio",
        lambda mode, reason="": events.append(f"play_audio:{mode}:{reason}") or True,
    )
    monkeypatch.setattr(bridge, "_release_mute_guard", lambda reason="", force=True: True)
    monkeypatch.setattr(bridge, "_device_local_restore", lambda reason="": None)

    with bridge._lock:
        bridge._runtime_conversation_mode = bridge.REALTIME_CONVERSATION_MODE
        bridge._runtime_realtime_handoff = True
        bridge._realtime_session_active = True
        bridge._realtime_native_duplex_active = True
        bridge._realtime_native_duplex_epoch = 17
        bridge._realtime_mic_epoch = 17

    alarm_line = "12-13 07:00:00.000 1000 1001 I ActivityManager: START u0 {cmp=com.xiaomi.micolauncher/.AlarmBoomActivity}"
    res = bridge.process_logcat_line(
        alarm_line,
        asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
        mute_hold_mode=bridge.MUTE_HOLD_UNTIL_OUR_TTS,
        ui_mode=bridge.UI_MODE_PHONEBOX_PAGE,
        api_base="http://127.0.0.1:8875",
        use_adb=True,
        dispatch_async=False,
    )
    assert res == "official_alarm_allowed"
    assert bridge.is_realtime_session_active() is False
    assert "stop_duplex:17:official_alarm" in events
    assert "play_audio:allow:official_alarm" in events
    assert events.index("stop_duplex:17:official_alarm") < events.index("play_audio:allow:official_alarm")

    bridge.reset_realtime_handoff_state(clear_cached_mode=True)
    bridge.clear_official_alarm_state()


def test_finish_and_hangup_symmetrically_stop_native_duplex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bridge.reset_realtime_handoff_state(clear_cached_mode=True)
    bridge.clear_official_alarm_state()
    stops: list[tuple[int, str]] = []

    monkeypatch.setattr(
        bridge,
        "stop_device_realtime_native_duplex",
        lambda *, epoch=0, use_adb=True, reason="": stops.append((epoch, reason)) or True,
    )
    monkeypatch.setattr(bridge, "_stop_realtime_mic_uplink", lambda **_: None)
    monkeypatch.setattr(bridge, "_resume_mivpm_after_realtime_mic", lambda **_: True)
    monkeypatch.setattr(bridge, "_restore_official_record_audio", lambda *_: None)
    monkeypatch.setattr(bridge, "_stop_tts_via_service", lambda: None)
    monkeypatch.setattr(bridge, "hangup_to_standby", lambda **_: True)

    with bridge._lock:
        bridge._realtime_session_active = True
        bridge._realtime_session_epoch = 23
        bridge._realtime_mic_epoch = 23
        bridge._realtime_native_duplex_active = True
        bridge._realtime_native_duplex_epoch = 23

    finished = bridge._finish_realtime_handoff_to_standby(reason="idle_timeout", epoch=23, use_adb=True)
    assert finished is True
    assert (23, "finish_idle_timeout") in stops

    bridge.reset_realtime_handoff_state(clear_cached_mode=True)


def test_runtime_ingest_device_native_telemetry_updates_orb_and_closes_on_ended(
    tmp_path: Path,
) -> None:
    """Regression test for the tts_active TypeError HTTP 500 bug in ingest_device_native_telemetry."""
    rt = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
        asr_debug_dir=tmp_path / "asr_debug",
    )
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    rt.config = replace(
        cfg,
        conversation=replace(cfg.conversation, mode="realtime_voice"),
        realtime=replace(cfg.realtime, provider="doubao_seeduplex", handoff_after_xiaoai_wake=True),
    )
    try:
        st = rt.start_realtime_host_session(
            device_handoff=True,
            device_native_duplex=True,
            playback_sink_mode="device_native",
        )
        assert st["running"] is True
        assert st["provider"] == "device_native_duplex"

        # Speaking telemetry must NOT raise TypeError (previously passed invalid tts_active kwarg)
        r1 = rt.ingest_device_native_telemetry(
            {
                "mic_epoch": 1,
                "ready": True,
                "running": True,
                "orb_state": "speaking",
                "user_text": "你好",
                "assistant_text": "我在呢",
                "audio_bytes_played": 4800,
                "user_speech_seen": True,
            }
        )
        assert r1["ok"] is True
        orb1 = rt.get_orb_snapshot()
        assert orb1["orb_state"] == "speaking"
        assert orb1["subtitle"] == "我在呢"

        # Return to listening once downlink drains
        r2 = rt.ingest_device_native_telemetry(
            {
                "mic_epoch": 1,
                "ready": True,
                "running": True,
                "orb_state": "listening",
                "user_text": "你好",
                "assistant_text": "我在呢",
                "audio_bytes_played": 9600,
            }
        )
        assert r2["ok"] is True
        assert rt.get_orb_snapshot()["orb_state"] == "listening"

        # Device ended=True cleanly closes the host session and returns orb to idle
        r3 = rt.ingest_device_native_telemetry(
            {
                "mic_epoch": 1,
                "ready": False,
                "running": False,
                "ended": True,
                "end_reason": "idle_timeout",
                "orb_state": "idle",
            }
        )
        assert r3["ok"] is True
        assert r3["ended"] is True
        assert rt.realtime_host_status()["running"] is False
        assert rt.get_orb_snapshot()["orb_state"] == "idle"
    finally:
        rt.close()
