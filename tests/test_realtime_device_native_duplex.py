"""Contract checks for on-device Doubao duplex and telemetry-only host session."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def test_bridge_handoff_payload_requests_device_native() -> None:
    src = (SCRIPTS_DIR / "device_wake_bridge.py").read_text(encoding="utf-8")
    assert '"device_native_duplex": bool(native_duplex_armed)' in src
    assert '"device_native"' in src
    assert "/api/realtime/device/duplex-bootstrap" in src
    assert "/v1/realtime-duplex/stop" in src


def test_handoff_skips_host_mic_uplink_when_native_duplex_armed() -> None:
    """Late ACTION_START_REALTIME_MIC must not run when on-device duplex is already armed."""
    src = (SCRIPTS_DIR / "device_wake_bridge.py").read_text(encoding="utf-8")
    assert "native_duplex_armed = arm_device_realtime_native_duplex(" in src
    assert "if not mic_factory_set and not native_duplex_armed:" in src
    assert "if mic_factory_set and not native_duplex_armed:" in src


def test_arm_realtime_mic_uplink_ignores_when_native_duplex_active() -> None:
    helper = (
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
    src = helper.read_text(encoding="utf-8")
    arm = src[
        src.index("public static boolean armRealtimeMicUplink")
        : src.index("public static void setRealtimeCallRouteAllowed")
    ]
    ignore_idx = arm.index("realtime_mic ignore arm; native duplex active")
    clear_idx = arm.index("realtimeDuplexNative = false")
    assert ignore_idx < clear_idx
    assert "if (realtimeDuplexNative)" in arm


def test_server_exposes_device_telemetry_routes() -> None:
    src = (REPO_ROOT / "src" / "lx04_onebot" / "web" / "server.py").read_text(encoding="utf-8")
    assert "/api/realtime/device/duplex-bootstrap" in src
    assert "/api/realtime/device/telemetry" in src


def test_device_native_backend_module() -> None:
    src = (REPO_ROOT / "src" / "lx04_onebot" / "realtime" / "device_native.py").read_text(encoding="utf-8")
    assert "class DeviceNativeDuplexRealtimeBackend" in src
    assert "device_native_duplex" in src


def test_device_native_telemetry_updates_preview_orb() -> None:
    runtime_src = (REPO_ROOT / "src" / "lx04_onebot" / "web" / "runtime.py").read_text(encoding="utf-8")
    assert "set_preview_orb_state" in runtime_src.split("def ingest_device_native_telemetry", 1)[1]
    host_src = (REPO_ROOT / "src" / "lx04_onebot" / "realtime" / "host_session.py").read_text(encoding="utf-8")
    assert "prev_orb" in host_src.split("def apply_device_native_telemetry", 1)[1]
    bridge_src = (SCRIPTS_DIR / "device_wake_bridge.py").read_text(encoding="utf-8")
    assert "_try_phonebox_push_orb" in bridge_src.split("def poll_realtime_session_status", 1)[1]
