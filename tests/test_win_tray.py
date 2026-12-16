"""Windows tray + login shortcut helpers. GUI loop is Windows-only and not started here."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from lx04_onebot.win_tray import (
    STARTUP_LINK_NAME,
    log_path,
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
