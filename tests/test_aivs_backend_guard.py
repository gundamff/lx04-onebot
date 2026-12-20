"""Root aivs backend guard logic and deploy script contracts."""

from __future__ import annotations

import shutil
import subprocess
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
    appop_restore_command,
    guard_mode_from_aivs_ip,
    http_body_from_raw_response,
    lan_link_ready,
    micolauncher_play_ok_for_native_cloud,
    micolauncher_saw_ok_for_guard_mode,
    normalize_appop_mode,
    normalize_host_origin,
    normalize_unix_lf,
    orb_probe_body_looks_valid,
    orb_probe_path,
    orb_probe_raw_looks_valid,
    plan_guard_reconcile,
    should_reconcile_mico_play_audio,
    should_restart_micolauncher,
    target_mico_saw_appop_set,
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


def test_lan_network_ready_static_ip_no_default_route() -> None:
    routes = "192.168.31.0/24 dev wlan0 proto kernel scope link src 192.168.31.80"
    assert lan_link_ready(dhcp_wlan0_ip="", route_table_main=routes)
    assert not lan_link_ready(dhcp_wlan0_ip="", route_table_main="")


def test_http_body_extract_without_awk() -> None:
    raw = (
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: application/json\r\n"
        "\r\n"
        '{"orb_state":"idle","subtitle":""}'
    )
    body = http_body_from_raw_response(raw)
    assert orb_probe_body_looks_valid(body)
    assert orb_probe_raw_looks_valid(raw)


def test_guard_mode_sync_from_persist_on_restart() -> None:
    assert guard_mode_from_aivs_ip("127.0.0.1") is GuardMode.SUPPRESSED
    assert guard_mode_from_aivs_ip("") is GuardMode.NATIVE_CLOUD
    assert guard_mode_from_aivs_ip("127.0.0.1\n") is GuardMode.SUPPRESSED

    cfg = GuardConfig(host_origin="http://10.0.0.8:8875", fail_threshold=3, ok_threshold=2)
    counters = GuardCounters(mode=guard_mode_from_aivs_ip(""), consecutive_ok=0)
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
    assert res.target_aivs == "127.0.0.1"


def test_normalize_unix_lf_strips_crlf() -> None:
    assert normalize_unix_lf("a\r\nb\rc\n") == "a\nb\nc\n"
    guard = REPO_ROOT / "scripts" / "device" / "aivs-backend-guard" / "guard-loop.sh"
    text = guard.read_text(encoding="utf-8")
    assert "\r" not in normalize_unix_lf(text)


def test_guard_shell_sources_use_lf_line_endings() -> None:
    guard_dir = REPO_ROOT / "scripts" / "device" / "aivs-backend-guard"
    for rel in (
        "guard-loop.sh",
        "start-guard-daemon.sh",
        "stop-guard-daemon.sh",
        "lib/common.sh",
        "vendor-init/lx04-aivs-backend-guard.rc",
    ):
        data = (guard_dir / rel).read_bytes()
        assert b"\r" not in data, f"{rel} must be LF-only for device shell"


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


def test_appop_normalize_and_reconcile_plan() -> None:
    assert normalize_appop_mode("No operations.") == "default"
    assert normalize_appop_mode("") == "default"
    assert normalize_appop_mode("allow") == "allow"
    saw_line = (
        "SYSTEM_ALERT_WINDOW: allow; time=+2m52s559ms ago; duration=+8s765ms"
    )
    assert normalize_appop_mode(saw_line) == "allow"
    assert normalize_appop_mode("SYSTEM_ALERT_WINDOW: ignore\r") == "ignore"
    assert normalize_appop_mode("garbled: notamode; x=1") == ""
    assert micolauncher_saw_ok_for_guard_mode(GuardMode.SUPPRESSED, "ignore")
    assert not micolauncher_saw_ok_for_guard_mode(GuardMode.SUPPRESSED, saw_line)
    assert not micolauncher_saw_ok_for_guard_mode(GuardMode.SUPPRESSED, "allow")
    assert micolauncher_saw_ok_for_guard_mode(GuardMode.NATIVE_CLOUD, saw_line)
    assert not micolauncher_saw_ok_for_guard_mode(GuardMode.NATIVE_CLOUD, "ignore")
    assert micolauncher_saw_ok_for_guard_mode(
        GuardMode.SUPPRESSED, "garbled: notamode; x=1"
    )
    assert target_mico_saw_appop_set(GuardMode.SUPPRESSED) == "ignore"
    assert target_mico_saw_appop_set(GuardMode.NATIVE_CLOUD) == "default"
    assert not should_reconcile_mico_play_audio(GuardMode.SUPPRESSED)

    plan = plan_guard_reconcile(
        GuardMode.SUPPRESSED,
        current_aivs="127.0.0.1",
        current_saw=saw_line,
        current_play_audio="PLAY_AUDIO: ignore; time=+0s",
    )
    assert plan.set_saw == "ignore"
    assert plan.set_play_audio is None
    assert not plan.restart_micolauncher

    plan_ok = plan_guard_reconcile(
        GuardMode.SUPPRESSED,
        current_aivs="127.0.0.1",
        current_saw="SYSTEM_ALERT_WINDOW: ignore; time=+0s",
        current_play_audio="PLAY_AUDIO: ignore; time=+0s",
    )
    assert plan_ok.set_saw is None

    plan2 = plan_guard_reconcile(
        GuardMode.NATIVE_CLOUD,
        current_aivs="127.0.0.1",
        current_saw="SYSTEM_ALERT_WINDOW: ignore; time=+0s",
        current_play_audio="PLAY_AUDIO: ignore; time=+0s",
    )
    assert plan2.set_saw == "default"
    assert plan2.set_play_audio == "default"
    assert plan2.restart_micolauncher

    assert "default" in appop_restore_command("com.xiaomi.micolauncher", "PLAY_AUDIO", "No operations.")
    assert (
        appop_restore_command(
            "com.xiaomi.micolauncher",
            "SYSTEM_ALERT_WINDOW",
            saw_line,
        )
        == "cmd appops set com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW allow"
    )


def test_guard_reconcile_mock_shell() -> None:
    bash_candidates = [
        Path(r"D:\Program Files\Git\bin\bash.exe"),
        Path(r"C:\Program Files\Git\bin\bash.exe"),
    ]
    bash = shutil.which("bash")
    bash_norm = (bash or "").lower()
    if bash and "windowsapps" not in bash_norm and "system32" not in bash_norm:
        bash_candidates.insert(0, Path(bash))
    bash_path = next((p for p in bash_candidates if p.is_file()), None)
    if bash_path is None:
        pytest.skip("Git Bash not available")
    bash = str(bash_path)
    script = REPO_ROOT / "tests" / "device" / "guard_reconcile_mock_test.sh"
    proc = subprocess.run(
        [bash, str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=60,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    assert proc.returncode == 0, out


def test_deploy_scripts_reference_device_paths() -> None:
    deploy = (REPO_ROOT / "scripts" / "deploy-aivs-backend-guard.ps1").read_text(encoding="utf-8")
    undeploy = (REPO_ROOT / "scripts" / "undeploy-aivs-backend-guard.ps1").read_text(encoding="utf-8")
    rc = (REPO_ROOT / "scripts" / "device" / "aivs-backend-guard" / "guard-loop.sh").read_text(
        encoding="utf-8"
    )
    assert GUARD_DIR_DEVICE in deploy
    assert GUARD_ENABLED_PROP in deploy
    assert VENDOR_INIT_RC.split("/")[-1] in deploy
    assert "Convert-ToUnixLf" in deploy
    assert "BOOT_AUTOSTART" in deploy
    assert "Resolve-AdbPath" in deploy
    assert "Resolve-AdbPath" in undeploy
    assert "stop-guard-daemon" in undeploy
    assert "http_body_from_response" in rc or "probe_host_orb" in rc
    assert "guard_mode_from_aivs" in rc
    assert "FAIL_THRESHOLD" in rc
    assert "reconcile_guard_targets" in rc
    common_sh = (REPO_ROOT / "scripts" / "device" / "aivs-backend-guard" / "lib" / "common.sh").read_text(
        encoding="utf-8"
    )
    assert "reconcile_guard_targets" in common_sh
    assert "micolauncher_saw_ok_for_guard_mode" in common_sh
    assert "| awk" not in common_sh
    assert "command -v awk" not in common_sh
    assert "micolauncher_saw" in deploy
    assert "SYSTEM_ALERT_WINDOW" in undeploy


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
    assert "ensureAivsBackendGuardRunningBestEffort" in handoff
    assert "ensureAivsBackendGuardRunningBestEffort" in service
    assert GUARD_ENABLED_PROP.split(".")[-1] in handoff or GUARD_ENABLED_PROP in handoff
    assert "aivsGuardManaged" in service
    assert "skipped=aivs_root_guard" in service