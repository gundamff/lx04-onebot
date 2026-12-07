"""Tests for Path B micolauncher PLAY_AUDIO lifecycle and official alarm/reminder priority.

Verifies the fix for the 15:00 silent official reminder (AlarmBoomActivity) incident:
- Idle / startup takeover ops allow micolauncher PLAY_AUDIO while keeping PhoneBox PLAY_AUDIO=ignore
  and micolauncher SYSTEM_ALERT_WINDOW=ignore.
- Active dialogue window (arb_won suppress / post-wake-ack grace / ASR final / Speak/ScrollText)
  still suppresses micolauncher PLAY_AUDIO=ignore and master_mute for official NLP.
- Hangup & post-TTS cooldown end restore micolauncher PLAY_AUDIO=allow.
- Idle ensure_process_warm never leaves micolauncher stuck in PLAY_AUDIO=ignore (explicitly allows).
- Official alarm/reminder logcat detection (AlarmBoomActivity, etc.) immediately forces
  PLAY_AUDIO=allow + unmute and preempts active dialogue NLP suppression.
- Host mute watchdog also restores micolauncher PLAY_AUDIO=allow.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge  # noqa: E402
import lx04_audio_mute  # noqa: E402


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["adb"], returncode=returncode, stdout=stdout, stderr=stderr)


class _StubMuteGuard:
    def __init__(self) -> None:
        self._active = False
        self.events: list[str] = []

    def acquire(self, *, reason: str = "") -> lx04_audio_mute.MuteAcquireResult:
        self._active = True
        self.events.append(f"acquire:{reason}")
        return lx04_audio_mute.MuteAcquireResult(
            ok=True,
            backend_used="master_mute",
            muted_by_us=True,
            was_already_muted=False,
            snapshot=lx04_audio_mute.AudioMuteSnapshot(master_mute=False, raw_ok=True),
        )

    def acquire_fast(self, *, reason: str = "") -> lx04_audio_mute.MuteAcquireResult:
        self._active = True
        self.events.append(f"acquire_fast:{reason}")
        return lx04_audio_mute.MuteAcquireResult(
            ok=True,
            backend_used="master_mute",
            muted_by_us=True,
            was_already_muted=False,
            snapshot=lx04_audio_mute.AudioMuteSnapshot(master_mute=False, raw_ok=True),
        )

    def release(self, *, reason: str = "", force: bool = False) -> bool:
        self._active = False
        self.events.append(f"release:{reason}:force={force}")
        return True


def _reset_bridge_state() -> None:
    device_wake_bridge._cancel_hangup_timer()
    device_wake_bridge._cancel_reassert_timer()
    device_wake_bridge._cancel_post_tts_unmute_timer()
    device_wake_bridge._cancel_wake_ack_mute_timer()
    device_wake_bridge._cancel_no_asr_timer()
    device_wake_bridge._cancel_warm_timer()
    device_wake_bridge.clear_official_alarm_state()
    device_wake_bridge._in_call = False
    device_wake_bridge._device_speech_active = False
    device_wake_bridge._last_won = 0.0
    device_wake_bridge._last_hangup_at = 0.0
    device_wake_bridge._last_text = ""
    device_wake_bridge._last_at = 0.0
    device_wake_bridge._last_scroll_suppress_at = 0.0
    device_wake_bridge._last_warm_at = 0.0
    device_wake_bridge._last_ops_assert_at = 0.0


def test_takeover_ops_split_idle_allow_base_and_dialogue_ignore(monkeypatch: pytest.MonkeyPatch) -> None:
    """Path B splits takeover ops cleanly: idle allows micolauncher PLAY_AUDIO, dialogue ignores, base skips it."""
    adb_cmds: list[str] = []
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "_active_asr_mode", device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT)
    _reset_bridge_state()

    try:
        # 1. Idle / startup takeover ops in Path B -> micolauncher PLAY_AUDIO allow, PhoneBox ignore, SAW ignore
        device_wake_bridge.assert_takeover_ops(active_dialogue=False)
        assert len(adb_cmds) == 1
        idle_cmd = adb_cmds[-1]
        assert "cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in idle_cmd
        assert "cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore" not in idle_cmd
        assert "cmd appops set com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW ignore" in idle_cmd
        assert f"cmd appops set {device_wake_bridge.PHONEBOX_PKG} PLAY_AUDIO ignore" in idle_cmd

        # 2. Base takeover ops (used by async orb refresh) -> never touches micolauncher PLAY_AUDIO
        adb_cmds.clear()
        device_wake_bridge.assert_base_takeover_ops()
        assert len(adb_cmds) == 1
        base_cmd = adb_cmds[-1]
        assert "com.xiaomi.micolauncher PLAY_AUDIO" not in base_cmd
        assert "cmd appops set com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW ignore" in base_cmd
        assert f"cmd appops set {device_wake_bridge.PHONEBOX_PKG} PLAY_AUDIO ignore" in base_cmd

        # 3. Dialogue takeover ops -> suppresses micolauncher PLAY_AUDIO ignore
        adb_cmds.clear()
        device_wake_bridge.assert_takeover_ops(active_dialogue=True)
        assert len(adb_cmds) == 1
        dlg_cmd = adb_cmds[-1]
        assert "cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore" in dlg_cmd
        assert f"cmd appops set {device_wake_bridge.PHONEBOX_PKG} PLAY_AUDIO ignore" in dlg_cmd

        # 4. Path B enable script also leaves micolauncher PLAY_AUDIO=allow in idle while keeping PhoneBox ignored
        enable_ps1 = (REPO_ROOT / "scripts" / "mode2-path-b-enable.ps1").read_text(encoding="utf-8")
        assert "cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in enable_ps1
        assert "cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore" not in enable_ps1
        assert "cmd appops set net.oxog.phonebox.deskpanel PLAY_AUDIO ignore" in enable_ps1
    finally:
        _reset_bridge_state()


def test_hangup_and_post_tts_cooldown_restore_micolauncher_play_audio_allow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After hangup / post-TTS cooldown finishes, bridge restores com.xiaomi.micolauncher PLAY_AUDIO allow."""
    adb_cmds: list[str] = []
    stub_guard = _StubMuteGuard()
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: stub_guard)
    monkeypatch.setattr(device_wake_bridge, "set_orb", lambda *a, **kw: {"orb_state": "idle"})
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda *a, **kw: True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_schedule_ensure_process_warm", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_active_asr_mode", device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT)
    monkeypatch.setattr(device_wake_bridge, "POST_TTS_PHONEBOX_MUTE_COOLDOWN_SECONDS", 0.08)
    _reset_bridge_state()

    try:
        # 1. Hangup with post-TTS cooldown -> holds mute briefly, then restores PLAY_AUDIO allow + unmutes
        ok = device_wake_bridge.hangup_to_standby(
            use_adb=True,
            api_base="http://127.0.0.1:8875",
            force=True,
            keep_mute_for_phonebox=True,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert ok is True
        assert any(f"cmd appops set {device_wake_bridge.PHONEBOX_PKG} PLAY_AUDIO ignore" in c for c in adb_cmds)
        assert not any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds)

        deadline = time.time() + 1.0
        while time.time() < deadline:
            if any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds):
                break
            time.sleep(0.02)

        assert any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds)
        assert any("ACTION_AUDIO_RESTORE" in c and "post_tts_cooldown" in c for c in adb_cmds)
        assert any(ev.startswith("release:post_tts_phonebox_cooldown") for ev in stub_guard.events)
        assert device_wake_bridge._post_tts_unmute_timer is None

        # 2. Direct hangup to standby without cooldown (e.g. no-ASR timeout) -> immediately emits PLAY_AUDIO allow
        adb_cmds.clear()
        stub_guard.events.clear()
        stub_guard._active = True
        ok2 = device_wake_bridge.hangup_to_standby(
            use_adb=True,
            api_base="http://127.0.0.1:8875",
            force=True,
            keep_mute_for_phonebox=False,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert ok2 is True
        assert any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds)
        assert any("ACTION_AUDIO_RESTORE" in c and "hangup_to_standby" in c for c in adb_cmds)
        assert any(ev.startswith("release:hangup_to_standby") for ev in stub_guard.events)
    finally:
        _reset_bridge_state()


def test_alarm_boom_logcat_allows_unmutes_and_overrides_active_nlp_suppression(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Official AlarmBoomActivity/reminder logcat line forces allow+unmute and preempts dialogue NLP mute."""
    adb_cmds: list[str] = []
    stub_guard = _StubMuteGuard()
    dismiss_calls: list[str] = []

    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: stub_guard)
    monkeypatch.setattr(device_wake_bridge, "set_orb", lambda *a, **kw: {"orb_state": "listening"})
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda *a, **kw: True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(
        device_wake_bridge,
        "_dismiss_official_speech_ui",
        lambda **kw: dismiss_calls.append("dismiss"),
    )
    monkeypatch.setattr(device_wake_bridge, "_active_asr_mode", device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT)
    monkeypatch.setattr(device_wake_bridge, "_active_wake_ack_mode", device_wake_bridge.WAKE_ACK_MODE_SUPPRESS)
    monkeypatch.setattr(device_wake_bridge, "WAKE_NO_ASR_TIMEOUT_SECONDS", 0.0)
    monkeypatch.setattr(device_wake_bridge, "OFFICIAL_ALARM_PRIORITY_SECONDS", 30.0)
    _reset_bridge_state()

    try:
        # Regex sanity: matches real alarm/reminder lines, does NOT false-positive on our TTS or Alerts.SetAlert
        assert device_wake_bridge.OFFICIAL_ALARM_RE.search(
            "12-06 15:00:01.100  1234  5678 I ActivityManager: START u0 {cmp=com.xiaomi.micolauncher/.skills.alarm.view.AlarmBoomActivity}"
        )
        assert device_wake_bridge.OFFICIAL_ALARM_RE.search(
            "12-06 15:00:03.200  1234  5678 I AudioPolicy: AudioTrack USAGE_ALARM pkg=com.xiaomi.micolauncher"
        )
        assert device_wake_bridge.OFFICIAL_ALARM_RE.search(
            "12-06 15:00:01.500  1234  5678 I MICO.alarm: AlarmBoom ring reminder id=7"
        )
        assert not device_wake_bridge.OFFICIAL_ALARM_RE.search(
            '12-06 14:55:00.000  1234  5678 I MICO.cap: {"namespace":"Alerts","name":"SetAlert"}'
        )
        assert not device_wake_bridge.OFFICIAL_ALARM_RE.search(
            "12-06 14:55:01.000  1234  5678 I Lx04WakeSpeech: tts_play start stream=STREAM_ALARM"
        )

        # 1. Start an active Path B dialogue in suppress mode -> micolauncher PLAY_AUDIO ignore + master_mute engaged
        arb_line = "12-06 14:59:58.000  1000  1001 I MICO.speech: from(1)=MDSPPECH WAKEUP_NORMAL"
        device_wake_bridge.process_logcat_line(
            arb_line,
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert stub_guard._active is True
        assert any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore" in c for c in adb_cmds)

        # 2. Official AlarmBoomActivity fires mid-dialogue -> MUST immediately allow + unmute!
        adb_cmds.clear()
        stub_guard.events.clear()
        alarm_line = (
            "12-06 15:00:00.200  1234  5678 I ActivityManager: START u0 "
            "{cmp=com.xiaomi.micolauncher/.skills.alarm.view.AlarmBoomActivity}"
        )
        res = device_wake_bridge.process_logcat_line(
            alarm_line,
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert res == "official_alarm_allowed"
        assert device_wake_bridge.is_official_alarm_active() is True
        assert stub_guard._active is False
        assert any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds)
        assert any("ACTION_AUDIO_RESTORE" in c and "official_alarm" in c for c in adb_cmds)
        assert any(ev.startswith("release:official_alarm") for ev in stub_guard.events)

        # 3. Follow-up official Speak / ScrollText / _engage_official_mute / _suppress_competing_playback
        #    while alarm is active MUST NOT re-mute or re-ignore micolauncher or dismiss AlarmBoom UI!
        adb_cmds.clear()
        stub_guard.events.clear()
        dismiss_calls.clear()
        device_wake_bridge._last_scroll_suppress_at = 0.0
        device_wake_bridge.process_logcat_line(
            '12-06 15:00:01.000  1234  5678 I MICO.cap: SpeechSynthesizer.Speak text="下午三点提醒"',
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert device_wake_bridge._engage_official_mute("post_wake_ack", use_adb=True) is False
        device_wake_bridge._suppress_competing_playback()

        assert stub_guard._active is False
        assert stub_guard.events == []
        assert dismiss_calls == []
        assert not any("com.xiaomi.micolauncher PLAY_AUDIO ignore" in c for c in adb_cmds)
        assert not any("media_session dispatch pause" in c for c in adb_cmds)
        # PhoneBox card autoplay guard remains active
        assert any(f"cmd appops set {device_wake_bridge.PHONEBOX_PKG} PLAY_AUDIO ignore" in c for c in adb_cmds)
    finally:
        _reset_bridge_state()


def test_active_dialogue_still_suppresses_micolauncher_play_audio_ignore_for_official_nlp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dialogue-period official NLP suppression is preserved: allow_short ignores after grace, suppress ignores immediately."""
    adb_cmds: list[str] = []
    stub_guard = _StubMuteGuard()
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: stub_guard)
    monkeypatch.setattr(device_wake_bridge, "set_orb", lambda *a, **kw: {"orb_state": "listening"})
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda *a, **kw: True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_active_asr_mode", device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT)
    monkeypatch.setattr(device_wake_bridge, "WAKE_ACK_GRACE_SECONDS", 0.08)
    monkeypatch.setattr(device_wake_bridge, "WAKE_NO_ASR_TIMEOUT_SECONDS", 0.0)
    _reset_bridge_state()

    try:
        # 1. allow_short: unmuted at t=0 so short '我在' plays, then ignores micolauncher PLAY_AUDIO + mutes after grace
        ok = device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            wake_ack_mode=device_wake_bridge.WAKE_ACK_MODE_ALLOW_SHORT,
        )
        assert ok is True
        assert not any("com.xiaomi.micolauncher PLAY_AUDIO ignore" in c for c in adb_cmds)

        deadline = time.time() + 1.0
        while time.time() < deadline:
            if any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore" in c for c in adb_cmds):
                break
            time.sleep(0.02)

        assert any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore" in c for c in adb_cmds)
        assert any(ev == "acquire_fast:post_wake_ack" for ev in stub_guard.events)

        # 2. ScrollTextActivity during active dialogue still mutes & suppresses micolauncher
        adb_cmds.clear()
        stub_guard.events.clear()
        device_wake_bridge._last_scroll_suppress_at = 0.0
        device_wake_bridge.process_logcat_line(
            "12-06 15:10:02.000  1234  5678 I ActivityManager: START u0 {cmp=com.xiaomi.mico/.ScrollTextActivity}",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore" in c for c in adb_cmds)
        assert any(ev == "acquire_fast:native_scrolltext" for ev in stub_guard.events)
    finally:
        _reset_bridge_state()


def test_idle_ensure_process_warm_allows_micolauncher_and_never_locks_ignore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Idle ensure_process_warm keeps PhoneBox ignored, explicitly allows micolauncher, and never ignores it."""
    adb_cmds: list[str] = []
    stub_guard = _StubMuteGuard()
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: stub_guard)
    monkeypatch.setattr(device_wake_bridge, "_active_asr_mode", device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT)
    _reset_bridge_state()

    try:
        # 1. Idle force-stop recovery -> PhoneBox PLAY_AUDIO ignore + micolauncher PLAY_AUDIO allow (never ignore!)
        device_wake_bridge.ensure_process_warm(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            reason="force_stop_watch",
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert any(f"cmd appops set {device_wake_bridge.PHONEBOX_PKG} PLAY_AUDIO ignore" in c for c in adb_cmds)
        assert any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds)
        assert not any("com.xiaomi.micolauncher PLAY_AUDIO ignore" in c for c in adb_cmds)
        assert not any("media_session dispatch pause" in c for c in adb_cmds)
        assert stub_guard.events == []

        # 2. During post-TTS cooldown window, post_hangup warm does NOT ignore micolauncher and waits for cooldown
        adb_cmds.clear()
        device_wake_bridge._last_warm_at = 0.0
        device_wake_bridge._schedule_post_tts_unmute(0.15)
        device_wake_bridge.ensure_process_warm(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            reason="post_hangup",
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert any(f"cmd appops set {device_wake_bridge.PHONEBOX_PKG} PLAY_AUDIO ignore" in c for c in adb_cmds)
        assert not any("com.xiaomi.micolauncher PLAY_AUDIO ignore" in c for c in adb_cmds)
        assert not any("com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds)

        # Once cooldown ends, micolauncher PLAY_AUDIO allow is emitted automatically
        deadline = time.time() + 1.0
        while time.time() < deadline:
            if any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds):
                break
            time.sleep(0.02)
        assert any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds)
    finally:
        _reset_bridge_state()


def test_mute_guard_watchdog_restores_micolauncher_play_audio_allow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the host mute watchdog fires (14:50:48 incident scenario), it also restores micolauncher PLAY_AUDIO allow."""
    adb_cmds: list[str] = []

    def fake_adb(*args: str) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)
        adb_cmds.append(cmd)
        if "service call audio 6" in cmd:
            return _cp(stdout="Result: Parcel(00000000 00000000 '........')")
        return _cp(stdout="Result: Parcel(00000000 '....')")

    monkeypatch.setattr(device_wake_bridge, "adb", fake_adb)
    monkeypatch.setattr(device_wake_bridge, "_active_asr_mode", device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT)
    _reset_bridge_state()

    guard = lx04_audio_mute.AudioServiceMuteGuard(
        adb_runner=fake_adb,
        backend="master_mute",
        watchdog_seconds=0.1,
        verify_with_dumpsys=False,
        log_fn=lambda _: None,
        on_watchdog=device_wake_bridge._on_mute_guard_watchdog,
    )
    try:
        res = guard.acquire_fast(reason="stuck_turn")
        assert res.ok is True

        deadline = time.time() + 1.0
        while time.time() < deadline:
            if any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds):
                break
            time.sleep(0.02)

        assert any("service call audio 7 i32 0" in c for c in adb_cmds)
        assert any("ACTION_AUDIO_RESTORE" in c and "mute_watchdog" in c for c in adb_cmds)
        assert any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds)
    finally:
        guard.release(reason="cleanup")
        _reset_bridge_state()


def test_store_alerts_and_refresh_token_do_not_trigger_official_alarm_unmute_while_real_alarm_still_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MICO.alarm storeAlerts/refreshToken traffic must NOT unmute/allow PLAY_AUDIO; AlarmBoom/USAGE_ALARM still do."""
    adb_cmds: list[str] = []
    stub_guard = _StubMuteGuard()
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: stub_guard)
    monkeypatch.setattr(device_wake_bridge, "_active_asr_mode", device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT)
    _reset_bridge_state()

    try:
        non_alarm_lines = [
            "12-07 09:20:01.100  1234  5678 I MICO.alarm: storeAlerts fire sync count=3",
            "12-07 09:20:02.200  1234  5678 I MICO.alarm: refreshToken trigger auth ok",
            "12-07 09:20:03.300  1234  5678 I MICO.alarm: syncAlerts bell=false",
            '12-07 09:20:04.400  1234  5678 I MICO.cap: {"namespace":"Alerts","name":"SetAlert"}',
        ]
        for ln in non_alarm_lines:
            assert device_wake_bridge.is_official_alarm_line(ln) is False

        # Engage active dialogue mute first
        stub_guard.acquire_fast(reason="asr_final:mico_cap")
        adb_cmds.clear()
        stub_guard.events.clear()

        for ln in non_alarm_lines:
            res = device_wake_bridge.process_logcat_line(
                ln,
                asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
                mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
                ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
                api_base="http://127.0.0.1:8875",
                use_adb=True,
                dispatch_async=False,
            )
            assert res != "official_alarm_allowed"

        assert device_wake_bridge.is_official_alarm_active() is False
        assert stub_guard._active is True
        assert stub_guard.events == []
        assert not any("com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds)
        assert not any("ACTION_AUDIO_RESTORE" in c for c in adb_cmds)

        # Genuine AlarmBoom / USAGE_ALARM lines STILL match and force PLAY_AUDIO allow + unmute
        real_alarm_lines = [
            "12-07 09:30:00.100  1234  5678 I ActivityManager: START u0 {cmp=com.xiaomi.micolauncher/.skills.alarm.view.AlarmBoomActivity}",
            "12-07 09:30:01.200  1234  5678 I AudioPolicy: AudioTrack USAGE_ALARM pkg=com.xiaomi.micolauncher",
        ]
        for ln in real_alarm_lines:
            assert device_wake_bridge.is_official_alarm_line(ln) is True

        res_alarm = device_wake_bridge.process_logcat_line(
            real_alarm_lines[0],
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert res_alarm == "official_alarm_allowed"
        assert device_wake_bridge.is_official_alarm_active() is True
        assert stub_guard._active is False
        assert any("cmd appops set com.xiaomi.micolauncher PLAY_AUDIO allow" in c for c in adb_cmds)
        assert any("ACTION_AUDIO_RESTORE" in c and "official_alarm" in c for c in adb_cmds)
        assert any(ev.startswith("release:official_alarm") for ev in stub_guard.events)
    finally:
        _reset_bridge_state()
