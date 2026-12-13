"""Stop button during device_native_duplex + listening visibility contracts."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def test_bridge_stall_watchdog_includes_mic_activity() -> None:
    src = (SCRIPTS_DIR / "device_wake_bridge.py").read_text(encoding="utf-8")
    block = src.split("def poll_realtime_session_status", 1)[1].split("def ", 1)[0]
    assert "mic_bytes_sent" in block
    assert "mic_frames_sent" in block


def test_bridge_control_stop_turn_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    import device_wake_bridge

    calls: list[str] = []

    def _fake_stop(**kwargs: object) -> dict:
        calls.append(str(kwargs.get("reason")))
        return {"ok": True, "was_realtime": False}

    monkeypatch.setattr(device_wake_bridge, "stop_active_turn_on_bridge", _fake_stop)
    monkeypatch.setenv("LX04_BRIDGE_CONTROL_PORT", "58991")
    httpd = device_wake_bridge._start_bridge_control_server(api_base="http://127.0.0.1:8875")
    assert httpd is not None
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:58991/v1/stop-turn",
            data=json.dumps({"reason": "stop_btn"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        assert body["ok"] is True
        assert calls == ["stop_btn"]
    finally:
        httpd.shutdown()
        httpd.server_close()
        device_wake_bridge._BRIDGE_CONTROL_SERVER = None


def test_stop_active_turn_stops_realtime_session_not_interrupt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from lx04_onebot.config import load_config, save_config_toml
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
    session = MagicMock()
    session.is_running = True
    session.interrupt = MagicMock()

    with runtime._lock:
        runtime._realtime_session = session
        runtime._realtime_device_handoff = True
        runtime._realtime_playback_sink_name = "device_native"
        from lx04_onebot.web.runtime import OrbDisplayState

        runtime._orb_state = OrbDisplayState.LISTENING

    stopped: list[str] = []
    monkeypatch.setattr(runtime, "stop_realtime_host_session", lambda: stopped.append("stop") or {"ok": True})
    monkeypatch.setattr(
        "lx04_onebot.wake_bridge_control.request_wake_bridge_stop_turn",
        lambda reason: stopped.append(f"bridge:{reason}") or True,
    )

    res = runtime.stop_active_turn(reason="stop_btn", push_phonebox=False, stop_speaker=False)
    assert res["ok"] is True
    assert res["realtime_stopped"] is True
    assert "stop" in stopped
    assert "bridge:stop_btn" in stopped
    session.interrupt.assert_not_called()


def test_orb_snapshot_exposes_listening_capture(tmp_path: Path) -> None:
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
    runtime.ingest_device_native_telemetry(
        {"orb_state": "speaking", "assistant_text": "hi", "ready": True, "running": True}
    )
    runtime.ingest_device_native_telemetry(
        {"orb_state": "listening", "assistant_text": "hi", "ready": True, "running": True}
    )
    snap = runtime.get_orb_snapshot()
    assert snap["orb_state"] == "listening"
    assert snap["listening_capture_active"] is False
    assert "等你说话" in snap["subtitle"]

    runtime.ingest_device_native_telemetry(
        {
            "orb_state": "listening",
            "user_text": "test",
            "assistant_text": "hi",
            "ready": True,
            "running": True,
        }
    )
    snap2 = runtime.get_orb_snapshot()
    assert snap2["listening_capture_active"] is True


def test_phonebox_static_listening_banner_contract() -> None:
    orb = (REPO_ROOT / "src" / "lx04_onebot" / "web" / "static" / "phonebox-orb.html").read_text(
        encoding="utf-8"
    )
    pet = (REPO_ROOT / "src" / "lx04_onebot" / "web" / "static" / "phonebox-dsh-pet.html").read_text(
        encoding="utf-8"
    )
    assert "listening_capture_active" in orb
    assert "pb-listening-banner" in orb
    assert "listening_capture_active" in pet
    assert "pet-listen-banner" in pet


def test_stop_active_turn_cancels_resuppress_timer_and_stops_native_duplex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    import device_wake_bridge as bridge

    bridge.reset_realtime_handoff_state(clear_cached_mode=True)
    events: list[str] = []
    monkeypatch.setattr(
        bridge,
        "stop_device_realtime_native_duplex",
        lambda *, epoch=0, use_adb=True, reason="": events.append(f"stop_duplex:{epoch}:{reason}") or True,
    )
    monkeypatch.setattr(bridge, "_stop_realtime_mic_uplink", lambda **_: events.append("stop_mic"))
    monkeypatch.setattr(bridge, "_stop_tts_via_service", lambda: None)
    monkeypatch.setattr(bridge, "_release_mute_guard", lambda *a, **k: True)
    monkeypatch.setattr(bridge, "_device_local_restore", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_allow_mico_play_audio", lambda *a, **k: True)
    monkeypatch.setattr(bridge, "api_json", lambda path, *a, **k: events.append(f"api:{path}") or {"ok": True})
    monkeypatch.setattr(bridge, "hangup_to_standby", lambda **_: events.append("hangup") or True)
    monkeypatch.setattr(bridge, "_suppress_competing_playback", lambda: events.append("unexpected_resuppress"))

    with bridge._lock:
        bridge._in_call = True
        bridge._wake_epoch = 60
        bridge._realtime_session_active = True
        bridge._realtime_session_epoch = 60
        bridge._realtime_native_duplex_active = True
        bridge._realtime_native_duplex_epoch = 60

    bridge._schedule_realtime_native_resuppress(0.2, epoch=60, use_adb=True, reason="test")
    res = bridge.stop_active_turn_on_bridge(reason="stop_btn", use_adb=True, api_base="http://127.0.0.1:8875")
    assert res["ok"] is True
    assert res["was_realtime"] is True
    assert bridge._realtime_native_resuppress_timer is None
    assert "stop_duplex:60:stop_btn" in events
    assert "hangup" in events
    import time

    time.sleep(0.25)
    assert "unexpected_resuppress" not in events
    bridge.reset_realtime_handoff_state(clear_cached_mode=True)