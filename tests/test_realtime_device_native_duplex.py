"""Contract checks for on-device Doubao duplex and telemetry-only host session."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def test_bridge_handoff_payload_requests_device_native() -> None:
    src = (SCRIPTS_DIR / "device_wake_bridge.py").read_text(encoding="utf-8")
    assert '"device_native_duplex": bool(use_adb)' in src
    assert '"playback_sink": "device_native" if use_adb else "wav_orb"' in src
    assert "/api/realtime/device/duplex-bootstrap" in src


def test_server_exposes_device_telemetry_routes() -> None:
    src = (REPO_ROOT / "src" / "lx04_onebot" / "web" / "server.py").read_text(encoding="utf-8")
    assert "/api/realtime/device/duplex-bootstrap" in src
    assert "/api/realtime/device/telemetry" in src


def test_device_native_backend_module() -> None:
    src = (REPO_ROOT / "src" / "lx04_onebot" / "realtime" / "device_native.py").read_text(encoding="utf-8")
    assert "class DeviceNativeDuplexRealtimeBackend" in src
    assert "device_native_duplex" in src