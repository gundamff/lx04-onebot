"""Windows tray + login shortcut helpers. GUI loop is Windows-only and not started here."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from lx04_onebot.win_tray import (
    STARTUP_LINK_NAME,
    log_path,
    login_launcher,
    needs_stdio_redirect,
    resolve_pythonw,
    serve_arguments,
    settings_url,
    startup_shortcut,
)


def test_settings_url_uses_loopback_when_bound_to_all_interfaces() -> None:
    assert settings_url("0.0.0.0", 8875) == "http://127.0.0.1:8875/phonebox/settings"
    assert settings_url("::", 8875) == "http://127.0.0.1:8875/phonebox/settings"
    assert settings_url("192.168.31.232", 8875) == "http://192.168.31.232:8875/phonebox/settings"


def test_serve_arguments_keep_lan_bind() -> None:
    assert serve_arguments("0.0.0.0", 8875) == "-m lx04_onebot --serve --host 0.0.0.0 --port 8875"


def test_resolve_pythonw_prefers_sibling_windowless_interpreter(tmp_path: Path) -> None:
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    python = scripts / "python.exe"
    pythonw = scripts / "pythonw.exe"
    python.write_text("", encoding="utf-8")
    pythonw.write_text("", encoding="utf-8")
    assert resolve_pythonw(python) == str(pythonw)

    bare = tmp_path / "python.exe"
    bare.write_text("", encoding="utf-8")
    assert resolve_pythonw(bare) == str(bare)


def test_startup_shortcut_matches_phonebox_startup_folder(tmp_path: Path) -> None:
    appdata = tmp_path / "Roaming"
    link = startup_shortcut(appdata)
    assert link.name == STARTUP_LINK_NAME
    assert link.name == "老爱桌面.lnk"
    assert link.parent == appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def test_log_path_sits_beside_phonebox_local_logs(tmp_path: Path) -> None:
    assert log_path(tmp_path) == tmp_path / "lx04-onebot" / "agent.log"


def test_stdio_redirect_only_when_pythonw_has_no_console() -> None:
    assert needs_stdio_redirect(None, None) is True
    assert needs_stdio_redirect(sys.stdout, None) is True
    assert needs_stdio_redirect(sys.stdout, sys.stderr) is False


def test_run_tray_is_windows_only() -> None:
    from lx04_onebot.win_tray import run_tray

    if sys.platform == "win32":
        pytest.skip("tray loop is exercised on Windows, not in this Linux run")
    with pytest.raises(RuntimeError, match="Windows"):
        run_tray(
            settings_url="http://127.0.0.1:8875/phonebox/settings",
            tooltip="老爱桌面",
            on_quit=lambda: None,
            launch_spec=None,
        )


def test_login_launcher_uses_the_repo_script_not_a_personal_path(tmp_path: Path) -> None:
    script = tmp_path / "scripts" / "windows" / "lx04-onebot.ps1"
    script.parent.mkdir(parents=True)
    script.write_text("# launcher\n", encoding="utf-8")
    target, arguments = login_launcher(
        tmp_path,
        "0.0.0.0",
        8875,
        powershell=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
    )
    assert target.endswith("powershell.exe")
    assert f'-File "{script}"' in arguments
    assert "-Action start" in arguments
    assert "-ListenHost 0.0.0.0" in arguments
    assert "-Port 8875" in arguments
    assert "D:\\gits" not in arguments
    assert "D:\\bots" not in arguments


def test_shipped_windows_launcher_is_usable_by_any_clone() -> None:
    text = (Path(__file__).resolve().parents[1] / "scripts" / "windows" / "lx04-onebot.ps1").read_text(
        encoding="utf-8-sig"
    )
    assert "D:\\gits" not in text
    assert "D:\\bots" not in text
    assert "PYTHONPATH" in text
    assert 'Join-Path $PSScriptRoot "..\\.."' in text


def test_serve_help_documents_no_tray() -> None:
    import os
    import subprocess

    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    completed = subprocess.run(
        [sys.executable, "-m", "lx04_onebot", "--help"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert completed.returncode == 0
    assert "--no-tray" in completed.stdout
    assert "--serve" in completed.stdout


def test_tray_uses_shell32_notify_icon_and_stop_is_race_safe() -> None:
    tray_src = (Path(__file__).resolve().parents[1] / "src" / "lx04_onebot" / "win_tray.py").read_text(
        encoding="utf-8"
    )
    script_src = (
        Path(__file__).resolve().parents[1] / "scripts" / "windows" / "lx04-onebot.ps1"
    ).read_text(encoding="utf-8-sig")
    assert "shell32.Shell_NotifyIconW" in tray_src
    assert "user32.Shell_NotifyIconW" not in tray_src
    assert "Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue" in script_src
    assert "if ($proc.HasExited)" in script_src
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "windows" / "lx04-onebot.ps1"
    assert script_path.read_bytes().startswith(b"\xef\xbb\xbf")
