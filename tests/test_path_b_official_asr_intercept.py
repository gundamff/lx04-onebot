"""Tests for Path B: official ASR intercept, Android 8.1 IAudioService mute guard, SP5.5 probe, and rollback scripts."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge  # noqa: E402
import lx04_audio_mute  # noqa: E402
import probe_sp55_official_asr  # noqa: E402


SAMPLE_DUMPSYS_UNMUTED = """
AudioManager internal state:
Master mute: false
Microphone mute: false

Stream volumes (device: index)
- STREAM_VOICE_CALL:
   Muted: false
   Min: 1
   Max: 5
   Current: 2 (speaker): 4, 40000000 (default): 4
- STREAM_MUSIC:
   Muted: false
   Min: 0
   Max: 15
   Current: 2 (speaker): 9, 40000000 (default): 9
- STREAM_ALARM:
   Muted: false
   Min: 0
   Max: 7
   Current: 2 (speaker): 6
"""


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["adb"], returncode=returncode, stdout=stdout, stderr=stderr)


def test_official_asr_logcat_extraction_and_partial_filtering() -> None:
    """Extract MICO.cap RecognizeResult(is_final=true) and MICO.speech MSG_ASR_FINAL_RESULT; ignore partials."""
    # 1. Nested MICO.cap AIVS payload with is_final=true
    line_cap_nested = (
        '12-05 18:10:01.234  1234  5678 I MICO.cap: SpeechRecognizer.RecognizeResult '
        '{"header":{"namespace":"SpeechRecognizer","name":"RecognizeResult"},'
        '"payload":{"is_final":true,"results":[{"text":"今天天气怎么样"}]}}'
    )
    assert device_wake_bridge.extract_asr_event(line_cap_nested) == ("mico_cap", "今天天气怎么样")
    assert device_wake_bridge.extract_text(line_cap_nested) == "今天天气怎么样"

    # 2. Key-order independent (results before is_final) + Unicode escape
    line_cap_reordered = (
        '12-05 18:10:02.001  1234  5678 I MICO.cap: '
        '{"name":"RecognizeResult","results":[{"text":"\\u73b0\\u5728\\u51e0\\u70b9\\u4e86"}],"is_final":true}'
    )
    assert device_wake_bridge.extract_asr_event(line_cap_reordered) == ("mico_cap", "现在几点了")

    # 3. Partial RecognizeResult (is_final=false) MUST be ignored
    line_cap_partial = (
        '12-05 18:10:00.800  1234  5678 I MICO.cap: SpeechRecognizer.RecognizeResult '
        '{"header":{"namespace":"SpeechRecognizer","name":"RecognizeResult"},'
        '"payload":{"is_final":false,"results":[{"text":"今天"}]}}'
    )
    assert device_wake_bridge.extract_asr_event(line_cap_partial) is None
    assert device_wake_bridge.extract_text(line_cap_partial) is None

    # 4. MICO.speech MSG_ASR_FINAL_RESULT plain & JSON variants
    line_speech_plain = "12-05 18:10:01.250  1234  5678 I MICO.speech: MSG_ASR_FINAL_RESULT: 打开电脑上的酒馆"
    assert device_wake_bridge.extract_asr_event(line_speech_plain) == ("mico_speech", "打开电脑上的酒馆")

    line_cap_plain = (
        "12-05 19:35:01.400  1000  1000 I MICO.cap: SpeechRecognizer.RecognizeResult "
        "is_final=true text=今天天气怎么样"
    )
    assert device_wake_bridge.extract_asr_event(line_cap_plain) == ("mico_cap", "今天天气怎么样")


    line_speech_json = '12-05 18:10:01.260  1234  5678 I MICO.speech: MSG_ASR_FINAL_RESULT {"text":"给我讲个笑话"}'
    assert device_wake_bridge.extract_asr_event(line_speech_json) == ("mico_speech", "给我讲个笑话")

    # 5. Unrelated lines ignored
    assert device_wake_bridge.extract_asr_event("12-05 18:10:01.300  1234  5678 I ActivityManager: Displayed") is None


def test_tavern_only_opens_when_asr_text_truly_matches_jiuguan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Constraint: do not open DSH tavern unless ASR text truly matches 酒馆."""
    fake_dsh = tmp_path / "start-dsh.ps1"
    fake_dsh.write_text("# mock\n", encoding="utf-8")
    monkeypatch.setattr(device_wake_bridge, "DSH_START", fake_dsh)

    launched: list[list[str]] = []
    monkeypatch.setattr(device_wake_bridge.subprocess, "Popen", lambda cmd, **kw: launched.append(list(cmd)))

    for non_match in ("", "今天天气怎么样", "tavern", "DSH", "open DSH tavern"):
        assert device_wake_bridge.maybe_open_tavern(non_match) is False
    assert launched == []

    assert device_wake_bridge.maybe_open_tavern("帮我打开酒馆") is True
    assert len(launched) == 1


def test_audio_mute_guard_snapshot_fallback_watchdog_and_invariants() -> None:
    """IAudioService mute guard snapshots, falls back on SecurityException, restores via watchdog, never sets vol=0 or mic mute."""
    state = {"master_muted": False, "music_muted": False, "music_vol": 9, "mic_muted": False}
    commands: list[str] = []

    def fake_adb(*args: str) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)
        commands.append(cmd)
        if "dumpsys audio" in cmd:
            txt = (
                f"Master mute: {str(state['master_muted']).lower()}\n"
                f"Microphone mute: {str(state['mic_muted']).lower()}\n"
                f"- STREAM_MUSIC:\n"
                f"   Muted: {str(state['music_muted']).lower()}\n"
                f"   Current: 2 (speaker): {state['music_vol']}\n"
            )
            return _cp(stdout=txt)
        if "service call audio 7 i32 1" in cmd:
            # Simulate non-root shell SecurityException on setMasterMute
            return _cp(stdout="Result: Parcel(fffffff7 'SecurityException: setMasterMute denied')")
        if "service call audio 2 i32 3 i32 -100" in cmd:
            state["music_muted"] = True
            return _cp(stdout="Result: Parcel(00000000    '....')")
        if "service call audio 2 i32 3 i32 100" in cmd:
            state["music_muted"] = False
            return _cp(stdout="Result: Parcel(00000000    '....')")
        return _cp(stdout="Result: Parcel(00000000    '....')")

    # 1. Auto fallback: setMasterMute denied -> adjustStreamVolume(STREAM_MUSIC, ADJUST_MUTE=-100)
    guard = lx04_audio_mute.AudioServiceMuteGuard(
        adb_runner=fake_adb,
        backend="auto",
        watchdog_seconds=0.2,
        log_fn=lambda _: None,
    )
    res = guard.acquire(reason="test_fallback")
    assert res.ok is True
    assert res.backend_used == "stream_music_mute"
    assert res.muted_by_us is True
    assert res.snapshot.stream_music_volume == 9
    assert state["music_muted"] is True
    assert state["music_vol"] == 9
    assert state["mic_muted"] is False

    # Watchdog automatically restores within ~0.2s
    time.sleep(0.35)
    assert state["music_muted"] is False
    assert state["music_vol"] == 9
    assert guard.is_muted_by_us is False

    # Verify NEVER set stream volume to 0 and NEVER muted microphone
    for c in commands:
        assert "service call audio 3 " not in c  # setStreamVolume never called
        assert "setMicrophoneMute" not in c

    # 2. If already muted before acquire, preserve snapshot on release (do NOT unmute user's mute)
    state["music_muted"] = True
    res2 = guard.acquire(reason="already_muted")
    assert res2.ok is True
    assert res2.was_already_muted is True
    assert res2.muted_by_us is False
    guard.release(reason="done")
    assert state["music_muted"] is True

    # 3. Probe verifies mute/unmute and preserves volume & mic
    state["music_muted"] = False
    report = guard.probe()
    assert report["recommended_backend"] == "stream_music_mute"
    assert report["stream_music_mute_test"]["verified"] is True
    assert report["volume_preserved"] is True
    assert report["mic_preserved"] is True
    assert state["music_muted"] is False


def test_path_b_feature_switch_and_end_to_end_handle_query(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LX04_ASR_MODE defaults to audiorecord (Path A untouched); official_intercept drives mute -> orb -> /api/chat -> device TTS."""
    monkeypatch.delenv("LX04_ASR_MODE", raising=False)
    assert device_wake_bridge.get_asr_mode() == "audiorecord"

    adb_calls: list[tuple[str, ...]] = []
    mute_events: list[str] = []

    class FakeMuteGuard:
        def acquire(self, *, reason: str = "") -> lx04_audio_mute.MuteAcquireResult:
            mute_events.append(f"acquire:{reason}")
            return lx04_audio_mute.MuteAcquireResult(
                ok=True,
                backend_used="master_mute",
                muted_by_us=True,
                was_already_muted=False,
                snapshot=lx04_audio_mute.AudioMuteSnapshot(master_mute=False, stream_music_volume=9, raw_ok=True),
            )

        def acquire_fast(self, *, reason: str = "") -> lx04_audio_mute.MuteAcquireResult:
            mute_events.append(f"acquire_fast:{reason}")
            return lx04_audio_mute.MuteAcquireResult(
                ok=True,
                backend_used="master_mute",
                muted_by_us=True,
                was_already_muted=False,
                snapshot=lx04_audio_mute.AudioMuteSnapshot(master_mute=False, stream_music_volume=9, raw_ok=True),
            )

        def bump_watchdog(self, *, reason: str = "") -> None:
            mute_events.append(f"bump:{reason}")

        def release(self, *, reason: str = "") -> bool:
            mute_events.append(f"release:{reason}")
            return True

    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_calls.append(args) or _cp())
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_schedule_orb_front_reassert", lambda *a, **kw: None)
    device_wake_bridge.set_mute_guard(FakeMuteGuard())  # type: ignore[arg-type]

    # Path A default show_orb must NOT pass skip_wake_speech
    monkeypatch.setattr(device_wake_bridge, "set_orb", lambda *a, **kw: None)
    device_wake_bridge.show_orb(use_adb=True, api_base="http://127.0.0.1:8875")
    assert adb_calls
    assert "skip_wake_speech" not in " ".join(adb_calls[-1])

    # Path B show_orb (legacy kiosk_activity mode) passes asr_mode=official_intercept & skip_wake_speech=true
    adb_calls.clear()
    device_wake_bridge.show_orb(
        use_adb=True,
        api_base="http://127.0.0.1:8875",
        asr_mode="official_intercept",
        ui_mode="kiosk_activity",
    )
    cmd_b = " ".join(adb_calls[-1])
    assert "ACTION_RETURN_TO_ORB" in cmd_b
    assert "asr_mode official_intercept" in cmd_b
    assert "skip_wake_speech true" in cmd_b

    # End-to-end Path B handle_query against real local PreviewRuntime (mock OneBot + wav_fallback TTS)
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
    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    # Restore real set_orb so server orb state is actually updated
    monkeypatch.undo()
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_calls.append(args) or _cp())
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_schedule_orb_front_reassert", lambda *a, **kw: None)
    device_wake_bridge.set_mute_guard(FakeMuteGuard())  # type: ignore[arg-type]
    device_wake_bridge._last_text = ""
    device_wake_bridge._last_at = 0.0
    adb_calls.clear()
    mute_events.clear()

    try:
        res = device_wake_bridge.handle_query(
            "今天天气怎么样",
            use_adb=True,
            schedule_hangup=False,
            api_base=base,
            asr_mode="official_intercept",
            mute_hold_mode="until_our_tts",
            asr_source="mico_cap",
            ui_mode="kiosk_activity",
        )
        assert res is not None
        assert res["handled"] is True
        assert res["audio_url"]

        # Duplicate MICO.speech emission (incl. delayed >3s while first still in-flight / within 45s) is deduped
        dup = device_wake_bridge.handle_query(
            "今天天气怎么样",
            use_adb=True,
            schedule_hangup=False,
            api_base=base,
            asr_mode="official_intercept",
            asr_source="mico_speech",
            ui_mode="kiosk_activity",
        )
        assert dup is None

        # Simulate second final arriving after 12s (past old 3s window) in same wake epoch
        device_wake_bridge._last_at = __import__("time").time() - 12.0
        delayed = device_wake_bridge.handle_query(
            "今天天气怎么样。",
            use_adb=True,
            schedule_hangup=False,
            api_base=base,
            asr_mode="official_intercept",
            asr_source="mico_speech",
            ui_mode="kiosk_activity",
        )
        assert delayed is None

        # Path B single-channel keeps master_mute held through STREAM_ALARM TTS (bumps watchdog before play)
        assert mute_events == ["acquire_fast:asr_final:mico_cap", "bump:before_our_tts_play"]

        # Verify orb returned to front AND ACTION_PLAY_TTS sent with audio_url and skip_wake_speech
        joined = [" ".join(c) for c in adb_calls]
        assert any("ACTION_RETURN_TO_ORB" in c and "official_intercept" in c for c in joined)
        assert any("ACTION_PLAY_TTS" in c and res["audio_url"] in c and "skip_wake_speech true" in c for c in joined)

        snap = runtime.get_orb_snapshot()
        assert snap["orb_state"] == "speaking"
        assert snap["caption_user"] == "今天天气怎么样"
        assert snap["last_turn_source"] == "mico_cap"
    finally:
        device_wake_bridge.set_mute_guard(None)
        server.shutdown()
        server.server_close()
        t.join(timeout=3)
        runtime.close()


def test_sp55_probe_analyzes_present_and_absent_mico_tags() -> None:
    """SP5.5 probe classifies READY_FOR_PATH_B vs MICO_ASR_TAGS_ABSENT clearly."""
    lines_ready = [
        "12-05 18:20:00.100  1000  1001 I MICO.wake: from(1) = MDSPPECH WAKEUP_NORMAL",
        '12-05 18:20:01.000  1000  1002 I MICO.cap: SpeechRecognizer.RecognizeResult {"payload":{"is_final":false,"results":[{"text":"今天"}]}}',
        '12-05 18:20:02.100  1000  1002 I MICO.cap: SpeechRecognizer.RecognizeResult {"payload":{"is_final":true,"results":[{"text":"今天天气"}]}}',
        "12-05 18:20:02.120  1000  1003 I MICO.speech: MSG_ASR_FINAL_RESULT: 今天天气",
        "12-05 18:20:02.500  1000  1002 I MICO.cap: SpeechSynthesizer.Speak text=今天晴",
    ]
    ok_summary = probe_sp55_official_asr.analyze_logcat_lines(lines_ready)
    assert ok_summary.verdict == "READY_FOR_PATH_B"
    assert ok_summary.arb_won_count == 1
    assert ok_summary.mico_cap_final_events == ["今天天气"]
    assert ok_summary.mico_speech_final_events == ["今天天气"]
    assert ok_summary.mico_cap_partial_count == 1
    assert ok_summary.native_speak_count == 1

    lines_absent = [
        "12-05 18:25:00.100  1000  1001 I MICO.wake: from(1) = MDSPPECH WAKEUP_NORMAL",
        "12-05 18:25:01.200  1000  1009 I MICO.custom: some sp55 custom log",
    ]
    missing_summary = probe_sp55_official_asr.analyze_logcat_lines(lines_absent)
    assert missing_summary.verdict == "MICO_ASR_TAGS_ABSENT"
    assert missing_summary.expected_tags_present["MICO.cap_RecognizeResult_is_final"] is False
    assert missing_summary.expected_tags_present["MICO.speech_MSG_ASR_FINAL_RESULT"] is False
    assert "MICO.custom" in missing_summary.observed_mico_tags
    assert any("MICO.custom" in n for n in missing_summary.notes)


def test_path_b_scripts_and_android_shell_contract() -> None:
    """Verify Path B enable/disable scripts and Android Java official_intercept/external TTS hooks."""
    enable_ps1 = (REPO_ROOT / "scripts" / "mode2-path-b-enable.ps1").read_text(encoding="utf-8")
    disable_ps1 = (REPO_ROOT / "scripts" / "mode2-path-b-disable.ps1").read_text(encoding="utf-8")
    main_java = (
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
        / "MainActivity.java"
    ).read_text(encoding="utf-8")
    helper_java = (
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
    ).read_text(encoding="utf-8")

    # Scripts toggle aivs cleanly and never change HOME or install Nabu
    assert "setprop persist.mi.aivs.ip ''" in enable_ps1
    assert "com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW ignore" in enable_ps1
    assert "Does NOT change HOME" in enable_ps1
    assert "setprop persist.mi.aivs.ip $AivsIp" in disable_ps1
    assert '127.0.0.1' in disable_ps1
    assert "mode1-restore.ps1" in disable_ps1

    # Android shell hooks for Path B
    assert 'EXTRA_ASR_MODE = "asr_mode"' in main_java
    assert 'EXTRA_SKIP_WAKE_SPEECH = "skip_wake_speech"' in main_java
    assert 'ACTION_PLAY_TTS = "io.github.gundamff.lx04onebot.ACTION_PLAY_TTS"' in main_java
    assert "isOfficialInterceptIntent(" in main_java
    assert "asr_mode=official_intercept -> skip WakeSpeechHelper" in main_java
    assert "WakeSpeechHelper.playExternalTts(" in main_java
    assert "public static synchronized void playExternalTts(" in helper_java
    assert "public static void clearCaptionsOnly(" in helper_java
