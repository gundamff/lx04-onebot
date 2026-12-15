"""Unified device telemetry events + local agent tool bridge tests."""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

from lx04_onebot.config import (
    AppConfig,
    ConversationConfig,
    OneBotConfig,
    PhoneBoxConfig,
    PipelineConfig,
    RealtimeLocalAgentSettings,
    RealtimeVoiceConfig,
    save_config_toml,
)
from lx04_onebot.models import AgentReply
from lx04_onebot.realtime.base import RealtimeEvent, RealtimeToolCall
from lx04_onebot.realtime.device_native import DeviceNativeDuplexRealtimeBackend
from lx04_onebot.realtime.host_session import RealtimeHostConfig, RealtimeHostSession
from lx04_onebot.realtime.local_agent import RealtimeLocalAgentConfig, RealtimeLocalAgentExecutor
from lx04_onebot.realtime.telemetry_events import parse_telemetry_events
from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_runtime(tmp_path: Path, **overrides: Any) -> PreviewRuntime:
    cfg = AppConfig(
        conversation=ConversationConfig(mode="realtime_voice"),
        pipeline=PipelineConfig(
            single_device_fast_wake=bool(overrides.get("single_device_fast_wake", False)),
        ),
        realtime=RealtimeVoiceConfig(
            provider="doubao_seeduplex",
            handoff_after_xiaoai_wake=True,
        ),
        phonebox=PhoneBoxConfig(
            enabled=True,
            agent_url="http://127.0.0.1:8765",
            orb_page_id="laoai-dsh-pet",
            public_base_url="http://192.168.10.20:8875",
        ),
        onebot=overrides.get("onebot", OneBotConfig()),
        realtime_local_agent=overrides.get(
            "realtime_local_agent",
            RealtimeLocalAgentSettings(enabled=True, mode="stub"),
        ),
    )
    local = tmp_path / "config.local.toml"
    secrets = tmp_path / "secrets.local.json"
    save_config_toml(cfg, local)
    if overrides.get("with_api_key", True):
        secrets.write_text(
            json.dumps({"realtime_api_key": "test-doubao-key"}, ensure_ascii=False),
            encoding="utf-8",
        )
    rt = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=local,
        secrets_path=secrets,
        plugins_dir=REPO_ROOT / "plugins",
    )
    rt._refresh_realtime_local_agent_executor()
    return rt


def test_parse_telemetry_events_tool_call() -> None:
    payload = {
        "events": [
            {
                "kind": "tool_call",
                "text": "run_local_agent_task",
                "call_id": "c-1",
                "name": "run_local_agent_task",
                "arguments": {"task": "查D盘空间"},
            }
        ]
    }
    evs = parse_telemetry_events(payload)
    assert len(evs) == 1
    assert evs[0].kind == "tool_call"
    assert evs[0].metadata.get("call_id") == "c-1"


def test_device_native_unified_events_drive_host_loop(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)

    async def _run() -> None:
        backend = DeviceNativeDuplexRealtimeBackend(RealtimeVoiceConfig(provider="doubao_seeduplex"))
        session = RealtimeHostSession(
            backend,
            orb=runtime,
            config=RealtimeHostConfig(thinking_delay_seconds=5.0),
        )
        await session.start()
        try:
            fed = session.ingest_external_events(
                [
                    RealtimeEvent(
                        kind="user_transcript",
                        text="你好",
                        metadata={"provider": "device_native_duplex", "final": True},
                    ),
                    RealtimeEvent(
                        kind="assistant_text",
                        text="在的",
                        metadata={"provider": "device_native_duplex"},
                    ),
                ]
            )
            assert fed == 2
            await asyncio.sleep(0.08)
            snap = runtime.get_orb_snapshot()
            assert snap["caption_user"] == "你好"
            assert snap["caption_ai"] == "在的"
        finally:
            await session.stop()
            runtime.close()

    asyncio.run(_run())


def test_local_agent_stub_executor() -> None:
    ex = RealtimeLocalAgentExecutor(RealtimeLocalAgentConfig(enabled=True, mode="stub"))
    out = ex.execute_sync(
        RealtimeToolCall(name="run_local_agent_task", arguments={"task": "写一首关于鹈鹕的诗"}, call_id="x1")
    )
    assert "鹈鹕" in out


def test_handle_tool_call_queues_device_submit_command(tmp_path: Path) -> None:
    rt = _make_runtime(tmp_path)
    try:
        rt.start_realtime_host_session(device_native_duplex=True, playback_sink_mode="device_native")
        tc = RealtimeToolCall(
            name="run_local_agent_task",
            call_id="dev-22",
            arguments={"task": "测试任务"},
            provider="doubao_seeduplex",
        )
        asyncio.run(rt._handle_realtime_tool_call(tc))
        cmds = rt._pop_device_pending_commands()
        assert len(cmds) == 1
        assert cmds[0]["type"] == "submit_tool_result"
        assert cmds[0]["call_id"] == "dev-22"
        assert "测试任务" in cmds[0]["output"]
    finally:
        rt.close()


def test_single_device_fast_wake_promoted_on_device_sync(tmp_path: Path) -> None:
    rt = _make_runtime(tmp_path, single_device_fast_wake=True)
    payload = rt.build_device_sync_config(
        service_origin="http://192.168.10.20:8875",
        phonebox_agent_url="http://127.0.0.1:8765",
    )
    assert payload["wake_trigger_policy"] == "local_vpm_single_device"
    assert payload["phonebox_agent_url"] == "http://192.168.10.20:8875"
    rt.close()


def test_phonebox_goto_proxy_route(tmp_path: Path) -> None:
    rt = _make_runtime(tmp_path)
    calls: list[str] = []

    class _FakePb:
        def __init__(self, base: str, timeout: float = 2.0) -> None:
            calls.append(base)

        def goto_page(self, page: str, *, countdown: int = 0) -> dict[str, Any]:
            calls.append(page)
            return {"ok": True}

        def push_value(self, key: str, payload: dict[str, Any], *, ttl: int | None = None) -> dict[str, Any]:
            return {"ok": True}

    import lx04_onebot.web.runtime as rt_mod

    orig = rt_mod.PhoneBoxClient
    rt_mod.PhoneBoxClient = _FakePb  # type: ignore[misc]
    server = create_web_server(rt, host="127.0.0.1", port=0)
    _, port = server.server_address
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        import urllib.request

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/goto/laoai-dsh-pet?countdown=0",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        assert body.get("ok") is True
        assert "laoai-dsh-pet" in calls
    finally:
        server.shutdown()
        server.server_close()
        rt_mod.PhoneBoxClient = orig  # type: ignore[misc]
        rt.close()


def test_hangup_skips_phonebox_home_after_native_duplex() -> None:
    src = (REPO_ROOT / "scripts" / "device_wake_bridge.py").read_text(encoding="utf-8")
    assert "skip_pb_home" in src
    assert "was_native_duplex" in src.split("def hangup_to_standby", 1)[1][:2500]


def test_disabled_local_agent_clears_stale_device_tools_on_sync(tmp_path: Path) -> None:
    rt = _make_runtime(
        tmp_path,
        realtime_local_agent=RealtimeLocalAgentSettings(enabled=False, mode="stub"),
    )
    try:
        payload = rt.build_device_sync_config(
            service_origin="http://192.168.10.20:8875",
            phonebox_agent_url="http://127.0.0.1:8765",
        )
        assert payload["realtime"]["local_tools"] == []
    finally:
        rt.close()


def test_disabled_local_agent_still_returns_tool_result(tmp_path: Path) -> None:
    rt = _make_runtime(
        tmp_path,
        realtime_local_agent=RealtimeLocalAgentSettings(enabled=False, mode="stub"),
    )
    try:
        rt.start_realtime_host_session(device_native_duplex=True, playback_sink_mode="device_native")
        tc = RealtimeToolCall(
            name="run_local_agent_task",
            call_id="dev-disabled-1",
            arguments={"task": "查D盘空间"},
            provider="doubao_seeduplex",
        )
        asyncio.run(rt._handle_realtime_tool_call(tc))
        cmds = rt._pop_device_pending_commands()
        assert len(cmds) == 1
        assert cmds[0]["call_id"] == "dev-disabled-1"
        assert "未启用" in cmds[0]["output"]
    finally:
        rt.close()


def test_realtime_local_agent_onebot_reverse_ws_uses_persistent_gateway(tmp_path: Path) -> None:
    rt = _make_runtime(
        tmp_path,
        realtime_local_agent=RealtimeLocalAgentSettings(enabled=True, mode="onebot"),
        onebot=OneBotConfig(
            mode="reverse_ws",
            backend_type="dsh",
            reverse_ws_url="ws://127.0.0.1:6203/ws",
        ),
    )
    try:
        calls: list[tuple[str, float]] = []

        def _fake_ask(transcript: Any, timeout: float) -> AgentReply:
            calls.append((transcript.text, timeout))
            return AgentReply(text="D 盘剩余约 2.65 TB。", source="onebot")

        rt._ask_persistent_onebot_blocking = _fake_ask  # type: ignore[method-assign]
        executor = rt._realtime_local_agent_executor
        assert executor is not None and executor.enabled
        out = asyncio.run(
            executor.execute_async(
                RealtimeToolCall(
                    name="run_local_agent_task",
                    call_id="dev-33",
                    arguments={"task": "检测D盘剩余空间"},
                    provider="doubao_seeduplex",
                )
            )
        )
        assert "2.65 TB" in out
        assert calls and "检测D盘剩余空间" in calls[0][0]
    finally:
        rt.close()
