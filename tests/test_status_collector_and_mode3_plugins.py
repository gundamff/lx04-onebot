"""PC-only coverage for status collector, Mode 3 local_loopback, and plugin adapters."""

from __future__ import annotations

import asyncio
import json
import threading
import urllib.request
from dataclasses import replace
from pathlib import Path

import pytest

from lx04_onebot.config import RealtimeVoiceConfig, load_config
from lx04_onebot.plugins import (
    PluginInstallTarget,
    load_plugin_adapter,
    load_plugin_manifests,
)
from lx04_onebot.realtime import (
    LocalLoopbackRealtimeBackend,
    RealtimeAudioChunk,
    RealtimeVoiceBackendStub,
    create_realtime_backend,
)
from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_status_collector_writes_local_json_without_fake_live_numbers(tmp_path: Path) -> None:
    import importlib.util

    collector_path = REPO_ROOT / "plugins" / "quota-status-board" / "collector.py"
    spec = importlib.util.spec_from_file_location("quota_collector_under_test", collector_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    feeds = tmp_path / "feeds"
    feeds.mkdir()
    cursor_feed = feeds / "cursor.local.json"
    cursor_feed.write_text(
        json.dumps({"used": 12, "limit": 100, "unit": "fast req", "reset_hint": "test"}),
        encoding="utf-8",
    )
    sources = tmp_path / "status.sources.local.toml"
    sources.write_text(
        "\n".join(
            [
                f'output_path = "{(tmp_path / "status.local.json").as_posix()}"',
                "carousel_interval_seconds = 9",
                "[sources.opencode_go]",
                "enabled = true",
                f'feed_file = "{(feeds / "missing-opencode.json").as_posix()}"',
                "[sources.cursor]",
                "enabled = true",
                f'feed_file = "{cursor_feed.as_posix()}"',
                "[sources.gemini_antigravity]",
                "enabled = false",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    out = mod.write_status_local(sources_path=sources, secrets_file=tmp_path / "secrets.local.json")
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["data_source"] == "local_collector"
    assert data["hardware_verified"] is False
    by_id = {q["id"]: q for q in data["quotas"]}
    assert by_id["cursor"]["status"] == "ok"
    assert by_id["cursor"]["used"] == 12
    assert by_id["cursor"]["limit"] == 100
    # Missing / disabled sources must NOT invent sample live numbers (e.g. 320/1000).
    assert by_id["opencode-go"]["status"] == "unavailable"
    assert by_id["opencode-go"]["used"] == 0
    assert by_id["opencode-go"]["limit"] == 0
    assert by_id["gemini-antigravity"]["status"] == "unavailable"
    assert by_id["gemini-antigravity"]["used"] == 0


def test_status_local_override_preferred_by_web_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    local = tmp_path / "config" / "status.local.json"
    local.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "data_source": "local_collector",
                "quotas": [{"id": "cursor", "name": "Cursor", "used": 1, "limit": 2, "status": "ok"}],
            }
        ),
        encoding="utf-8",
    )
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    runtime.config = replace(
        runtime.config,
        web=replace(runtime.config.web, status_data_file=str(REPO_ROOT / "config" / "status.sample.json")),
    )
    payload = runtime.get_status_dashboard_data()
    assert payload["loaded_from"].endswith("status.local.json")
    assert payload["data_source"] == "local_collector"
    assert payload["quotas"][0]["used"] == 1


def test_local_loopback_realtime_backend_echoes_text_and_accepts_audio() -> None:
    async def _run() -> None:
        backend = create_realtime_backend(RealtimeVoiceConfig(provider="local_loopback"))
        assert isinstance(backend, LocalLoopbackRealtimeBackend)
        assert backend.IMPLEMENTED is True
        info = await backend.describe()
        assert info.implemented is True
        reply = await backend.submit_text_turn("你好 loopback")
        assert "你好 loopback" in reply
        await backend.send_audio(RealtimeAudioChunk(data=b"\x00\x01", sample_rate_hz=16000))
        await backend.close_session()

        stub = create_realtime_backend(RealtimeVoiceConfig(provider="openai_realtime"))
        assert isinstance(stub, RealtimeVoiceBackendStub)
        with pytest.raises(NotImplementedError):
            await stub.open_session()

    asyncio.run(_run())


def test_plugin_adapters_start_on_pc_without_lx04(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    persona = tmp_path / "config" / "feeds"
    persona.mkdir(parents=True)
    persona_file = persona / "dsh-persona.local.json"
    persona_file.write_text(
        json.dumps({"name": "测试角色", "mood": "joy", "summary": "pc persona"}),
        encoding="utf-8",
    )
    (tmp_path / "config" / "dsh-tavern-companion.local.toml").write_text(
        f'persona_file = "{persona_file.as_posix()}"\n',
        encoding="utf-8",
    )

    manifests = {m.plugin_id: m for m in load_plugin_manifests(REPO_ROOT / "plugins")}
    for plugin_id in ("astrbot-companion", "dsh-tavern-companion", "hermes-companion", "quota-status-board"):
        adapter = load_plugin_adapter(manifests[plugin_id], REPO_ROOT / "plugins")
        assert adapter.manifest.plugin_id == plugin_id

        async def _lifecycle() -> None:
            await adapter.start(PluginInstallTarget.PC, {})
            st = await adapter.status()
            assert st.implemented is True
            assert st.running is True
            await adapter.stop()
            st2 = await adapter.status()
            assert st2.running is False

        asyncio.run(_lifecycle())

    # Hermes handoff hook is PC-callable and never claims Nabu APK work.
    hermes = load_plugin_adapter(manifests["hermes-companion"], REPO_ROOT / "plugins")

    async def _hermes() -> None:
        await hermes.start(PluginInstallTarget.PC, {})
        seen: list[dict] = []
        hermes.register_handoff_hook(lambda p: seen.append(dict(p)))  # type: ignore[attr-defined]
        hermes.emit_handoff({"provider": "local_loopback", "reason": "unit-test"})  # type: ignore[attr-defined]
        snap = hermes.session_status()  # type: ignore[attr-defined]
        assert snap["nabu_apk_touched"] is False
        assert seen and seen[0]["provider"] == "local_loopback"
        await hermes.stop()

    asyncio.run(_hermes())


def test_web_mode3_local_loopback_chat_and_connection(tmp_path: Path) -> None:
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    runtime.config = replace(
        cfg,
        conversation=replace(cfg.conversation, mode="realtime_voice"),
        realtime=replace(cfg.realtime, provider="local_loopback"),
        tts=replace(cfg.tts, output_dir=str(tmp_path / "audio_cache"), play_audio=False, provider="wav_fallback"),
    )
    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn_req = urllib.request.Request(
            f"{base}/api/connection/test",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(conn_req, timeout=10) as resp:
            conn = json.loads(resp.read().decode("utf-8"))
        assert conn["ok"] is True
        assert conn["provider"] == "local_loopback"

        chat_payload = json.dumps({"text": "模式三联调", "play_on_host_speaker": False}).encode("utf-8")
        chat_req = urllib.request.Request(
            f"{base}/api/chat",
            data=chat_payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(chat_req, timeout=20) as resp:
            chat = json.loads(resp.read().decode("utf-8"))
        assert chat["handled"] is True
        assert chat["reply_source"].startswith("realtime:local_loopback")
        assert "模式三联调" in chat["reply_text"]
    finally:
        server.shutdown()
