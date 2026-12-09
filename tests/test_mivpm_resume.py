"""Offline tests: realtime handoff must not stop MiVpm; orphaned stops still resume."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge as bridge  # noqa: E402


def _cp(stdout: str = "", rc: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["adb"], returncode=rc, stdout=stdout, stderr="")


class FakeMiVpm:
    """Tiny adb fake: init svc `mivpm` stops/starts and exposes svc/pid state."""

    def __init__(self, *, cont_works: bool = True, running: bool = True) -> None:
        self.state = "S"
        self.pid = "374" if running else ""
        self.svc = "running" if running else "stopped"
        self.cont_works = cont_works
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        if args[:2] == ("shell", "pidof"):
            return _cp((self.pid + "\n") if self.pid else "")
        if args[:3] == ("shell", "stop", "mivpm"):
            self.pid = ""
            self.svc = "stopped"
            self.state = "S"
            return _cp()
        if args[:3] == ("shell", "start", "mivpm"):
            self.pid = self.pid or "999"
            self.svc = "running"
            self.state = "S"
            return _cp()
        if args[:3] == ("shell", "start", "MiVpmService"):
            self.pid = "999"
            self.svc = "running"
            self.state = "S"
            return _cp()
        if args[:3] == ("shell", "getprop", "init.svc.mivpm"):
            return _cp(self.svc + "\n")
        if args[:3] == ("shell", "kill", "-STOP"):
            self.state = "T"
            return _cp()
        if args[:3] == ("shell", "kill", "-CONT"):
            if self.cont_works:
                self.state = "S"
            return _cp()
        if args[:2] == ("shell", "cat"):
            return _cp(f"Name:\tMiVpmService\nState:\t{self.state} (x)\n")
        return _cp()

    def count(self, token: str) -> int:
        return sum(1 for c in self.calls if token in c)


@pytest.fixture()
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeMiVpm:
    f = FakeMiVpm()
    monkeypatch.setattr(bridge, "SERIAL", "TESTSERIAL")
    monkeypatch.setattr(bridge, "adb", f)
    monkeypatch.setattr(bridge.time, "sleep", lambda *_a, **_k: None)
    bridge._set_mivpm_paused(False)
    yield f
    bridge._set_mivpm_paused(False)


def _owe_stopped(fake: FakeMiVpm) -> None:
    """Simulate an older bridge that already stopped mivpm. The handoff itself must not."""
    fake.pid = ""
    fake.svc = "stopped"
    fake.state = "S"
    bridge._set_mivpm_paused(True)


def test_realtime_pause_does_not_stop_mivpm(fake: FakeMiVpm) -> None:
    assert bridge._pause_mivpm_for_realtime_mic(reason="t")
    assert fake.svc == "running" and fake.pid == "374"
    assert not bridge.is_mivpm_paused_for_realtime()
    assert ("shell", "stop", "mivpm") not in fake.calls
    assert not any(c[:3] == ("shell", "kill", "-STOP") for c in fake.calls)
    assert bridge._resume_mivpm_after_realtime_mic(reason="t")
    assert ("shell", "start", "mivpm") not in fake.calls


def test_resume_is_idempotent_and_noop_when_not_paused(fake: FakeMiVpm) -> None:
    assert bridge._resume_mivpm_after_realtime_mic(reason="noop")
    assert fake.count("mivpm") == 0
    _owe_stopped(fake)
    bridge._resume_mivpm_after_realtime_mic(reason="a")
    bridge._resume_mivpm_after_realtime_mic(reason="b")
    assert sum(1 for c in fake.calls if c[:3] == ("shell", "start", "mivpm")) == 1


def test_force_resume_unfreezes_orphaned_stop(fake: FakeMiVpm) -> None:
    fake.state = "T"  # leftover STOP from an older bridge
    fake.svc = "stopped"
    fake.pid = "374"
    assert bridge._resume_mivpm_after_realtime_mic(reason="startup", force=True)
    assert fake.svc == "running" and fake.state == "S"


def test_resume_starts_service_when_cont_does_not_help(fake: FakeMiVpm) -> None:
    fake.cont_works = False
    fake.state = "T"
    fake.svc = "stopped"
    bridge._set_mivpm_paused(True)
    assert bridge._resume_mivpm_after_realtime_mic(reason="t")
    assert ("shell", "start", "mivpm") in fake.calls
    assert fake.svc == "running" and fake.state == "S"


def test_resume_starts_service_when_pid_missing(fake: FakeMiVpm) -> None:
    bridge._set_mivpm_paused(True)
    fake.pid = ""
    fake.svc = "stopped"
    assert bridge._resume_mivpm_after_realtime_mic(reason="gone")
    assert ("shell", "start", "mivpm") in fake.calls
    assert fake.svc == "running"


def test_failed_resume_keeps_flag_for_retry(fake: FakeMiVpm, monkeypatch: pytest.MonkeyPatch) -> None:
    _owe_stopped(fake)

    def boom(*a: str) -> subprocess.CompletedProcess[str]:
        raise OSError("adb gone")

    monkeypatch.setattr(bridge, "adb", boom)
    assert not bridge._resume_mivpm_after_realtime_mic(reason="t")
    assert bridge.is_mivpm_paused_for_realtime()


def test_mic_stop_with_adb_resumes(fake: FakeMiVpm) -> None:
    _owe_stopped(fake)
    bridge._stop_realtime_mic_uplink(use_adb=False)  # soft stop between wakes: still stopped
    assert fake.svc == "stopped" and fake.pid == ""
    bridge._stop_realtime_mic_uplink(use_adb=True)
    assert fake.svc == "running" and fake.pid


def test_start_failure_after_pause_resumes(fake: FakeMiVpm, monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_impl(**kwargs):  # noqa: ANN003
        bridge._pause_mivpm_for_realtime_mic(reason="impl")
        return None

    monkeypatch.setattr(bridge, "_start_realtime_handoff_session_impl", failing_impl)
    assert bridge.start_realtime_handoff_session(epoch=1) is None
    assert fake.state == "S" and not bridge.is_mivpm_paused_for_realtime()


def test_start_exception_after_pause_resumes(fake: FakeMiVpm, monkeypatch: pytest.MonkeyPatch) -> None:
    def raising_impl(**kwargs):  # noqa: ANN003
        bridge._pause_mivpm_for_realtime_mic(reason="impl")
        raise RuntimeError("boom")

    monkeypatch.setattr(bridge, "_start_realtime_handoff_session_impl", raising_impl)
    with pytest.raises(RuntimeError):
        bridge.start_realtime_handoff_session(epoch=1, use_adb=False)
    assert fake.svc == "running"


def test_reset_handoff_state_resumes(fake: FakeMiVpm) -> None:
    _owe_stopped(fake)
    bridge.reset_realtime_handoff_state()
    assert fake.svc == "running" and fake.pid


def test_finish_when_inactive_still_resumes(fake: FakeMiVpm) -> None:
    _owe_stopped(fake)
    with bridge._lock:
        bridge._realtime_session_active = False
    assert bridge._finish_realtime_handoff_to_standby(reason="x", use_adb=False) is False
    assert fake.svc == "running" and fake.pid


def _arm_active_session(started_ago: float) -> int:
    with bridge._lock:
        bridge._realtime_session_active = True
        bridge._realtime_session_epoch = 7
        bridge._realtime_session_started_at = bridge.time.monotonic() - started_ago
        bridge._realtime_session_seen_non_idle = True
    bridge._realtime_first_pcm_at = bridge.time.monotonic() - started_ago
    return 7


def test_no_speech_ceiling_ends_session_and_resumes(fake: FakeMiVpm, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.reset_realtime_handoff_state()
    epoch = _arm_active_session(started_ago=bridge.REALTIME_NO_SPEECH_SECONDS + 1)
    status = {
        "running": True,
        "ready": True,
        "orb_state": "listening",
        "mic_frames_sent": 100,
        "mic_bytes_sent": 100,
        "user_speech_seen": False,
        "idle_waiting_for_user_audio": True,
    }
    stops: list[str] = []

    def fake_api(path: str, payload=None, **kw):  # noqa: ANN001, ANN003
        if path.endswith("/stop"):
            stops.append(path)
        return dict(status)

    monkeypatch.setattr(bridge, "api_json", fake_api)
    monkeypatch.setattr(bridge, "hangup_to_standby", lambda **kw: True)
    monkeypatch.setattr(bridge, "_restore_official_record_audio", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_stop_tts_via_service", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_release_mute_guard", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_device_local_restore", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_sync_runtime_mode_from_snapshot", lambda *a, **k: None)

    out = bridge.poll_realtime_session_status(use_adb=False)
    assert out == "standby_no_speech"
    assert stops, "host session must be force-stopped"
    assert fake.svc == "running" and not bridge.is_mivpm_paused_for_realtime()
    assert not bridge.is_realtime_session_active()
    assert epoch == 7


def test_speech_seen_does_not_trip_no_speech_ceiling(fake: FakeMiVpm, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.reset_realtime_handoff_state()
    _arm_active_session(started_ago=bridge.REALTIME_NO_SPEECH_SECONDS + 30)
    status = {
        "running": True,
        "ready": True,
        "orb_state": "listening",
        "mic_frames_sent": 100,
        "user_speech_seen": True,
        "user_text": "你好",
    }
    monkeypatch.setattr(bridge, "api_json", lambda *a, **k: dict(status))
    monkeypatch.setattr(bridge, "_sync_runtime_mode_from_snapshot", lambda *a, **k: None)
    assert bridge.poll_realtime_session_status(use_adb=False) == "running"
    bridge.reset_realtime_handoff_state()


def _patch_standby(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge, "hangup_to_standby", lambda **kw: True)
    monkeypatch.setattr(bridge, "_restore_official_record_audio", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_stop_tts_via_service", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_release_mute_guard", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_device_local_restore", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_sync_runtime_mode_from_snapshot", lambda *a, **k: None)


def test_noise_only_speech_seen_still_hits_no_speech_ceiling(
    fake: FakeMiVpm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ambient noise flips user_speech_seen but yields no transcript: must still end."""
    bridge.reset_realtime_handoff_state()
    _arm_active_session(started_ago=bridge.REALTIME_NO_SPEECH_SECONDS + 1)
    status = {
        "running": True,
        "ready": True,
        "orb_state": "listening",
        "mic_frames_sent": 5000,
        "user_speech_seen": True,
        "user_text": "",
        "audio_bytes_played": 0,
        "turns_completed": 0,
    }
    monkeypatch.setattr(bridge, "api_json", lambda *a, **k: dict(status))
    _patch_standby(monkeypatch)
    assert bridge.poll_realtime_session_status(use_adb=False) == "standby_no_speech"
    assert fake.svc == "running"


def test_stall_watchdog_ends_stuck_session_and_resumes(
    fake: FakeMiVpm, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge.reset_realtime_handoff_state()
    _arm_active_session(started_ago=500.0)
    status = {
        "running": True,
        "ready": True,
        "orb_state": "listening",
        "user_text": "你好",
        "events_processed": 9,
    }
    monkeypatch.setattr(bridge, "api_json", lambda *a, **k: dict(status))
    _patch_standby(monkeypatch)
    assert bridge.poll_realtime_session_status(use_adb=False) == "running"  # baseline sample
    bridge._realtime_activity_at = bridge.time.monotonic() - bridge.REALTIME_STALL_SECONDS - 1
    assert bridge.poll_realtime_session_status(use_adb=False) == "standby_stall"
    assert fake.svc == "running"


def test_host_unreachable_ends_session_and_resumes(fake: FakeMiVpm, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.reset_realtime_handoff_state()
    _arm_active_session(started_ago=5.0)

    def down(*a, **k):  # noqa: ANN002, ANN003
        raise OSError("host down")

    monkeypatch.setattr(bridge, "api_json", down)
    monkeypatch.setattr(bridge, "hangup_to_standby", lambda **kw: True)
    monkeypatch.setattr(bridge, "_restore_official_record_audio", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_stop_tts_via_service", lambda *a, **k: None)
    bridge._realtime_poll_error_since = bridge.time.monotonic() - bridge.REALTIME_POLL_ERROR_ABORT_SECONDS - 1
    assert bridge.poll_realtime_session_status(use_adb=False) == "standby_host_unreachable"
    assert fake.svc == "running"

def test_thinking_orb_skips_no_speech_ceiling(fake: FakeMiVpm, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge.reset_realtime_handoff_state()
    _arm_active_session(started_ago=bridge.REALTIME_NO_SPEECH_SECONDS + 5)
    status = {
        "running": True,
        "ready": True,
        "orb_state": "thinking",
        "user_speech_seen": True,
        "mic_frames_sent": 200,
        "mic_bytes_sent": 640000,
        "user_text": "",
        "assistant_text": "",
        "audio_bytes_played": 0,
        "turns_completed": 0,
    }
    monkeypatch.setattr(bridge, "api_json", lambda *a, **k: dict(status))
    _patch_standby(monkeypatch)
    try:
        assert bridge.poll_realtime_session_status(use_adb=False) == "running"
        assert not bridge.is_mivpm_paused_for_realtime()
        assert fake.svc == "running"
        assert ("shell", "stop", "mivpm") not in fake.calls
    finally:
        bridge.reset_realtime_handoff_state()

