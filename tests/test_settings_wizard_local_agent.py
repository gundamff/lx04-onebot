"""Settings wizard: realtime_local_agent persistence and anti-reset on partial saves."""

from __future__ import annotations

import json
import threading
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import (
    ConfigError,
    RealtimeLocalAgentSettings,
    load_config,
    save_config_toml,
)
from lx04_onebot.realtime.local_agent import DEFAULT_LOCAL_AGENT_TOOL_NAME
from lx04_onebot.web.runtime import PreviewRuntime
from lx04_onebot.web.server import create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_HTML = REPO_ROOT / "src" / "lx04_onebot" / "web" / "static" / "phonebox-settings.html"


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=8.0) as resp:
        body = json.loads(resp.read().decode("utf-8"))
        return resp.status, body


def test_phonebox_settings_html_has_local_agent_controls() -> None:
    html = STATIC_HTML.read_text(encoding="utf-8")
    for token in (
        'id="dialogueLocalAgentPanel"',
        'id="rlaEnabled"',
        'id="rlaMode"',
        'id="rlaDeclareTools"',
        "交给本地 Agent",
        "run_local_agent_task",
    ):
        assert token in html


def test_wizard_saves_and_reload_realtime_local_agent(tmp_path: Path) -> None:
    local_cfg = tmp_path / "config.local.toml"
    rt = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=local_cfg,
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
        asr_debug_dir=tmp_path / "asr_debug",
    )
    server = create_web_server(rt, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"

        st, saved = _http_json(
            f"{base}/api/settings",
            method="POST",
            payload={
                "realtime_local_agent": {
                    "enabled": True,
                    "mode": "onebot",
                    "declare_tools": True,
                }
            },
        )
        assert st == 200
        rla = saved["settings"]["realtime_local_agent"]
        assert rla["enabled"] is True
        assert rla["mode"] == "onebot"
        assert rla["declare_tools"] is True

        toml_text = local_cfg.read_text(encoding="utf-8")
        assert "enabled = true" in toml_text
        assert 'mode = "onebot"' in toml_text
        assert "declare_tools = true" in toml_text

        reloaded = load_config(local_cfg)
        assert reloaded.realtime_local_agent.enabled is True
        assert reloaded.realtime_local_agent.mode == "onebot"
        assert reloaded.realtime_local_agent.declare_tools is True

        st, fetched = _http_json(f"{base}/api/settings")
        assert st == 200
        assert fetched["settings"]["realtime_local_agent"]["enabled"] is True

        tools = rt._local_agent_tool_declarations()
        assert any(t.get("name") == DEFAULT_LOCAL_AGENT_TOOL_NAME for t in tools)
        assert rt._realtime_local_agent_executor is not None
        assert rt._realtime_local_agent_executor.enabled is True
    finally:
        server.shutdown()
        thread.join(timeout=3.0)
        rt.close()


def test_partial_settings_save_does_not_reset_realtime_local_agent(tmp_path: Path) -> None:
    local_cfg = tmp_path / "config.local.toml"
    rt = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=local_cfg,
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
        asr_debug_dir=tmp_path / "asr_debug",
    )
    try:
        rt.config = replace(
            rt.config,
            realtime_local_agent=RealtimeLocalAgentSettings(
                enabled=True,
                mode="onebot",
                declare_tools=True,
            ),
        )
        save_config_toml(rt.config, local_cfg)

        rt.update_basic_settings({"realtime": {"voice": "zh_female_vv_jupiter_bigtts"}})
        assert rt.config.realtime_local_agent.enabled is True
        assert rt.config.realtime_local_agent.mode == "onebot"
        assert rt.config.realtime_local_agent.declare_tools is True

        reloaded = load_config(local_cfg)
        assert reloaded.realtime_local_agent.enabled is True
        assert reloaded.realtime_local_agent.mode == "onebot"
    finally:
        rt.close()


def test_wizard_rejects_invalid_local_agent_mode(tmp_path: Path) -> None:
    rt = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
        asr_debug_dir=tmp_path / "asr_debug",
    )
    try:
        with pytest.raises(ConfigError, match="realtime_local_agent.mode"):
            rt.update_basic_settings({"realtime_local_agent": {"mode": "invalid_mode"}})
    finally:
        rt.close()