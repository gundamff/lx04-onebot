"""JVM tests for native XiaoAI handoff helpers (host probe body + PLAY_AUDIO release command)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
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

_HARNESS = """
package io.github.gundamff.lx04onebot;

public final class NativeXiaoaiHandoffHarness {
    public static void main(String[] args) {
        check(NativeXiaoaiHandoff.orbProbeBodyLooksValid(
                "{\\"orb_state\\":\\"idle\\",\\"subtitle\\":\\"\\"}"),
                "valid orb snapshot");
        check(!NativeXiaoaiHandoff.orbProbeBodyLooksValid("<html>ok</html>"), "reject html");
        check(!NativeXiaoaiHandoff.orbProbeBodyLooksValid("{\\"ok\\":true}"), "reject json without orb_state");
        check(!NativeXiaoaiHandoff.orbProbeBodyLooksValid(""), "reject empty");
        String[] cmd = NativeXiaoaiHandoff.buildAllowMicolauncherPlayAudioCommand();
        check(cmd.length == 6 && "allow".equals(cmd[5]), "appops allow command");
        check(NativeXiaoaiHandoff.shouldClearAivsLoopbackForStockCloud("127.0.0.1"), "clear loopback aivs");
        check(!NativeXiaoaiHandoff.shouldClearAivsLoopbackForStockCloud(""), "skip clear when already empty");
        check(NativeXiaoaiHandoff.shouldRestoreRealtimeAivsLoopback("realtime_voice", true), "restore loopback for mode3");
        check(!NativeXiaoaiHandoff.shouldRestoreRealtimeAivsLoopback("onebot", true), "no restore for turn mode");
        check(!NativeXiaoaiHandoff.shouldRestoreRealtimeAivsLoopback("realtime_voice", false), "no restore without handoff flag");
        String[] setAivs = NativeXiaoaiHandoff.buildSetPersistAivsIpCommand("127.0.0.1");
        check(setAivs.length == 3 && NativeXiaoaiHandoff.AIVS_PERSIST_KEY.equals(setAivs[1]), "setprop aivs command");
        check(!NativeXiaoaiHandoff.resolveStockAivsUpstreamHost("").isEmpty(), "upstream fallback");
        check(AivsLoopbackRelay.isLoopbackHostToken("127.0.0.1"), "loopback host token");
        byte[] rewritten = AivsLoopbackRelay.rewriteLoopbackHttpHeaders(
                "GET / HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\n\\r\\n".getBytes(java.nio.charset.StandardCharsets.US_ASCII),
                "speech.ai.xiaomi.com");
        String rw = new String(rewritten, java.nio.charset.StandardCharsets.US_ASCII);
        check(rw.contains("Host: speech.ai.xiaomi.com"), "rewrite Host header");
        byte[] wsPeek =
                "GET /ws HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\nUpgrade: websocket\\r\\n\\r\\n"
                        .getBytes(java.nio.charset.StandardCharsets.US_ASCII);
        AivsLoopbackRelay.UpstreamEndpoint ep =
                AivsLoopbackRelay.resolveUpstreamEndpoint(wsPeek, "speech.ai.xiaomi.com");
        check(ep.tls && ep.port == 443, "websocket upgrade must target tls:443");
        check(!NativeXiaoaiHandoff.resolveStockAivsUpstreamHost("").isEmpty(), "upstream still resolved");
        System.out.println("ALL_NATIVE_XIAOAI_HANDOFF_CHECKS_OK");
    }

    private static void check(boolean ok, String msg) {
        if (!ok) {
            throw new AssertionError(msg);
        }
    }
}
"""


def _find_jdk() -> tuple[str, str] | None:
    from shutil import which

    javac = which("javac")
    java = which("java")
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


def test_java_native_xiaoai_handoff_orb_probe_and_appops_command(tmp_path: Path) -> None:
    jdk = _find_jdk()
    if jdk is None:
        pytest.skip("JDK not available")
    javac, java = jdk
    classes = tmp_path / "classes"
    src_dir = tmp_path / "src" / "io" / "github" / "gundamff" / "lx04onebot"
    classes.mkdir(parents=True)
    src_dir.mkdir(parents=True)
    harness = src_dir / "NativeXiaoaiHandoffHarness.java"
    harness.write_text(_HARNESS, encoding="utf-8")
    sources = [
        str(APK_JAVA_DIR / "MiniJson.java"),
        str(APK_JAVA_DIR / "NativeXiaoaiHandoff.java"),
        str(APK_JAVA_DIR / "AivsLoopbackRelay.java"),
        str(harness),
    ]
    res = subprocess.run(
        [javac, "-encoding", "UTF-8", "-d", str(classes), *sources],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, res.stderr
    run = subprocess.run(
        [java, "-cp", str(classes), "io.github.gundamff.lx04onebot.NativeXiaoaiHandoffHarness"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    assert run.returncode == 0, run.stderr
    assert "ALL_NATIVE_XIAOAI_HANDOFF_CHECKS_OK" in run.stdout