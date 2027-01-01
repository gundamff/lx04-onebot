"""Tests for unified Web UI/API, three conversation modes, realtime stub, and plugin registry."""

from __future__ import annotations

import asyncio
import json
import threading
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path

import pytest

from lx04_onebot.config import (
    ConversationConfig,
    OneBotConfig,
    PipelineConfig,
    RealtimeVoiceConfig,
)
from lx04_onebot.models import DeviceEvent, DeviceEventType
from lx04_onebot.onebot import MockOneBotClient
from lx04_onebot.pipeline import TurnBasedPipeline
from lx04_onebot.plugins import PluginInstallTarget, PluginRegistry, load_plugin_manifests
from lx04_onebot.realtime import RealtimeVoiceBackendStub
from lx04_onebot.tts import ConsoleStubTTS
from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_plugin_manifests_discover_platforms_and_install_targets() -> None:
    manifests = load_plugin_manifests(REPO_ROOT / "plugins")
    registry = PluginRegistry(manifests)
    ids = {m.plugin_id for m in registry.list_plugins()}
    assert {"dsh-tavern-companion", "hermes-companion", "quota-status-board"} <= ids
    # AstrBot plugin moved to standalone https://github.com/gundamff/lx04-astrbot-plugin
    assert "astrbot-companion" not in ids

    speaker_plugins = registry.filter_by_target(PluginInstallTarget.SPEAKER)
    pc_plugins = registry.filter_by_target(PluginInstallTarget.PC)
    assert len(speaker_plugins) >= 3
    assert len(pc_plugins) >= 3


def test_realtime_voice_stub_is_honestly_reserved_and_bypasses_onebot() -> None:
    async def _run() -> None:
        stub = RealtimeVoiceBackendStub(RealtimeVoiceConfig(provider="gemini_live"))
        assert stub.IMPLEMENTED is False
        info = await stub.describe()
        assert info.provider == "gemini_live"
        assert info.implemented is False
        assert info.connected is False
        with pytest.raises(NotImplementedError):
            await stub.open_session()

    asyncio.run(_run())


def test_pipeline_respects_stock_and_realtime_modes() -> None:
    async def _run() -> None:
        gateway = MockOneBotClient()
        tts = ConsoleStubTTS(echo_stdout=False)
        await gateway.start()
        try:
            for mode in ("stock_xiaoai", "realtime_voice"):
                pipe = TurnBasedPipeline(
                    pipeline_config=PipelineConfig(),
                    onebot_config=OneBotConfig(),
                    gateway=gateway,
                    tts=tts,
                    conversation_config=ConversationConfig(mode=mode),
                )
                rec = await pipe.submit_text_turn("不应该走 OneBot")
                assert rec is None
                assert gateway.sent_transcripts == []
        finally:
            await gateway.stop()

    asyncio.run(_run())


def _http_json(url: str, *, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_web_server_end_to_end_settings_orb_chat_tts_and_status(tmp_path: Path) -> None:
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    # Direct audio cache and custom packs into tmp_path so tests leave zero artifacts in workspace
    runtime.config = replace(
        runtime.config,
        tts=replace(runtime.config.tts, output_dir=str(tmp_path / "audio_cache"), play_audio=False),
        display=replace(runtime.config.display, expression_pack_dir=str(tmp_path / "packs")),
        web=replace(runtime.config.web, status_data_file=str(REPO_ROOT / "config" / "status.sample.json")),
    )

    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 1a. Config entry routes redirect to the PhoneBox settings wizard (no legacy preview chrome)
        for route in ("/", "/settings"):
            with urllib.request.urlopen(f"{base}{route}", timeout=5) as resp:
                assert resp.status == 200
                assert resp.geturl().endswith("/phonebox/settings")
                html = resp.read().decode("utf-8")
                assert "配置向导" in html
                assert "额度与编码看板" not in html
                assert '<option value="gemini_live">Google Live（Gemini Live）</option>' in html
                assert '<option value="doubao_seeduplex">豆包 Seeduplex</option>' in html

        # 1b. Orb / status preview pages still serve index.html + Aora Bot markup
        for route in ("/orb", "/status"):
            with urllib.request.urlopen(f"{base}{route}", timeout=5) as resp:
                assert resp.status == 200
                html = resp.read().decode("utf-8")
                assert "LX04-OneBot" in html
                assert "<aora-bot" in html
                assert 'id="aoraFallbackMain"' in html
                assert 'id="orbSvg"' not in html
                assert "/static/webview-compat.js" in html
                assert "/static/aora-fallback.css" in html
                assert 'type="module" src="/static/vendor/aora-bot/aora-bot.js"' not in html
                assert "Powered by" in html
                assert "Aora Bot" in html
                assert "基础设置" not in html

        # 1b. Vendored + compat static assets serve with strict JS/CSS MIME types; traversal blocked
        for asset_path, expected_ct, min_len in (
            ("/static/webview-compat.js", "text/javascript", 500),
            ("/static/aora-fallback.css", "text/css", 500),
            ("/static/app.js", "text/javascript", 1000),
            ("/static/app.css", "text/css", 1000),
            ("/static/vendor/aora-bot/aora-bot.js", "text/javascript", 1000),
            ("/static/vendor/swiper/swiper-bundle.min.js", "text/javascript", 1000),
            ("/static/vendor/swiper/swiper-bundle.min.css", "text/css", 1000),
            ("/static/vendor/chartjs/chart.umd.min.js", "text/javascript", 1000),
            ("/static/vendor/lucide/lucide.min.js", "text/javascript", 1000),
        ):
            with urllib.request.urlopen(f"{base}{asset_path}", timeout=5) as resp:
                assert resp.status == 200
                assert expected_ct in resp.headers.get("Content-Type", "")
                assert len(resp.read()) > min_len

        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"{base}/static/..%2Fserver.py", timeout=5)
        assert exc_info.value.code == 400

        # 2. Settings GET + POST + Aora Bot character config + local secret isolation
        code, settings_data = _http_json(f"{base}/api/settings")
        assert code == 200
        assert settings_data["settings"]["conversation"]["mode"] == "onebot"
        assert settings_data["aora_catalog"]["license"] == "MIT"
        pack_ids = {p["id"] for p in settings_data["expression_packs"]}
        assert {"dot-classic", "beep-neon", "mochi-glass"} <= pack_ids
        assert "aora-cyan" not in pack_ids

        code, updated = _http_json(
            f"{base}/api/settings",
            payload={
                "conversation": {"mode": "onebot"},
                "connection": {
                    "mode": "local_echo_ws",
                    "access_token": "local-only-token",
                },
                "playback": {"play_audio": False},
                "display": {
                    "theme": "beep-neon",
                    "aora_character": "beep",
                    "aora_style": "vector",
                    "aora_variant": "neon",
                    "aora_color": "cyan",
                    "aora_face": "screen",
                    "idle_mode": "clock",
                    "brightness": 75,
                },
                "maintenance": {"device_name": "测试音箱 LX04"},
            },
        )
        assert code == 200
        assert updated["settings"]["display"]["idle_mode"] == "clock"
        assert updated["settings"]["display"]["aora_character"] == "beep"
        assert updated["settings"]["display"]["aora_variant"] == "neon"
        assert updated["settings"]["connection"]["has_access_token"] is True
        # Secret must NOT appear in saved TOML file
        saved_toml = (tmp_path / "config.local.toml").read_text(encoding="utf-8")
        assert "local-only-token" not in saved_toml
        assert 'aora_character = "beep"' in saved_toml
        assert (tmp_path / "secrets.local.json").is_file()

        # 3. Connection test
        code, conn_res = _http_json(f"{base}/api/connection/test", payload={})
        assert code == 200
        assert conn_res["ok"] is True

        # 4. Expression pack import (Aora Bot preset JSON)
        code, pack_res = _http_json(
            f"{base}/api/expression-packs/import",
            payload={
                "pack": {
                    "id": "test-pack",
                    "name": "测试 Aora 预设",
                    "character": "mochi",
                    "style_id": "pixel",
                    "variant": "crisp",
                    "glow": "#10b981",
                }
            },
        )
        assert code == 200
        assert pack_res["ok"] is True
        assert pack_res["pack"]["engine"] == "aora-bot"
        assert pack_res["pack"]["character"] == "mochi"
        assert pack_res["pack"]["style_id"] == "pixel"

        # 5. Live Text -> OneBot (local_echo_ws) -> Real TTS -> Playable Audio HTTP endpoint
        code, chat_res = _http_json(
            f"{base}/api/chat",
            payload={"text": "你好，网页端端到端测试", "play_on_host_speaker": False},
        )
        assert code == 200
        assert chat_res["handled"] is True
        assert chat_res["reply_source"] == "onebot-local-echo-ws"
        assert chat_res["audio_url"] is not None
        with urllib.request.urlopen(f"{base}{chat_res['audio_url']}", timeout=5) as audio_resp:
            assert audio_resp.status == 200
            audio_bytes = audio_resp.read()
            assert audio_bytes[:4] == b"RIFF"
            assert len(audio_bytes) > 1000

        # 6. Coding / Quota Status Dashboard preview
        code, status_res = _http_json(f"{base}/api/status")
        assert code == 200
        quota_ids = {q["id"] for q in status_res["quotas"]}
        assert {"opencode-go", "cursor", "gemini-antigravity"} <= quota_ids
        assert status_res["live_bridge"]["target_model"] == "LX04"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_third_party_licenses_preserved_without_root_license() -> None:
    assert not (REPO_ROOT / "LICENSE").exists()
    assert not (REPO_ROOT / "NOTICE").exists()
    assert (REPO_ROOT / "third_party" / "aora-bot" / "LICENSE").is_file()
    assert (REPO_ROOT / "third_party" / "aora-bot" / "TRADEMARKS.md").is_file()
    assert (REPO_ROOT / "third_party" / "swiper" / "LICENSE").is_file()
    assert (REPO_ROOT / "third_party" / "chartjs" / "LICENSE.md").is_file()
    assert (REPO_ROOT / "third_party" / "lucide" / "LICENSE").is_file()
    refs = (REPO_ROOT / "docs" / "references.md").read_text(encoding="utf-8")
    assert "Aora Bot License 1.1" not in refs
    assert "TRADEMARKS.md" in refs
