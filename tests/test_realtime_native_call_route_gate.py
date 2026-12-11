"""Bridge gates MODE_IN_COMMUNICATION until native wake ack / suppress settles."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge as bridge  # noqa: E402

_BOOTSTRAP = {
    "endpoint_url": "wss://example.test/duplex",
    "model": "1.2.6.1",
    "voice": "zh_female_vv_jupiter_bigtts",
    "api_key": "test-key",
    "telemetry_origin": "http://192.168.1.9:8875",
}


def _api_default(path: str, payload: dict, **_: object) -> dict[str, object]:
    if "duplex-bootstrap" in path:
        return dict(_BOOTSTRAP)
    return {"provider": "x", "playback_sink": "device_native", "running": True}


def test_handoff_skips_mic_uplink_when_native_duplex_arm_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mic_starts: list[dict[str, object]] = []

    def track_mic(**kw: object) -> bridge.RealtimeMicUplink:
        mic_starts.append(dict(kw))
        return bridge.RealtimeMicUplink()

    monkeypatch.setattr(bridge, "_cancel_realtime_call_route_timer", lambda: None)
    monkeypatch.setattr(bridge, "post_device_realtime_call_route_allowed", lambda **_: True)
    monkeypatch.setattr(bridge, "_schedule_realtime_call_route_allow", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "arm_device_realtime_native_duplex", lambda **_: True)
    monkeypatch.setattr(bridge, "_device_reachable_service_origin", lambda _: "http://192.168.1.9:8875")
    monkeypatch.setattr(bridge, "set_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_try_phonebox_push_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_pause_mivpm_for_realtime_mic", lambda **_: True)
    monkeypatch.setattr(bridge, "_stop_realtime_session_monitor", lambda: None)
    monkeypatch.setattr(bridge, "_stop_realtime_mic_uplink", lambda **_: None)
    monkeypatch.setattr(bridge, "_start_realtime_mic_uplink", track_mic)
    monkeypatch.setattr(bridge, "api_json", _api_default)
    monkeypatch.setattr(bridge, "_start_realtime_session_monitor", lambda **_: None)
    monkeypatch.setattr(bridge, "_release_official_capture_for_realtime", lambda **_: None)
    monkeypatch.setattr(bridge, "_ignore_mico_play_audio", lambda _: None)
    monkeypatch.setattr(bridge, "_suppress_phonebox_audio", lambda: None)
    monkeypatch.setattr(bridge, "_ensure_mute_guard_unmuted", lambda *a, **k: True)

    bridge._start_realtime_handoff_session_impl(epoch=39, use_adb=True, start_monitor=False)

    assert mic_starts == []


def test_handoff_starts_mic_uplink_when_native_duplex_arm_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mic_starts: list[dict[str, object]] = []

    def track_mic(**kw: object) -> bridge.RealtimeMicUplink:
        mic_starts.append(dict(kw))
        return bridge.RealtimeMicUplink()

    monkeypatch.setattr(bridge, "_cancel_realtime_call_route_timer", lambda: None)
    monkeypatch.setattr(bridge, "post_device_realtime_call_route_allowed", lambda **_: True)
    monkeypatch.setattr(bridge, "_schedule_realtime_call_route_allow", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "arm_device_realtime_native_duplex", lambda **_: False)
    monkeypatch.setattr(bridge, "_device_reachable_service_origin", lambda _: "http://192.168.1.9:8875")
    monkeypatch.setattr(bridge, "set_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_try_phonebox_push_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_pause_mivpm_for_realtime_mic", lambda **_: True)
    monkeypatch.setattr(bridge, "_stop_realtime_session_monitor", lambda: None)
    monkeypatch.setattr(bridge, "_stop_realtime_mic_uplink", lambda **_: None)
    monkeypatch.setattr(bridge, "_start_realtime_mic_uplink", track_mic)
    monkeypatch.setattr(bridge, "api_json", _api_default)
    monkeypatch.setattr(bridge, "_start_realtime_session_monitor", lambda **_: None)
    monkeypatch.setattr(bridge, "_release_official_capture_for_realtime", lambda **_: None)
    monkeypatch.setattr(bridge, "_ignore_mico_play_audio", lambda _: None)
    monkeypatch.setattr(bridge, "_suppress_phonebox_audio", lambda: None)
    monkeypatch.setattr(bridge, "_ensure_mute_guard_unmuted", lambda *a, **k: True)

    bridge._start_realtime_handoff_session_impl(epoch=40, use_adb=True, start_monitor=False)

    assert len(mic_starts) == 1


def test_handoff_schedules_call_route_allow_after_arm(monkeypatch: pytest.MonkeyPatch) -> None:
    scheduled: list[tuple[float, int, str]] = []
    posts: list[tuple[bool, int, str]] = []

    monkeypatch.setattr(bridge, "_cancel_realtime_call_route_timer", lambda: None)
    monkeypatch.setattr(
        bridge,
        "post_device_realtime_call_route_allowed",
        lambda *, allowed, epoch, use_adb=True, reason="": posts.append((allowed, epoch, reason)) or True,
    )
    monkeypatch.setattr(
        bridge,
        "_schedule_realtime_call_route_allow",
        lambda delay, *, epoch, use_adb=True, reason="": scheduled.append((delay, epoch, reason)),
    )
    monkeypatch.setattr(bridge, "arm_device_realtime_native_duplex", lambda **_: True)
    monkeypatch.setattr(bridge, "_device_reachable_service_origin", lambda _: "http://192.168.1.9:8875")
    monkeypatch.setattr(bridge, "set_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_try_phonebox_push_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_pause_mivpm_for_realtime_mic", lambda **_: True)
    monkeypatch.setattr(bridge, "_stop_realtime_session_monitor", lambda: None)
    monkeypatch.setattr(bridge, "_stop_realtime_mic_uplink", lambda **_: None)
    monkeypatch.setattr(bridge, "_start_realtime_mic_uplink", lambda **_: bridge.RealtimeMicUplink())
    monkeypatch.setattr(bridge, "threading", bridge.threading)
    monkeypatch.setattr(bridge, "api_json", _api_default)
    monkeypatch.setattr(bridge, "_start_realtime_session_monitor", lambda **_: None)
    monkeypatch.setattr(bridge, "_release_official_capture_for_realtime", lambda **_: None)
    monkeypatch.setattr(bridge, "_ignore_mico_play_audio", lambda _: None)
    monkeypatch.setattr(bridge, "_suppress_phonebox_audio", lambda: None)
    monkeypatch.setattr(bridge, "_ensure_mute_guard_unmuted", lambda *a, **k: True)

    bridge._start_realtime_handoff_session_impl(epoch=7, use_adb=True, start_monitor=False)

    assert posts and posts[0] == (False, 7, "handoff_arm")
    assert scheduled
    assert scheduled[0][1] == 7
    assert scheduled[0][2] == "handoff_wake_ack"


def test_handoff_uses_fast_call_route_when_wake_ack_suppressed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scheduled: list[float] = []
    monkeypatch.setattr(bridge, "_cancel_realtime_call_route_timer", lambda: None)
    monkeypatch.setattr(bridge, "post_device_realtime_call_route_allowed", lambda **_: True)
    monkeypatch.setattr(
        bridge,
        "_schedule_realtime_call_route_allow",
        lambda delay, **_: scheduled.append(delay),
    )
    monkeypatch.setattr(bridge, "get_wake_ack_mode", lambda: bridge.WAKE_ACK_MODE_SUPPRESS)
    monkeypatch.setattr(bridge, "arm_device_realtime_native_duplex", lambda **_: True)
    monkeypatch.setattr(bridge, "_device_reachable_service_origin", lambda _: "http://192.168.1.9:8875")
    monkeypatch.setattr(bridge, "set_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_try_phonebox_push_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_pause_mivpm_for_realtime_mic", lambda **_: True)
    monkeypatch.setattr(bridge, "_stop_realtime_session_monitor", lambda: None)
    monkeypatch.setattr(bridge, "_stop_realtime_mic_uplink", lambda **_: None)
    monkeypatch.setattr(bridge, "_start_realtime_mic_uplink", lambda **_: bridge.RealtimeMicUplink())
    monkeypatch.setattr(bridge, "api_json", _api_default)
    monkeypatch.setattr(bridge, "_start_realtime_session_monitor", lambda **_: None)
    monkeypatch.setattr(bridge, "_release_official_capture_for_realtime", lambda **_: None)
    monkeypatch.setattr(bridge, "_ignore_mico_play_audio", lambda _: None)
    monkeypatch.setattr(bridge, "_suppress_phonebox_audio", lambda: None)
    monkeypatch.setattr(bridge, "_ensure_mute_guard_unmuted", lambda *a, **k: True)

    bridge._start_realtime_handoff_session_impl(epoch=2, use_adb=True, start_monitor=False)

    assert scheduled
    assert scheduled[0] == pytest.approx(bridge.REALTIME_CALL_ROUTE_FAST_SECONDS, rel=0, abs=0.01)


def test_handoff_session_start_failure_revokes_call_route_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancelled: list[str] = []
    posts: list[tuple[bool, int, str]] = []

    monkeypatch.setattr(
        bridge,
        "_cancel_realtime_call_route_timer",
        lambda: cancelled.append("cancel") or None,
    )
    monkeypatch.setattr(
        bridge,
        "post_device_realtime_call_route_allowed",
        lambda *, allowed, epoch, use_adb=True, reason="": posts.append((allowed, epoch, reason))
        or True,
    )
    monkeypatch.setattr(bridge, "_schedule_realtime_call_route_allow", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "arm_device_realtime_native_duplex", lambda **_: True)
    monkeypatch.setattr(bridge, "_device_reachable_service_origin", lambda _: "http://192.168.1.9:8875")
    monkeypatch.setattr(bridge, "set_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_try_phonebox_push_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_pause_mivpm_for_realtime_mic", lambda **_: True)
    monkeypatch.setattr(bridge, "_stop_realtime_session_monitor", lambda: None)
    monkeypatch.setattr(bridge, "_stop_realtime_mic_uplink", lambda **_: None)
    monkeypatch.setattr(bridge, "_start_realtime_mic_uplink", lambda **_: bridge.RealtimeMicUplink())

    def boom_session_start(path: str, payload: dict, **_: object) -> dict[str, object]:
        if "duplex-bootstrap" in path:
            return dict(_BOOTSTRAP)
        raise RuntimeError("session down")

    monkeypatch.setattr(bridge, "api_json", boom_session_start)
    monkeypatch.setattr(bridge, "_schedule_hangup", lambda *a, **k: None)

    assert bridge._start_realtime_handoff_session_impl(epoch=11, use_adb=True, start_monitor=False) is None

    assert cancelled
    assert posts[0] == (False, 11, "handoff_arm")
    assert (False, 11, "handoff_session_failed") in posts


def test_handoff_arms_mic_while_session_start_is_in_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Duplex arm must not wait on blocking /api/realtime/session/start (Nabu parallel handoff)."""
    order: list[str] = []
    session_block = threading.Event()

    def slow_api(path: str, payload: dict, **_: object) -> dict[str, object]:
        if "duplex-bootstrap" in path:
            return dict(_BOOTSTRAP)
        order.append("session_start_begin")
        session_block.wait(timeout=5.0)
        order.append("session_start_end")
        return {"provider": "x", "playback_sink": "device_native", "running": True}

    monkeypatch.setattr(bridge, "_cancel_realtime_call_route_timer", lambda: None)
    monkeypatch.setattr(bridge, "post_device_realtime_call_route_allowed", lambda **_: True)
    monkeypatch.setattr(bridge, "_schedule_realtime_call_route_allow", lambda *a, **k: None)
    monkeypatch.setattr(
        bridge,
        "arm_device_realtime_native_duplex",
        lambda **_: order.append("arm_duplex") or True,
    )
    monkeypatch.setattr(bridge, "_device_reachable_service_origin", lambda _: "http://192.168.1.9:8875")
    monkeypatch.setattr(bridge, "set_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_try_phonebox_push_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_pause_mivpm_for_realtime_mic", lambda **_: True)
    monkeypatch.setattr(bridge, "_stop_realtime_session_monitor", lambda: None)
    monkeypatch.setattr(bridge, "_stop_realtime_mic_uplink", lambda **_: None)
    monkeypatch.setattr(bridge, "_start_realtime_mic_uplink", lambda **_: bridge.RealtimeMicUplink())
    monkeypatch.setattr(bridge, "api_json", slow_api)
    monkeypatch.setattr(bridge, "_start_realtime_session_monitor", lambda **_: None)
    monkeypatch.setattr(bridge, "_release_official_capture_for_realtime", lambda **_: None)
    monkeypatch.setattr(bridge, "_ignore_mico_play_audio", lambda _: None)
    monkeypatch.setattr(bridge, "_suppress_phonebox_audio", lambda: None)
    monkeypatch.setattr(bridge, "_ensure_mute_guard_unmuted", lambda *a, **k: True)

    result: list[object | None] = [None]

    def run_handoff() -> None:
        result[0] = bridge._start_realtime_handoff_session_impl(epoch=5, use_adb=True, start_monitor=False)

    worker = threading.Thread(target=run_handoff, name="handoff-test", daemon=True)
    worker.start()
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if "arm_duplex" in order:
            break
        time.sleep(0.01)
    assert "arm_duplex" in order
    assert "session_start_end" not in order
    session_block.set()
    worker.join(timeout=5.0)
    assert not worker.is_alive()
    assert result[0] is not None
    assert order.index("arm_duplex") < order.index("session_start_end")


def test_native_speak_during_realtime_parks_call_route(monkeypatch: pytest.MonkeyPatch) -> None:
    blocks: list[str] = []
    monkeypatch.setattr(bridge, "_lock", bridge.threading.RLock())
    with bridge._lock:
        bridge._realtime_session_active = True
        bridge._realtime_mic_epoch = 3
        bridge._in_call = True
        bridge._last_won = time.time() - 5.0
        bridge._last_hangup_at = 0.0

    monkeypatch.setattr(bridge, "is_official_alarm_active", lambda: False)
    monkeypatch.setattr(bridge, "get_wake_ack_mode", lambda: bridge.WAKE_ACK_MODE_ALLOW_SHORT)
    monkeypatch.setattr(
        bridge,
        "_block_realtime_call_route_for_native",
        lambda **kw: blocks.append(kw.get("reason", "")),
    )

    line = (
        '12-10 11:11:14.000  1000  1001 I MICO.cap: '
        'SpeechSynthesizer.Speak {"namespace":"SpeechSynthesizer","name":"Speak"}'
    )
    bridge.process_logcat_line(
        line,
        asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
        mute_hold_mode=bridge.MUTE_HOLD_UNTIL_OUR_TTS,
        ui_mode=bridge.UI_MODE_AUTO,
        api_base="http://127.0.0.1:8875",
        use_adb=True,
        dispatch_async=False,
    )

    assert blocks
    assert "native_speak_during_realtime" in blocks[0]

    with bridge._lock:
        bridge._realtime_session_active = False
        bridge._realtime_mic_epoch = 0


def test_tts_wakeup_ack_schedules_allow(monkeypatch: pytest.MonkeyPatch) -> None:
    scheduled: list[tuple[float, str]] = []
    monkeypatch.setattr(bridge, "is_realtime_session_active", lambda: True)
    with bridge._lock:
        bridge._realtime_mic_epoch = 9
    monkeypatch.setattr(bridge, "_ignore_mico_play_audio", lambda _: None)
    monkeypatch.setattr(bridge, "_suppress_competing_playback", lambda: None)
    monkeypatch.setattr(
        bridge,
        "_schedule_realtime_call_route_allow",
        lambda delay, *, epoch, use_adb=True, reason="": scheduled.append((delay, reason)),
    )

    ack = "[TtsCard]: onWakeup, isVoiceWakeup=true, mute=false"
    bridge.process_logcat_line(
        f"12-10 11:10:24.000  1000  1001 I XiaoAi: {ack}",
        asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
        mute_hold_mode=bridge.MUTE_HOLD_UNTIL_OUR_TTS,
        ui_mode=bridge.UI_MODE_AUTO,
        api_base="http://127.0.0.1:8875",
        use_adb=True,
        dispatch_async=False,
    )

    assert scheduled
    assert scheduled[0][1] == "native_tts_wakeup_ack"