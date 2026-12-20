"""Root aivs backend guard logic and deploy script contracts."""

from __future__ import annotations

from pathlib import Path

import pytest

from lx04_onebot.device.aivs_backend_guard import (
    GUARD_DIR_DEVICE,
    GUARD_ENABLED_PROP,
    VENDOR_INIT_RC,
    GuardConfig,
    GuardCounters,
    GuardMode,
    aivs_ip_for_mode,
    normalize_host_origin,
    orb_probe_body_looks_valid,
    orb_probe_path,
    should_restart_micolauncher,
    tick_guard,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_orb_probe_body_matches_apk_contract() -> None:
    assert orb_probe_body_looks_valid('{"orb_state":"idle","subtitle":""}')
    assert not orb_probe_body_looks_valid("<html>bad</html>")
    assert not orb_probe_body_looks_valid('{"ok":true}')
    assert not orb_probe_body_looks_valid("")


def test_host_origin_normalization() -> None:
    assert normalize_host_origin("http://192.168.1.2:8875/") == "http://192.168.1.2:8875"
    assert orb_probe_path("http://x:9/foo") == "http://x:9/api/orb"
    assert normalize_host_origin("ftp://x") == ""


def test_hysteresis_requires_fail_streak_before_native() -> None:
    cfg = GuardConfig(host_origin="http://10.0.0.8:8875", fail_threshold=3, ok_threshold=2)
    counters = GuardCounters(mode=GuardMode.SUPPRESSED)
    for _ in range(2):
        res = tick_guard(
            counters,
            cfg=cfg,
            network_ready=True,
            host_probe_ok=False,
            current_aivs="127.0.0.1",
        )
        counters = res.counters
        assert not res.mode_changed
    res = tick_guard(
        counters,
        cfg=cfg,
        network_ready=True,
        host_probe_ok=False,
        current_aivs="127.0.0.1",
    )
    assert res.mode_changed
    assert res.new_mode is GuardMode.NATIVE_CLOUD
    assert res.target_aivs == ""


def test_hysteresis_requires_ok_streak_before_suppressed() -> None:
    cfg = GuardConfig(host_origin="http://10.0.0.8:8875", fail_threshold=3, ok_threshold=2)
    counters = GuardCounters(mode=GuardMode.NATIVE_CLOUD)
    res = tick_guard(
        counters,
        cfg=cfg,
        network_ready=True,
        host_probe_ok=True,
        current_aivs="",
    )
    assert not res.mode_changed
    res = tick_guard(
        res.counters,
        cfg=cfg,
        network_ready=True,
        host_probe_ok=True,
        current_aivs="",
    )
    assert res.mode_changed
    assert res.new_mode is GuardMode.SUPPRESSED
    assert res.target_aivs == "127.0.0.1"


def test_network_not_ready_does_not_count_failures() -> None:
    cfg = GuardConfig(host_origin="http://10.0.0.8:8875", fail_threshold=2)
    counters = GuardCounters(consecutive_fail=1, mode=GuardMode.SUPPRESSED)
    res = tick_guard(
        counters,
        cfg=cfg,
        network_ready=False,
        host_probe_ok=False,
        current_aivs="127.0.0.1",
    )
    assert res.counters.consecutive_fail == 0
    assert res.skip_reason == "network_not_ready"


def test_aivs_mapping_and_micolauncher_restart_gate() -> None:
    assert aivs_ip_for_mode(GuardMode.SUPPRESSED) == "127.0.0.1"
    assert aivs_ip_for_mode(GuardMode.NATIVE_CLOUD) == ""
    assert should_restart_micolauncher("127.0.0.1", "")
    assert not should_restart_micolauncher("127.0.0.1", "127.0.0.1")


def test_deploy_scripts_reference_device_paths() -> None:
    deploy = (REPO_ROOT / "scripts" / "deploy-aivs-backend-guard.ps1").read_text(encoding="utf-8")
    undeploy = (REPO_ROOT / "scripts" / "undeploy-aivs-backend-guard.ps1").read_text(encoding="utf-8")
    rc = (REPO_ROOT / "scripts" / "device" / "aivs-backend-guard" / "guard-loop.sh").read_text(
        encoding="utf-8"
    )
    assert GUARD_DIR_DEVICE in deploy
    assert GUARD_ENABLED_PROP in deploy
    assert VENDOR_INIT_RC.split("/")[-1] in deploy
    assert "stop-guard-daemon" in undeploy
    assert "GUARD_LOOP" in rc or "probe_host_orb" in rc
    assert "FAIL_THRESHOLD" in rc
    assert "persist.mi.aivs.ip" in rc


def test_apk_coordination_skips_aivs_when_guard_enabled() -> None:
    handoff = (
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
        / "NativeXiaoaiHandoff.java"
    ).read_text(encoding="utf-8")
    service = (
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
        / "KioskKeepAliveService.java"
    ).read_text(encoding="utf-8")
    assert "isAivsPersistManagedByRootGuard" in handoff
    assert GUARD_ENABLED_PROP.split(".")[-1] in handoff or GUARD_ENABLED_PROP in handoff
    assert "aivsGuardManaged" in service
    assert "skipped=aivs_root_guard" in service