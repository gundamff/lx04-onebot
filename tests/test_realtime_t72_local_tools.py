"""T-72: local wakeup / sync / bootstrap must carry run_local_agent_task into session.create."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
APK_JAVA_DIR = (
    REPO_ROOT / "device" / "android-webview-kiosk" / "app" / "src" / "main" / "java" / "io" / "github" / "gundamff" / "lx04onebot"
)

_SAMPLE_TOOL = [
    {
        "type": "function",
        "name": "run_local_agent_task",
        "description": "prod task",
        "parameters": {"type": "object", "properties": {"task": {"type": "string"}}, "required": ["task"]},
    }
]

_LOCAL_TOOLS_HARNESS = r"""
package io.github.gundamff.lx04onebot;

import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;

public final class LocalToolsHarness {
    public static void main(String[] args) throws Exception {
        String mode = args[0];
        if ("encode_bootstrap".equals(mode)) {
            String raw = new String(System.in.readAllBytes(), StandardCharsets.UTF_8);
            Map<String, Object> body = MiniJson.parseObject(raw);
            String toolsJson = MiniJson.encodeLocalToolsField(body.get("local_tools"));
            System.out.print(toolsJson);
            return;
        }
        if ("sync_duplex".equals(mode)) {
            String raw = new String(System.in.readAllBytes(), StandardCharsets.UTF_8);
            Map<String, Object> sync = MiniJson.parseObject(raw);
            SpeakerApiContract.SyncedDeviceConfig cfg =
                    SpeakerApiContract.SyncedDeviceConfig.fromSyncJson(
                            sync, SpeakerApiContract.SyncedDeviceConfig.empty(), "");
            String stored = cfg.toStorageJson();
            SpeakerApiContract.SyncedDeviceConfig reloaded =
                    SpeakerApiContract.SyncedDeviceConfig.fromStorageJson(stored);
            Map<String, Object> duplex = reloaded.toDuplexStartBody(350L, "http://192.168.1.10:8875");
            Object tools = duplex.get("local_tools");
            if (!(tools instanceof List)) {
                System.out.println("MISSING_TOOLS");
                return;
            }
            List<?> list = (List<?>) tools;
            if (list.isEmpty()) {
                System.out.println("EMPTY_TOOLS");
                return;
            }
            Object first = list.get(0);
            if (!(first instanceof Map)) {
                System.out.println("BAD_TOOL_SHAPE");
                return;
            }
            @SuppressWarnings("unchecked")
            Map<String, Object> tool0 = (Map<String, Object>) first;
            System.out.println(MiniJson.getString(tool0, "name", ""));
            return;
        }
        throw new IllegalArgumentException("unknown mode: " + mode);
    }
}
"""


def _find_jdk_tools() -> tuple[str, str] | None:
    import os
    import shutil

    javac = shutil.which("javac")
    java = shutil.which("java")
    if javac and java:
        return javac, java
    for env_key in ("JAVA_HOME", "JDK_HOME"):
        root = os.environ.get(env_key, "").strip()
        if not root:
            continue
        jc = Path(root) / "bin" / ("javac.exe" if os.name == "nt" else "javac")
        jv = Path(root) / "bin" / ("java.exe" if os.name == "nt" else "java")
        if jc.is_file() and jv.is_file():
            return str(jc), str(jv)
    return None


def _compile_harness(tmp_path: Path) -> tuple[str, Path]:
    jdk = _find_jdk_tools()
    if jdk is None:
        pytest.skip("JDK not available")
    javac, java = jdk
    out_dir = tmp_path / "local_tools_classes"
    src_dir = tmp_path / "src" / "io" / "github" / "gundamff" / "lx04onebot"
    out_dir.mkdir(parents=True)
    src_dir.mkdir(parents=True)
    (src_dir / "LocalToolsHarness.java").write_text(_LOCAL_TOOLS_HARNESS.strip() + "\n", encoding="utf-8")
    sources = [
        str(APK_JAVA_DIR / "MiniJson.java"),
        str(APK_JAVA_DIR / "SpeakerApiContract.java"),
        str(src_dir / "LocalToolsHarness.java"),
    ]
    cp = subprocess.run(
        [javac, "-encoding", "UTF-8", "-d", str(out_dir), *sources],
        capture_output=True,
        text=True,
        check=False,
    )
    assert cp.returncode == 0, cp.stderr
    return java, out_dir


def test_encode_local_tools_list_is_valid_json_array(tmp_path: Path) -> None:
    java, out_dir = _compile_harness(tmp_path)
    bootstrap = {
        "api_key": "k",
        "local_tools": _SAMPLE_TOOL,
    }
    run = subprocess.run(
        [java, "-cp", str(out_dir), "io.github.gundamff.lx04onebot.LocalToolsHarness", "encode_bootstrap"],
        input=json.dumps(bootstrap),
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    encoded = run.stdout.strip()
    assert encoded.startswith("[")
    parsed = json.loads(encoded)
    assert parsed[0]["name"] == "run_local_agent_task"
    assert "={" not in encoded  # not List.toString()


def test_sync_config_persists_tools_and_duplex_body_includes_them(tmp_path: Path) -> None:
    java, out_dir = _compile_harness(tmp_path)
    sync_payload = {
        "config_version": 2,
        "updated_at_ms": 1,
        "conversation_mode": "realtime_voice",
        "handoff_after_xiaoai_wake": True,
        "local_wake_enabled": True,
        "realtime": {
            "provider": "doubao_seeduplex",
            "endpoint_url": "wss://example.test/duplex",
            "model": "1.2.6.1",
            "voice": "zh_female_vv_jupiter_bigtts",
            "api_key": "secret-not-logged",
            "local_tools": _SAMPLE_TOOL,
        },
    }
    run = subprocess.run(
        [java, "-cp", str(out_dir), "io.github.gundamff.lx04onebot.LocalToolsHarness", "sync_duplex"],
        input=json.dumps(sync_payload),
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "run_local_agent_task"


def test_doubao_config_from_json_uses_minijson_encode_not_list_tostring() -> None:
    src = (APK_JAVA_DIR / "DoubaoSeeduplexNativeSession.java").read_text(encoding="utf-8")
    config_block = src.split("static Config fromJson(Map<String, Object> body) {", 1)[1].split("return new Config(", 1)[0]
    assert "MiniJson.encodeLocalToolsField(toolsRaw)" in config_block
    assert "String.valueOf(toolsRaw)" not in config_block


def test_to_duplex_start_body_declares_local_tools() -> None:
    src = (APK_JAVA_DIR / "SpeakerApiContract.java").read_text(encoding="utf-8")
    block = src.split("Map<String, Object> toDuplexStartBody(", 1)[1].split("String toStorageJson()", 1)[0]
    assert 'm.put("local_tools", tools)' in block
    assert "realtimeLocalToolsJson" in block


def test_local_initiated_session_applies_telemetry_commands() -> None:
    src = (APK_JAVA_DIR / "DoubaoSeeduplexNativeSession.java").read_text(encoding="utf-8")
    idx = src.index("applyHostTelemetryCommands(parsed.optJSONArray(\"commands\")")
    before = src[max(0, idx - 400) : idx]
    assert "currentSessionLocalInitiated" not in before