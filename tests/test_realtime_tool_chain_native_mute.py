"""Realtime tool-call parsing + native prompt suppression invariants."""

from __future__ import annotations

import shutil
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

_PARSER_HARNESS = r"""
package io.github.gundamff.lx04onebot;

import java.nio.charset.StandardCharsets;

public final class ToolParserHarness {
    public static void main(String[] args) throws Exception {
        String raw = new String(System.in.readAllBytes(), StandardCharsets.UTF_8);
        if (args.length > 0 && "keys".equals(args[0])) {
            System.out.write(RealtimeToolCallParser.describeKeys(raw).getBytes(StandardCharsets.UTF_8));
            System.out.flush();
            return;
        }
        RealtimeToolCallParser.Parsed parsed = RealtimeToolCallParser.parse(raw);
        System.out.write(parsed.name.getBytes(StandardCharsets.UTF_8));
        System.out.write('\n');
        System.out.write(parsed.callId.getBytes(StandardCharsets.UTF_8));
        System.out.write('\n');
        System.out.write(parsed.arguments.getBytes(StandardCharsets.UTF_8));
        System.out.flush();
    }
}
"""


def _compile_parser(tmp_path: Path) -> tuple[str, Path]:
    javac = shutil.which("javac")
    java = shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK not available")
    out_dir = tmp_path / "tool_parser_classes"
    src_dir = tmp_path / "src" / "io" / "github" / "gundamff" / "lx04onebot"
    out_dir.mkdir(parents=True)
    src_dir.mkdir(parents=True)
    (src_dir / "ToolParserHarness.java").write_text(
        _PARSER_HARNESS.strip() + "\n", encoding="utf-8"
    )
    sources = [
        str(APK_JAVA_DIR / "MiniJson.java"),
        str(APK_JAVA_DIR / "RealtimeToolCallParser.java"),
        str(src_dir / "ToolParserHarness.java"),
    ]
    cp = subprocess.run(
        [javac, "-encoding", "UTF-8", "-d", str(out_dir), *sources],
        capture_output=True,
        text=True,
        check=False,
    )
    assert cp.returncode == 0, cp.stderr
    return java, out_dir


def _run_parser(java: str, out_dir: Path, raw: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            java,
            "-Dfile.encoding=UTF-8",
            "-cp",
            str(out_dir),
            "io.github.gundamff.lx04onebot.ToolParserHarness",
            *args,
        ],
        input=raw,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_parser_reads_flat_function_call_event(tmp_path: Path) -> None:
    java, out_dir = _compile_parser(tmp_path)
    raw = (
        '{"type":"response.function_call_arguments.done",'
        '"event_id":"event_18","name":"run_local_agent_task",'
        '"call_id":"call_1","arguments":"{\\"task\\":\\"查D盘剩余空间\\"}"}'
    )
    run = _run_parser(java, out_dir, raw)
    assert run.returncode == 0, run.stderr
    name, call_id, arguments = run.stdout.split("\n", 2)
    assert name == "run_local_agent_task"
    assert call_id == "call_1"
    assert "查D盘剩余空间" in arguments


def test_parser_reads_nested_item_and_camelcase_payload(tmp_path: Path) -> None:
    java, out_dir = _compile_parser(tmp_path)
    variants = [
        '{"type":"response.function_call_arguments.done","event_id":"event_18",'
        '"item":{"type":"function_call","id":"item_9","call_id":"call_9",'
        '"name":"run_local_agent_task","arguments":"{\\"task\\":\\"查D盘\\"}"}}',
        '{"type":"response.function_call_arguments.done","event_id":"event_19",'
        '"data":{"functionCall":{"callId":"call_10","name":"run_local_agent_task",'
        '"args":{"task":"查D盘"}}}}',
        '{"type":"response.function_call_arguments.done",'
        '"response":{"item":{"id":"item_11","type":"function_call",'
        '"name":"run_local_agent_task","arguments":{"task":"查D盘"}}}}',
    ]
    for raw in variants:
        run = _run_parser(java, out_dir, raw)
        assert run.returncode == 0, run.stderr
        name, call_id, arguments = run.stdout.split("\n", 2)
        assert name == "run_local_agent_task", raw
        assert call_id, raw
        assert "查D盘" in arguments, raw


def test_parser_describe_keys_never_returns_values(tmp_path: Path) -> None:
    java, out_dir = _compile_parser(tmp_path)
    raw = '{"type":"response.function_call_arguments.done","secret_value":"do-not-log","item":{"call_id":"c1"}}'
    run = _run_parser(java, out_dir, raw, "keys")
    assert run.returncode == 0, run.stderr
    keys = run.stdout.strip()
    assert "type" in keys and "item" in keys and "call_id" in keys
    assert "do-not-log" not in keys


def test_native_session_uses_flexible_tool_parser_and_tool_pending_guard() -> None:
    src = (APK_JAVA_DIR / "DoubaoSeeduplexNativeSession.java").read_text(encoding="utf-8")
    done_block = src.split('if ("response.function_call_arguments.done".equals(type))', 1)[1].split(
        "String respId = extractResponseId(msg);", 1
    )[0]
    assert "RealtimeToolCallParser.parse(text)" in done_block
    assert "firstDeclaredToolName()" in done_block
    assert "toolCallPending = true" in done_block
    assert 'queueTelemetryEvent("tool_call", fnName, meta)' in done_block
    assert 'msg.optString("name"' not in done_block
    assert "response_done_tool_pending" in src
    assert "&& !toolCallPending" in src
    assert "toolCallPending = false" in src
    assert "response.function_call_arguments.delta" in src
    assert "tool_result_submit_skipped" in src
    submit_block = src.split("private void submitToolResultOnWs", 1)[1].split(
        "private void postTelemetry", 1
    )[0]
    assert 'create.put("items", items)' in submit_block
    assert 'item.put("role", "tool")' in submit_block
    assert '"input_text"' in submit_block
    assert '{"type":"response.create"}' not in submit_block
    assert 'ws.send("{\\"type\\":\\"response.create\\"}")' not in submit_block


def test_local_audio_gate_suppresses_only_non_voice_non_alarm_streams() -> None:
    src = (APK_JAVA_DIR / "LocalAudioGate.java").read_text(encoding="utf-8")
    suppress = src.split("public boolean suppressRealtimeStreams", 1)[1].split(
        "public boolean restoreRealtimeStreams", 1
    )[0]
    assert "STREAM_MUSIC" in suppress
    assert "STREAM_SYSTEM" not in suppress
    assert "STREAM_RING" not in suppress
    assert "STREAM_NOTIFICATION" not in suppress
    assert "STREAM_ALARM" not in suppress
    assert "STREAM_VOICE_CALL" not in suppress
    assert "readSpeakerVolume(am, stream)" in suppress
    assert "am.setStreamVolume(stream, 0, 0)" in suppress
    restore = src.split("private boolean restoreRealtimeStreamsLocked", 1)[1].split(
        "private static int readSpeakerVolume", 1
    )[0]
    assert "realtimeUserMusicVolume" in restore
    assert "restoreIndex" in restore
    assert "realtime stream restore mismatch" in restore
    assert "ACTION_VOLUME_CHANGED" in src
    assert "handleRealtimeMusicVolumeChanged" in src
    assert "RealtimeVolumeKeySession" in src
    assert "registerRealtimeVolumeKeySessionLocked" in src
    assert "unregisterRealtimeVolumeKeySessionLocked" in restore
    assert "handleRealtimeVolumeKeyDirection" in src
    assert "shouldIgnoreVolumeBroadcastAfterProviderAdjust" in src
    assert "unregisterRealtimeVolumeListenerLocked" in restore
    assert "getStreamVolumeIndex" in src
    assert "restoreRealtimeStreamsLocked(reason);" in src


def test_wake_speech_helper_suppresses_on_arm_and_restores_on_failure_or_end() -> None:
    src = (APK_JAVA_DIR / "WakeSpeechHelper.java").read_text(encoding="utf-8")
    assert 'suppressRealtimeStreamsAsync("duplex_arm")' in src
    assert 'restoreRealtimeStreamsAsync("duplex_arm_failed")' in src
    assert 'restoreRealtimeStreamsAsync("duplex_ended")' in src


def test_downlink_gain_uses_saved_music_volume_during_suppression() -> None:
    gate_src = (APK_JAVA_DIR / "LocalAudioGate.java").read_text(encoding="utf-8")
    assert "public int getSavedMusicSpeakerVolume(int fallback)" in gate_src
    assert "realtimeUserMusicVolume" in gate_src
    assert "realtimeStreamsSuppressed && realtimeUserMusicVolume > 0" in gate_src
    session_src = (APK_JAVA_DIR / "DoubaoSeeduplexNativeSession.java").read_text(encoding="utf-8")
    gain_block = session_src.split("static float computeSafeDownlinkGain", 1)[1].split(
        "static void scalePcm16InPlace", 1
    )[0]
    assert "LocalAudioGate.get().getSavedMusicSpeakerVolume(-1)" in gain_block
    assert "cur = savedMusic" in gain_block


def test_local_audio_gate_persists_realtime_suppress_for_crash_recovery() -> None:
    src = (APK_JAVA_DIR / "LocalAudioGate.java").read_text(encoding="utf-8")
    assert "recoverStaleRealtimeStreamSuppressLocked" in src
    assert "PREF_RT_SUPPRESSED" in src
    assert "persistRealtimeSuppressStateLocked" in src
    assert "reclampMusicStreamToSuppressFloorLocked" in src
    assert "RealtimeMusicVolumeLogic" in src


def test_local_audio_gate_restore_prefers_in_session_user_music_volume() -> None:
    src = (APK_JAVA_DIR / "LocalAudioGate.java").read_text(encoding="utf-8")
    restore = src.split("private boolean restoreRealtimeStreamsLocked", 1)[1].split(
        "private void registerRealtimeVolumeListenerLocked", 1
    )[0]
    assert "STREAM_MUSIC" in restore
    assert "realtimeUserMusicVolume > 0" in restore
    assert "restoreIndex = realtimeUserMusicVolume" in restore


def test_idle_timer_not_refreshed_by_raw_uplink_noise_peak() -> None:
    src = (APK_JAVA_DIR / "DoubaoSeeduplexNativeSession.java").read_text(encoding="utf-8")
    peak_block = src.split("if (peak >= SPEECH_ACTIVITY_PEAK_THRESHOLD)", 1)[1].split(
        "try {\n                    JSONObject payload", 1
    )[0]
    assert "lastActivityElapsedMs" not in peak_block
    monitor = src.split("if (!isSpeakingNow()", 1)[1].split("sessionSignalLock.wait", 1)[0]
    assert "&& !modelResponsePending" in monitor
    assert "&& !toolCallPending" in monitor
    assert "config.idleTimeoutMs" in monitor


def test_realtime_session_prewarms_endpoint_and_shares_http_client() -> None:
    session_src = (APK_JAVA_DIR / "DoubaoSeeduplexNativeSession.java").read_text(encoding="utf-8")
    assert "void prewarmEndpoint(String endpointUrl)" in session_src
    assert "sharedHttpClient()" in session_src
    assert ".pingInterval(20, TimeUnit.SECONDS)" in session_src
    service_src = (APK_JAVA_DIR / "KioskKeepAliveService.java").read_text(encoding="utf-8")
    assert "prewarmEndpoint(next.realtimeEndpointUrl)" in service_src


_TERMINATION_HARNESS = r"""
package io.github.gundamff.lx04onebot;

import java.nio.charset.StandardCharsets;

public final class TerminationHarness {
    public static void main(String[] args) throws Exception {
        StringBuilder out = new StringBuilder();
        String raw = new String(System.in.readAllBytes(), StandardCharsets.UTF_8);
        for (String line : raw.split("\n", -1)) {
            if (line.isEmpty()) {
                continue;
            }
            out.append(RealtimeTerminationPhraseDetector.isTerminationPhrase(line) ? "1" : "0");
            out.append('\n');
        }
        System.out.write(out.toString().getBytes(StandardCharsets.UTF_8));
        System.out.flush();
    }
}
"""


def test_termination_phrase_detector_positive_and_negative_cases(tmp_path: Path) -> None:
    javac = shutil.which("javac")
    java = shutil.which("java")
    if not javac or not java:
        pytest.skip("JDK not available")
    out_dir = tmp_path / "termination_classes"
    src_dir = tmp_path / "src" / "io" / "github" / "gundamff" / "lx04onebot"
    out_dir.mkdir(parents=True)
    src_dir.mkdir(parents=True)
    (src_dir / "TerminationHarness.java").write_text(
        _TERMINATION_HARNESS.strip() + "\n", encoding="utf-8"
    )
    sources = [
        str(APK_JAVA_DIR / "RealtimeTerminationPhraseDetector.java"),
        str(src_dir / "TerminationHarness.java"),
    ]
    cp = subprocess.run(
        [javac, "-encoding", "UTF-8", "-d", str(out_dir), *sources],
        capture_output=True,
        text=True,
        check=False,
    )
    assert cp.returncode == 0, cp.stderr
    positives = [
        "没事了",
        "结束吧",
        "停止吧",
        "没事了，结束吧，停止吧。",
        "小爱同学，没事了",
        "不用了，谢谢",
        "再见",
        "拜拜",
        "先这样吧",
        "好了，就这样吧",
        "停止对话",
    ]
    negatives = [
        "帮我查一下D盘剩余空间",
        "帮我查一下怎么停止蓝牙",
        "结束了吗",
        "不要停止音乐",
        "好了吗",
    ]
    lines = positives + negatives
    run = subprocess.run(
        [
            java,
            "-Dfile.encoding=UTF-8",
            "-cp",
            str(out_dir),
            "io.github.gundamff.lx04onebot.TerminationHarness",
        ],
        input="\n".join(lines),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert run.returncode == 0, run.stderr
    results = run.stdout.splitlines()
    assert len(results) == len(lines)
    assert results[: len(positives)] == ["1"] * len(positives), list(zip(positives, results))
    assert results[len(positives) :] == ["0"] * len(negatives), list(
        zip(negatives, results[len(positives) :])
    )


def test_native_session_stops_on_termination_phrase() -> None:
    src = (APK_JAVA_DIR / "DoubaoSeeduplexNativeSession.java").read_text(encoding="utf-8")
    assert "RealtimeTerminationPhraseDetector.isTerminationPhrase(userTextSnap)" in src
    assert 'requestStopFromSession(sessionId, "user_termination_phrase")' in src
    assert '"termination_phrase_detected"' in src
