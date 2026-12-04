"""Tests for the three-part repo separation and LX04/X08E safety guardrails in flash/."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
FLASH_DIR = REPO_ROOT / "flash"
PLUGINS_DIR = REPO_ROOT / "plugins"
APP_SRC_DIR = REPO_ROOT / "src" / "lx04_onebot"


def test_three_part_repository_boundaries() -> None:
    # 1. No root LICENSE file (license remains TBD)
    assert not (REPO_ROOT / "LICENSE").exists()
    assert not (REPO_ROOT / "LICENSE.txt").exists()

    # 2. Flashing scripts live in top-level flash/, NEVER inside src/lx04_onebot/ or device/
    assert (FLASH_DIR / "README.md").is_file()
    assert (FLASH_DIR / "_guard_lx04.ps1").is_file()
    assert (FLASH_DIR / "01-check-device.ps1").is_file()
    assert (FLASH_DIR / "02-backup-device.ps1").is_file()
    assert (FLASH_DIR / "03-flash-sp55-guide.md").is_file()
    assert (FLASH_DIR / "04-install-app-and-grant.ps1").is_file()
    assert (FLASH_DIR / "05-capture-logcat-sp55.ps1").is_file()
    assert (FLASH_DIR / "check-lx04-adb.sh").is_file()

    assert list(APP_SRC_DIR.rglob("*.ps1")) == []
    assert list(APP_SRC_DIR.rglob("*.sh")) == []
    assert list((REPO_ROOT / "device").rglob("*.ps1")) == []
    assert list((REPO_ROOT / "device").rglob("*.sh")) == []

    # 3. No bundled firmware images or APKs in flash/
    forbidden_exts = {".img", ".bin", ".zip", ".rar", ".7z", ".apk", ".apks"}
    for f in FLASH_DIR.rglob("*"):
        if f.is_file():
            assert f.suffix.lower() not in forbidden_exts, f"Forbidden binary in flash/: {f}"

    # 4. src/lx04_onebot/plugins/ contains ONLY host-side loader/registry & abstract interface
    internal_plugin_py = sorted(p.name for p in (APP_SRC_DIR / "plugins").glob("*.py"))
    assert internal_plugin_py == ["__init__.py", "base.py", "registry.py"]

    # 5. Top-level plugins/ holds schema & PC-testable prototype adapters (not inside src/)
    assert (PLUGINS_DIR / "plugin-manifest.schema.json").is_file()
    schema = json.loads((PLUGINS_DIR / "plugin-manifest.schema.json").read_text(encoding="utf-8"))
    assert "plugin_id" in schema["required"]
    for plugin_id in ("astrbot-companion", "dsh-tavern-companion", "hermes-companion", "quota-status-board"):
        manifest = json.loads((PLUGINS_DIR / plugin_id / "plugin.json").read_text(encoding="utf-8"))
        assert manifest["status"] == "prototype"
        assert manifest["entrypoint"].endswith("Adapter")
        assert (PLUGINS_DIR / plugin_id / "adapter.py").is_file()
        # Platform business code must not leak into host package
        assert not (APP_SRC_DIR / "plugins" / f"{plugin_id.replace('-', '_')}.py").exists()


def test_flash_docs_include_required_warnings_and_rom_reference() -> None:
    flash_readme = (FLASH_DIR / "README.md").read_text(encoding="utf-8")
    flash_guide = (FLASH_DIR / "03-flash-sp55-guide.md").read_text(encoding="utf-8")
    device_readme = (REPO_ROOT / "device" / "README.md").read_text(encoding="utf-8")

    for text in (flash_readme, flash_guide):
        assert "2026-12-04" in text
        assert "尚未实机验证" in text
        assert "LX04" in text
        assert "X08E" in text
        assert "https://xiaoai.qgmzmy.me/lx04/rom" in text
        assert "SP5.5" in text
        assert "mi_AS04-rom-user-2.6.8.rar" in text

    # device/README.md points flashing scripts to standalone flash/
    assert "../flash/README.md" in device_readme


def _run_ps_identity_check(props: dict[str, str]) -> dict[str, object]:
    guard = (FLASH_DIR / "_guard_lx04.ps1").resolve()
    pairs = "; ".join(f"'{k}' = '{v}'" for k, v in props.items())
    cmd = (
        f". '{guard}'; "
        f"$r = Test-Lx04DeviceIdentity -Props @{{ {pairs} }}; "
        f"$r | ConvertTo-Json -Compress"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(proc.stdout.strip())


@pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell") is None,
    reason="PowerShell 5.1 guard verification runs on Windows",
)
def test_powershell_guard_rejects_x08e_and_unknown_and_accepts_lx04() -> None:
    # Must REJECT X08E
    x08e = _run_ps_identity_check(
        {
            "ro.product.model": "X08E",
            "ro.product.device": "x08e",
            "ro.build.fingerprint": "xiaomi/x08e/x08e:8.1.0/OPM1/1:user/release-keys",
        }
    )
    assert x08e["Allowed"] is False

    # Must REJECT even if LX04 appears alongside X08E (safety wins)
    mixed = _run_ps_identity_check(
        {
            "ro.product.model": "LX04",
            "ro.product.device": "x08e",
        }
    )
    assert mixed["Allowed"] is False

    # Must REJECT unknown / empty non-LX04 devices
    unknown = _run_ps_identity_check(
        {
            "ro.product.model": "Pixel 7",
            "ro.product.device": "panther",
        }
    )
    assert unknown["Allowed"] is False

    # Must ACCEPT verified LX04 props
    lx04 = _run_ps_identity_check(
        {
            "ro.product.model": "LX04",
            "ro.product.device": "lx04",
            "ro.build.fingerprint": "xiaomi/lx04/lx04:8.1.0/OPM1/2.99.99:userdebug/test-keys",
        }
    )
    assert lx04["Allowed"] is True


@pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell") is None,
    reason="PowerShell 5.1 dry-run verification runs on Windows",
)
def test_powershell_flash_scripts_dry_run_cleanly() -> None:
    for script_name in (
        "01-check-device.ps1",
        "02-backup-device.ps1",
        "04-install-app-and-grant.ps1",
        "05-capture-logcat-sp55.ps1",
    ):
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(FLASH_DIR / script_name),
                "-DryRun",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert proc.returncode == 0, f"{script_name} failed: {proc.stderr}"
        assert "LX04" in proc.stdout
        assert "X08E" in proc.stdout
        assert "2026-12-04" in proc.stdout
