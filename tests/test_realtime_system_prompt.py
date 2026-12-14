"""Tests for provider-agnostic Mode 3 realtime system prompt injection and future provider mapping."""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import (
    DEFAULT_REALTIME_SYSTEM_PROMPT,
    ConfigError,
    RealtimeVoiceConfig,
    config_to_basic_settings_dict,
    load_config,
    save_config_toml,
)
from lx04_onebot.realtime import (
    DoubaoSeeduplexRealtimeBackend,
    GeminiLiveRealtimeBackend,
    RealtimeSessionOptions,
    RealtimeVoiceBackendStub,
    create_realtime_backend,
)
from lx04_onebot.web import PreviewRuntime

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
APK_JAVA_DIR = (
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
)

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge as bridge  # noqa: E402


class _FakeWebSocket:
    def __init__(self, incoming: list[str]) -> None:
        self.sent: list[str] = []
        self.closed = False
        self._incoming: asyncio.Queue[str | None] = asyncio.Queue()
        for item in incoming:
            self._incoming.put_nowait(item)

    async def send(self, data: str) -> None:
        self.sent.append(data)

    async def recv(self) -> str:
        item = await self._incoming.get()
        if item is None:
            raise StopAsyncIteration("closed")
        return item

    async def close(self) -> None:
        self.closed = True
        self._incoming.put_nowait(None)


def _find_jdk_tools() -> tuple[str, str] | None:
    candidates: list[Path] = []
    env_home = os.environ.get("JAVA_HOME", "").strip()
    if env_home:
        candidates.append(Path(env_home) / "bin")
    for fixed in (
        Path(r"D:\Program Files\Java\bin"),
        Path(r"D:\.jdks\corretto-18.0.2\bin"),
    ):
        if fixed.is_dir():
            candidates.append(fixed)
    ext = ".exe" if os.name == "nt" else ""
    for bin_dir in candidates:
        javac = bin_dir / f"javac{ext}"
        java = bin_dir / f"java{ext}"
        if javac.is_file() and java.is_file():
            return str(javac), str(java)
    javac_path = shutil.which("javac")
    java_path = shutil.which("java")
    if javac_path and java_path:
        return javac_path, java_path
    return None


def test_default_system_prompt_is_provider_agnostic_and_identifies_agent_xiaoai(tmp_path: Path) -> None:
    assert "小爱" in DEFAULT_REALTIME_SYSTEM_PROMPT
    assert "agent" in DEFAULT_REALTIME_SYSTEM_PROMPT.lower()

    # Example config carries the neutral field and matches the default.
    example_cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    assert example_cfg.realtime.system_prompt == DEFAULT_REALTIME_SYSTEM_PROMPT
    assert example_cfg.realtime.resolve_system_prompt() == DEFAULT_REALTIME_SYSTEM_PROMPT

    # Existing configs that omit realtime.system_prompt still receive the default.
    omitted_toml = tmp_path / "omitted.toml"
    omitted_toml.write_text('[realtime]\nprovider = "doubao_seeduplex"\n', encoding="utf-8")
    loaded_omitted = load_config(omitted_toml)
    assert loaded_omitted.realtime.system_prompt == DEFAULT_REALTIME_SYSTEM_PROMPT

    # Custom multi-line prompt survives TOML save/reload roundtrip.
    custom_prompt = '你是测试中的「小爱」语音助手。\n请简洁回答，不要使用 "Markdown"。'
    custom_cfg = replace(
        example_cfg,
        realtime=replace(example_cfg.realtime, provider="doubao_seeduplex", system_prompt=custom_prompt),
    )
    saved = save_config_toml(custom_cfg, tmp_path / "custom.toml")
    reloaded = load_config(saved)
    assert reloaded.realtime.system_prompt == custom_prompt
    assert reloaded.realtime.resolve_system_prompt() == custom_prompt

    # Explicit empty string disables prompt injection rather than silently forcing default.
    empty_toml = tmp_path / "empty.toml"
    empty_toml.write_text('[realtime]\nprovider = "doubao_seeduplex"\nsystem_prompt = ""\n', encoding="utf-8")
    loaded_empty = load_config(empty_toml)
    assert loaded_empty.realtime.system_prompt == ""
    assert loaded_empty.realtime.resolve_system_prompt() == ""

    # Non-string value is rejected cleanly.
    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("[realtime]\nsystem_prompt = 123\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="system_prompt"):
        load_config(bad_toml)

    # Basic settings dict exposes neutral `system_prompt`, not Doubao-specific `instructions`.
    basic = config_to_basic_settings_dict(custom_cfg)
    assert basic["realtime"]["system_prompt"] == custom_prompt
    assert "instructions" not in basic["realtime"]


def test_doubao_host_adapter_injects_neutral_system_prompt_into_session_create(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LX04_DOUBAO_SEEDUPLEX_API_KEY", "test-doubao-prompt-key")

    # 1. Default prompt flows into session.create.session.instructions over the wire.
    fake_ws = _FakeWebSocket([json.dumps({"type": "session.created", "session": {"id": "sess-default"}})])

    async def fake_connect(url: str, *, additional_headers: dict[str, str]) -> _FakeWebSocket:
        return fake_ws

    async def _run_default() -> None:
        cfg = RealtimeVoiceConfig(provider="doubao_seeduplex", endpoint_url="loopback://local")
        backend = DoubaoSeeduplexRealtimeBackend(
            cfg,
            secrets_file=tmp_path / "missing.json",
            connect_fn=fake_connect,
        )
        assert backend.session_options == RealtimeSessionOptions.from_config(cfg)
        assert backend.session_options.system_prompt == DEFAULT_REALTIME_SYSTEM_PROMPT

        await backend.open_session()
        try:
            create_msg = json.loads(fake_ws.sent[0])
            assert create_msg["type"] == "session.create"
            assert create_msg["session"]["instructions"] == DEFAULT_REALTIME_SYSTEM_PROMPT
            # Scope guardrail: no hangup or tool declarations added.
            assert "tools" not in create_msg["session"]
        finally:
            await backend.close_session()

    asyncio.run(_run_default())

    # 2. Custom prompt overrides instructions cleanly.
    custom = "你是连接家庭 agent 的定制版小爱。"
    d_custom = DoubaoSeeduplexRealtimeBackend(
        RealtimeVoiceConfig(provider="doubao_seeduplex", system_prompt=custom),
        secrets_file=tmp_path / "missing.json",
    )
    payload_custom = d_custom.build_session_create_payload()
    assert payload_custom["session"]["instructions"] == custom
    assert "tools" not in payload_custom["session"]

    # 3. Empty/whitespace prompt omits `instructions`.
    d_empty = DoubaoSeeduplexRealtimeBackend(
        RealtimeVoiceConfig(provider="doubao_seeduplex", system_prompt="   "),
        secrets_file=tmp_path / "missing.json",
    )
    payload_empty = d_empty.build_session_create_payload()
    assert "instructions" not in payload_empty["session"]


def test_same_neutral_prompt_source_maps_to_gemini_live_and_reserved_providers(tmp_path: Path) -> None:
    custom = "你是连接 agent 的小爱语音助手（多供应商中立测试）。"

    doubao = create_realtime_backend(RealtimeVoiceConfig(provider="doubao_seeduplex", system_prompt=custom))
    gemini = create_realtime_backend(RealtimeVoiceConfig(provider="gemini_live", system_prompt=custom))
    stub = create_realtime_backend(RealtimeVoiceConfig(provider="openai_realtime", system_prompt=custom))

    assert isinstance(doubao, DoubaoSeeduplexRealtimeBackend)
    assert isinstance(gemini, GeminiLiveRealtimeBackend)
    assert isinstance(stub, RealtimeVoiceBackendStub)

    # All backends share the exact same provider-agnostic session_options source.
    assert doubao.session_options.system_prompt == custom
    assert gemini.session_options.system_prompt == custom
    assert stub.session_options.system_prompt == custom

    # Doubao maps to session.instructions.
    assert doubao.build_system_prompt_payload() == {"instructions": custom}
    assert doubao.build_session_create_payload()["session"]["instructions"] == custom

    # Gemini Live maps to setup.systemInstruction.parts[0].text without tools/auto-hangup.
    assert gemini.build_system_prompt_payload() == {"systemInstruction": {"parts": [{"text": custom}]}}
    gemini_setup = gemini.build_setup_payload()
    assert gemini_setup["setup"]["systemInstruction"] == {"parts": [{"text": custom}]}
    assert "tools" not in gemini_setup["setup"]

    # Gemini Live omits systemInstruction when system_prompt is explicitly cleared.
    gemini_empty = GeminiLiveRealtimeBackend(
        RealtimeVoiceConfig(provider="gemini_live", system_prompt=""),
        secrets_file=tmp_path / "missing.json",
    )
    assert gemini_empty.build_system_prompt_payload() == {}
    assert "systemInstruction" not in gemini_empty.build_setup_payload()["setup"]

    # Unimplemented providers inherit neutral session_options and return empty wire mapping by default.
    assert stub.build_system_prompt_payload() == {}


def test_runtime_settings_and_device_duplex_bootstrap_use_neutral_system_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("LX04_DOUBAO_SEEDUPLEX_API_KEY", "test-bootstrap-key")
    rt = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
        asr_debug_dir=tmp_path / "asr_debug",
    )
    try:
        rt.config = replace(
            rt.config,
            conversation=replace(rt.config.conversation, mode="realtime_voice"),
            realtime=replace(rt.config.realtime, provider="doubao_seeduplex"),
        )

        # Default bootstrap carries neutral system_prompt (not vendor field name `instructions`).
        boot_default = rt.build_device_duplex_bootstrap(service_origin="http://127.0.0.1:8875")
        assert boot_default["system_prompt"] == DEFAULT_REALTIME_SYSTEM_PROMPT
        assert "instructions" not in boot_default

        # Updating realtime.system_prompt via Settings API updates both config and bootstrap.
        custom = "你是连接到我的桌面 agent 的小爱语音助手，回复控制在两句话以内。"
        rt.update_basic_settings({"realtime": {"system_prompt": custom}})
        assert rt.config.realtime.system_prompt == custom
        boot_custom = rt.build_device_duplex_bootstrap(service_origin="http://127.0.0.1:8875")
        assert boot_custom["system_prompt"] == custom

        # Partial settings save that omits system_prompt preserves the existing prompt.
        rt.update_basic_settings({"realtime": {"voice": "zh_female_vv_jupiter_bigtts"}})
        assert rt.config.realtime.system_prompt == custom

        # Explicitly clearing system_prompt propagates empty string.
        rt.update_basic_settings({"realtime": {"system_prompt": ""}})
        assert rt.config.realtime.system_prompt == ""
        boot_empty = rt.build_device_duplex_bootstrap(service_origin="http://127.0.0.1:8875")
        assert boot_empty["system_prompt"] == ""
    finally:
        rt.close()


def test_bridge_forwards_system_prompt_to_device_realtime_duplex_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[dict[str, Any]] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            received.append({"path": self.path, "body": json.loads(raw.decode("utf-8"))})
            resp = json.dumps({"ok": True, "armed": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(bridge, "_ensure_device_mic_http_forward", lambda: port)
        monkeypatch.setattr(bridge, "_compute_realtime_min_settle_ms", lambda **_: 600)
        ok = bridge.arm_device_realtime_native_duplex(
            duplex_body={
                "provider": "doubao_seeduplex",
                "endpoint_url": "wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue",
                "model": "1.2.6.1",
                "voice": "zh_female_vv_jupiter_bigtts",
                "system_prompt": DEFAULT_REALTIME_SYSTEM_PROMPT,
                "api_key": "dummy-test-key",
                "telemetry_origin": "http://127.0.0.1:8875",
            },
            epoch=7,
            use_adb=True,
        )
        assert ok is True
        assert len(received) == 1
        assert received[0]["path"] == "/v1/realtime-duplex/start"
        assert received[0]["body"]["system_prompt"] == DEFAULT_REALTIME_SYSTEM_PROMPT
        assert "instructions" not in received[0]["body"]
    finally:
        bridge.reset_realtime_handoff_state(clear_cached_mode=True)
        server.shutdown()
        server.server_close()


def test_android_native_duplex_maps_neutral_system_prompt_to_doubao_instructions_and_keeps_attenuation() -> None:
    src = (APK_JAVA_DIR / "DoubaoSeeduplexNativeSession.java").read_text(encoding="utf-8")

    # 1. Config parses neutral `system_prompt` field (not hardcoded to `instructions`).
    config_block = src.split("static final class Config {", 1)[1].split("private static final DoubaoSeeduplexNativeSession", 1)[0]
    assert 'MiniJson.getString(body, "system_prompt", "")' in config_block
    assert 'MiniJson.getString(body, "instructions"' not in config_block

    # 2. session.create builder injects `session.instructions` when systemPrompt is non-empty.
    create_block = src.split("static JSONObject buildSessionCreatePayload(", 1)[1].split("private void handleServerJson(", 1)[0]
    assert 'session.put("instructions", config.systemPrompt)' in create_block
    assert "if (config.systemPrompt != null && !config.systemPrompt.isEmpty())" in create_block
    assert "ws.send(buildSessionCreatePayload(config).toString())" in create_block

    # 3. Optional local tool declarations from sync/bootstrap payload (no auto-hangup).
    assert "config.localToolsJson" in create_block
    assert 'session.put("tools", tools)' in create_block
    assert "hangup" not in create_block.lower()

    # 4. Downlink attenuation fix from X1 Path B remains intact.
    assert "MAX_SAFE_DOWNLINK_GAIN = 0.38f" in src
    assert "static float computeSafeDownlinkGain(AudioManager am)" in src
    assert "static void scalePcm16InPlace(byte[] pcm, int len, float gain)" in src
    assert "scalePcm16InPlace(chunk, chunk.length, downlinkGain)" in src

    helper_src = (APK_JAVA_DIR / "WakeSpeechHelper.java").read_text(encoding="utf-8")
    assert "track.setVolume(0.30f)" in helper_src


def test_jvm_minijson_roundtrips_chinese_system_prompt_payload(tmp_path: Path) -> None:
    jdk = _find_jdk_tools()
    if jdk is None:
        pytest.skip("JDK (javac/java) not available")
    javac, java = jdk

    payload_json = json.dumps(
        {
            "provider": "doubao_seeduplex",
            "model": "1.2.6.1",
            "voice": "zh_female_vv_jupiter_bigtts",
            "system_prompt": DEFAULT_REALTIME_SYSTEM_PROMPT,
            "api_key": "dummy-key",
        }
    )
    payload_file = tmp_path / "payload.json"
    payload_file.write_text(payload_json, encoding="utf-8")

    out_dir = tmp_path / "classes"
    out_dir.mkdir()
    harness = tmp_path / "PromptParseHarness.java"
    harness.write_text(
        """
package io.github.gundamff.lx04onebot;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.Map;

public class PromptParseHarness {
    public static void main(String[] args) throws Exception {
        String raw = new String(Files.readAllBytes(Paths.get(args[0])), StandardCharsets.UTF_8);
        Map<String, Object> body = MiniJson.parseObject(raw);
        String prompt = MiniJson.getString(body, "system_prompt", "").trim();
        System.out.write(prompt.getBytes(StandardCharsets.UTF_8));
        System.out.flush();
    }
}
""".strip()
        + "\n",
        encoding="utf-8",
    )

    cp_proc = subprocess.run(
        [javac, "-encoding", "UTF-8", "-d", str(out_dir), str(APK_JAVA_DIR / "MiniJson.java"), str(harness)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert cp_proc.returncode == 0, f"javac failed: {cp_proc.stderr}"

    run_proc = subprocess.run(
        [java, "-Dfile.encoding=UTF-8", "-cp", str(out_dir), "io.github.gundamff.lx04onebot.PromptParseHarness", str(payload_file)],
        capture_output=True,
        check=False,
    )
    assert run_proc.returncode == 0, f"java failed: {run_proc.stderr.decode('utf-8', errors='replace')}"
    decoded = run_proc.stdout.decode("utf-8")
    assert decoded == DEFAULT_REALTIME_SYSTEM_PROMPT
