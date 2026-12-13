"""Offline unit & local-HTTP tests for Mode 3 XiaoAi wake -> realtime mic/speaker handoff.

No real LX04 hardware and no live cloud API keys are used:
- Host realtime sessions run against ``local_loopback``.
- ADB, PhoneBox, and audio mute guard calls are mocked cleanly.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import load_config
from lx04_onebot.phonebox import DEFAULT_ORB_PAGE_ID
from lx04_onebot.realtime.local_loopback import LocalLoopbackRealtimeBackend
from lx04_onebot.realtime import (
    ACTION_PLAY_TTS,
    ACTION_STOP_TTS,
    KIOSK_KEEPALIVE_COMPONENT,
    RealtimeAudioChunk,
    SpeakerAlarmRealtimePlaybackSink,
    build_speaker_alarm_play_adb_args,
    build_speaker_alarm_stop_adb_args,
)
from lx04_onebot.web import PreviewRuntime, create_web_server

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

import device_wake_bridge  # noqa: E402
import lx04_audio_mute  # noqa: E402


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["adb"], returncode=returncode, stdout=stdout, stderr=stderr)


def _http_json(
    url: str,
    payload: dict[str, Any] | None = None,
    *,
    method: str | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json; charset=utf-8"} if data is not None else {}
    req = urllib.request.Request(
        url,
        data=data,
        headers=headers,
        method=method or ("POST" if data is not None else "GET"),
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _make_runtime(
    tmp_path: Path,
    *,
    mode: str = "realtime_voice",
    provider: str = "local_loopback",
    handoff_after_xiaoai_wake: bool = True,
) -> PreviewRuntime:
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
        asr_debug_dir=tmp_path / "asr_debug",
    )
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    runtime.config = replace(
        cfg,
        conversation=replace(cfg.conversation, mode=mode),
        realtime=replace(
            cfg.realtime,
            provider=provider,
            endpoint_url="loopback://local",
            handoff_after_xiaoai_wake=handoff_after_xiaoai_wake,
        ),
        onebot=replace(cfg.onebot, mode="mock"),
        tts=replace(
            cfg.tts,
            output_dir=str(tmp_path / "audio_cache"),
            play_audio=False,
            provider="wav_fallback",
        ),
    )
    return runtime


class _StubMuteGuard:
    def __init__(self) -> None:
        self._active = False
        self.events: list[str] = []

    def acquire(self, *, reason: str = "") -> lx04_audio_mute.MuteAcquireResult:
        return self.acquire_fast(reason=reason)

    def acquire_fast(self, *, reason: str = "") -> lx04_audio_mute.MuteAcquireResult:
        self._active = True
        self.events.append(f"acquire_fast:{reason}")
        return lx04_audio_mute.MuteAcquireResult(
            ok=True,
            backend_used="master_mute",
            muted_by_us=True,
            was_already_muted=False,
            snapshot=lx04_audio_mute.AudioMuteSnapshot(master_mute=False, raw_ok=True),
        )

    def bump_watchdog(self, *, reason: str = "") -> None:
        self.events.append(f"bump:{reason}")

    def release(self, *, reason: str = "", force: bool = False) -> bool:
        self._active = False
        self.events.append(f"release:{reason}:force={force}")
        return True

    def ensure_unmuted(self, *, reason: str = "", settle_seconds: float = 0.0) -> bool:
        self._active = False
        self.events.append(f"ensure_unmuted:{reason}")
        return True


def _reset_bridge() -> None:
    device_wake_bridge._cancel_hangup_timer()
    device_wake_bridge._cancel_reassert_timer()
    device_wake_bridge._cancel_post_tts_unmute_timer()
    device_wake_bridge._cancel_wake_ack_mute_timer()
    device_wake_bridge._cancel_no_asr_timer()
    device_wake_bridge._cancel_warm_timer()
    device_wake_bridge.reset_realtime_handoff_state(clear_cached_mode=True)
    device_wake_bridge.set_realtime_mic_uplink_factory(None)
    device_wake_bridge.clear_official_alarm_state()
    device_wake_bridge._last_won = 0.0
    device_wake_bridge._last_hangup_at = 0.0
    device_wake_bridge._in_call = False
    device_wake_bridge._device_speech_active = False
    device_wake_bridge._turn_complete = True
    device_wake_bridge._last_text = ""
    device_wake_bridge._last_at = 0.0
    device_wake_bridge._last_text_epoch = -1
    device_wake_bridge._asr_received_epoch = -1
    device_wake_bridge._query_in_flight_text = ""
    device_wake_bridge._last_scroll_suppress_at = 0.0
    device_wake_bridge._set_phonebox_current_page(None)


def _wait_until(predicate: Any, *, timeout: float = 3.0, step: float = 0.02) -> None:
    deadline = time.time() + timeout
    while not predicate():
        if time.time() >= deadline:
            raise AssertionError("Timed out waiting for condition in Mode 3 handoff test")
        time.sleep(step)


# ---------------------------------------------------------------------------
# 1. Mode 3 realtime_voice + handoff enabled -> starts session, blocks OneBot ASR
# ---------------------------------------------------------------------------


def test_mode3_wake_handoff_starts_realtime_session_and_skips_onebot_asr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wake in realtime_voice + handoff_after_xiaoai_wake starts RealtimeHostSession and skips handle_query/OneBot."""
    _reset_bridge()
    runtime = _make_runtime(
        tmp_path,
        mode="realtime_voice",
        provider="local_loopback",
        handoff_after_xiaoai_wake=True,
    )
    host_adb_calls: list[tuple[str, ...]] = []
    runtime.set_realtime_speaker_hooks(
        adb_runner=lambda *args: host_adb_calls.append(args) or _cp()
    )
    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    bridge_adb_calls: list[str] = []
    pb_gotos: list[str] = []
    pb_pushes: list[dict[str, Any]] = []
    handle_query_calls: list[str] = []
    mute_guard = _StubMuteGuard()

    monkeypatch.setattr(device_wake_bridge, "SERIAL", "TEST-LX04-01")
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: bridge_adb_calls.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: mute_guard)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda page, countdown=0: pb_gotos.append(page) or True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: pb_pushes.append({"args": a, **kw}))
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda snap, **kw: pb_pushes.append(dict(snap or {})))
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "WAKE_ACK_GRACE_SECONDS", 0.05)
    monkeypatch.setattr(device_wake_bridge, "REALTIME_STATUS_POLL_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(device_wake_bridge, "_active_wake_ack_mode", device_wake_bridge.WAKE_ACK_MODE_ALLOW_SHORT)

    orig_handle_query = device_wake_bridge.handle_query

    def _spy_handle_query(text: str, **kwargs: Any) -> dict[str, Any] | None:
        handle_query_calls.append(text)
        return orig_handle_query(text, **kwargs)

    monkeypatch.setattr(device_wake_bridge, "handle_query", _spy_handle_query)
    dismiss_calls: list[dict[str, Any]] = []
    orig_dismiss = device_wake_bridge._dismiss_official_speech_ui

    def _spy_dismiss(*args: Any, **kwargs: Any) -> None:
        dismiss_calls.append(dict(kwargs))
        return orig_dismiss(*args, **kwargs)

    monkeypatch.setattr(device_wake_bridge, "_dismiss_official_speech_ui", _spy_dismiss)

    try:
        # 1. XiaoAi arbitration WON triggers PhoneBox goto + realtime session start + mic uplink start
        device_wake_bridge.process_logcat_line(
            "12-07 20:00:00.100  1000  1001 I MICO.wake: from(1) = MDSPPECH WAKEUP_NORMAL",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base=base,
            use_adb=True,
            dispatch_async=False,
        )

        assert pb_gotos == [DEFAULT_ORB_PAGE_ID]
        assert device_wake_bridge.is_realtime_session_active() is True
        assert device_wake_bridge._no_asr_timer is None  # Path B 16s no-ASR timer must NOT run in Mode 3
        # Call-capture arm must not wait on, or be preceded by, tearing down MiVpm.
        arm_at = next(i for i, cmd in enumerate(bridge_adb_calls) if cmd.startswith("forward "))
        mic_at = next(
            i for i, cmd in enumerate(bridge_adb_calls) if device_wake_bridge.ACTION_START_REALTIME_MIC in cmd
        )
        before_mic = bridge_adb_calls[:mic_at]
        assert not any("RECORD_AUDIO ignore" in cmd for cmd in before_mic)
        assert not any("stop mivpm" in cmd for cmd in before_mic)
        assert not any("-STOP" in cmd for cmd in before_mic)
        assert "mic_epoch" in bridge_adb_calls[mic_at]
        assert not any(device_wake_bridge.ACTION_STOP_REALTIME_MIC in cmd for cmd in before_mic)
        _wait_until(lambda: len(dismiss_calls) >= 1, timeout=2.0)
        assert not any("KEYCODE_BACK" in cmd for cmd in bridge_adb_calls)
        assert not any("stop mivpm" in cmd for cmd in bridge_adb_calls)
        assert not any("-STOP" in cmd for cmd in bridge_adb_calls)
        assert arm_at >= 0 and mic_at > arm_at
        assert pb_gotos[-1] == DEFAULT_ORB_PAGE_ID
        # Listening "正在听" is forced at handoff (not idle/standby).
        _, orb_listen = _http_json(f"{base}/api/orb")
        assert orb_listen["orb_state"] == "listening"

        code, status = _http_json(f"{base}/api/realtime/session/status")
        assert code == 200
        assert status["running"] is True
        assert status["mode_active"] is True
        assert status["handoff_after_xiaoai_wake"] is True
        assert status["handoff_enabled"] is True
        assert status["device_handoff"] is True
        assert status["playback_sink"] == "speaker_stream"
        assert status["provider"] == "local_loopback"
        assert status.get("idle_waiting_for_user_audio") is True
        assert status.get("user_speech_seen") is False

        _wait_until(lambda: _http_json(f"{base}/api/orb")[1]["orb_state"] == "listening")

        # 2. Subsequent official ASR final MUST NOT call handle_query / OneBot while realtime session is active
        res_asr = device_wake_bridge.process_logcat_line(
            "12-07 20:00:01.200  1000  1003 I MICO.speech: MSG_ASR_FINAL_RESULT: 今天北京天气怎么样",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base=base,
            use_adb=True,
            dispatch_async=False,
        )
        assert res_asr == "asr_ignored_realtime_active"
        assert handle_query_calls == []
        assert any("PLAY_AUDIO ignore" in cmd for cmd in bridge_adb_calls)
        # Official final must not become the model turn. Continuous PCM does.
        _, status_asr = _http_json(f"{base}/api/realtime/session/status")
        assert status_asr["user_text"] == ""
        assert int(status_asr.get("turns_completed") or 0) == 0
        assert int(status_asr.get("audio_bytes_played") or 0) == 0
        assert int(status_asr.get("mic_frames_sent") or 0) == 0

        res_dup = device_wake_bridge.process_logcat_line(
            "12-07 20:00:01.400  1000  1003 I MICO.cap: MSG_ASR_FINAL_RESULT: 今天北京天气怎么样",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base=base,
            use_adb=True,
            dispatch_async=False,
        )
        assert res_dup == "asr_ignored_realtime_active"
        _, status_dup = _http_json(f"{base}/api/realtime/session/status")
        assert status_dup["user_text"] == ""
        assert int(status_dup.get("turns_completed") or 0) == 0

        code_gone, gone = _http_json(
            f"{base}/api/realtime/session/user_text",
            {"text": "今天北京天气怎么样"},
        )
        assert code_gone == 410
        assert gone["submitted"] is False
        assert gone["deprecated"] is True
        _, status_gone = _http_json(f"{base}/api/realtime/session/status")
        assert status_gone["user_text"] == ""
        assert int(status_gone.get("turns_completed") or 0) == 0

        pcm = b"\x40\x1f" * 640
        code_mic, mic_res = _http_json(
            f"{base}/api/realtime/mic",
            {
                "audio_base64": base64.b64encode(pcm).decode("ascii"),
                "sample_rate_hz": 16000,
                "channels": 1,
                "codec": "pcm16",
            },
        )
        assert code_mic == 200
        assert int(mic_res.get("frames_sent") or 0) > 0
        _, status_mic = _http_json(f"{base}/api/realtime/session/status")
        assert int(status_mic.get("mic_frames_sent") or 0) > 0
        assert int(status_mic.get("mic_bytes_sent") or 0) > 0
        # Loopback does not invent a transcript from PCM. The model turn stays empty
        # until the backend emits one. Official text still did not enter.
        assert status_mic["user_text"] == ""
        assert int(status_mic.get("turns_completed") or 0) == 0

        # Direct non-bypass handle_query is also guarded while Mode 3 session is active
        assert orig_handle_query("直接调用测试", use_adb=False, api_base=base) is None

        # 3. Single chunk tts_play completed + /api/orb/tts-done MUST NOT force orb idle or hang up Mode 3
        ws_done = device_wake_bridge.process_logcat_line(
            "12-07 20:00:02.000  1000  1004 I Lx04WakeSpeech: tts_play completed url=http://127.0.0.1/api/audio/realtime_1.wav",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base=base,
            use_adb=True,
            dispatch_async=False,
        )
        assert ws_done == "realtime_playback_done"
        assert device_wake_bridge._hangup_timer is None
        assert device_wake_bridge.is_realtime_session_active() is True

        code_td, orb_td = _http_json(f"{base}/api/orb/tts-done", {"reason": "tts_completed"})
        assert code_td == 200
        assert orb_td["orb_state"] != "idle"

        # 4. Realtime downlink buffers PCM for speaker_stream (no STREAM_ALARM adb play)
        code_txt, _ = _http_json(
            f"{base}/api/realtime/session/text",
            {"text": "实时语音测试", "emit_audio": True},
        )
        assert code_txt == 200
        _wait_until(lambda: runtime.get_realtime_speaker_stream_sink() is not None)
        stream_sink = runtime.get_realtime_speaker_stream_sink()
        assert stream_sink is not None
        _wait_until(lambda: stream_sink.total_bytes > 0)
        assert not any(ACTION_PLAY_TTS in " ".join(c) for c in host_adb_calls)

        # 5. Barge-in clears the stream (sink stop) without ACTION_STOP_TTS
        code_int, _ = _http_json(f"{base}/api/realtime/session/interrupt", {})
        assert code_int == 200
        assert stream_sink.stop_count >= 1
        assert not any(ACTION_STOP_TTS in " ".join(c) for c in host_adb_calls)
    finally:
        _reset_bridge()
        server.shutdown()
        server.server_close()
        t.join(timeout=3)
        runtime.close()


def test_bridge_frame_stream_mic_uplink_feeds_host_realtime_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bridge-owned FrameStreamRealtimeMicUplink pulls PCM16 frames and posts them to POST /api/realtime/mic."""
    _reset_bridge()
    runtime = _make_runtime(
        tmp_path,
        mode="realtime_voice",
        provider="local_loopback",
        handoff_after_xiaoai_wake=True,
    )
    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    created_uplinks: list[device_wake_bridge.FrameStreamRealtimeMicUplink] = []
    chunks = [b"\x01\x02" * 640, b"\x03\x04" * 640]  # 2 x 1280B = 4 x 640B (20ms) frames

    def _factory() -> device_wake_bridge.FrameStreamRealtimeMicUplink:
        u = device_wake_bridge.FrameStreamRealtimeMicUplink(lambda: iter(chunks), sample_rate_hz=16000)
        created_uplinks.append(u)
        return u

    device_wake_bridge.set_realtime_mic_uplink_factory(_factory)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda *a, **kw: True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "REALTIME_STATUS_POLL_INTERVAL_SECONDS", 0.05)

    try:
        assert device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base=base,
            use_adb=False,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        ) is True
        assert len(created_uplinks) == 1
        created_uplinks[0].wait(timeout=2.0)

        assert created_uplinks[0].frames_posted == 2
        assert created_uplinks[0].bytes_posted == 2560
        _, st = _http_json(f"{base}/api/realtime/session/status")
        assert st["mic_frames_sent"] == 4
        assert st["mic_bytes_sent"] == 2560
    finally:
        _reset_bridge()
        server.shutdown()
        server.server_close()
        t.join(timeout=3)
        runtime.close()


# ---------------------------------------------------------------------------
# 2. Regression: mode=onebot or handoff_after_xiaoai_wake=False keeps turn path
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "handoff_flag"),
    [
        ("onebot", True),
        ("realtime_voice", False),
    ],
)
def test_turn_path_regression_when_onebot_or_handoff_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    handoff_flag: bool,
) -> None:
    """When mode is onebot OR handoff_after_xiaoai_wake is False, wake does NOT start realtime handoff."""
    _reset_bridge()
    runtime = _make_runtime(
        tmp_path,
        mode=mode,
        provider="local_loopback",
        handoff_after_xiaoai_wake=handoff_flag,
    )
    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    adb_cmds: list[str] = []
    pb_gotos: list[str] = []
    dispatched_texts: list[str] = []
    mute_guard = _StubMuteGuard()

    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: mute_guard)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda page, countdown=0: pb_gotos.append(page) or True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "WAKE_NO_ASR_TIMEOUT_SECONDS", 0.0)
    monkeypatch.setattr(device_wake_bridge, "WAKE_ACK_GRACE_SECONDS", 5.0)

    orig_handle_query = device_wake_bridge.handle_query

    def _spy_query(text: str, **kwargs: Any) -> dict[str, Any] | None:
        dispatched_texts.append(text)
        if mode == "onebot":
            kwargs["schedule_hangup"] = False
            return orig_handle_query(text, **kwargs)
        return {"handled": True, "user_text": text, "reply_text": "stub"}

    monkeypatch.setattr(device_wake_bridge, "handle_query", _spy_query)

    try:
        device_wake_bridge.process_logcat_line(
            "12-07 20:05:00.100  1000  1001 I MICO.wake: from(1) = MDSPPECH WAKEUP_NORMAL",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base=base,
            use_adb=True,
            dispatch_async=False,
        )

        assert device_wake_bridge.is_realtime_session_active() is False
        assert not any(device_wake_bridge.ACTION_START_REALTIME_MIC in c for c in adb_cmds)

        _, st = _http_json(f"{base}/api/realtime/session/status")
        assert st["running"] is False
        assert st["handoff_enabled"] is False

        # Subsequent ASR final still flows to handle_query (turn path untouched!)
        res_asr = device_wake_bridge.process_logcat_line(
            "12-07 20:05:01.200  1000  1003 I MICO.speech: MSG_ASR_FINAL_RESULT: 现在几点了",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base=base,
            use_adb=True,
            dispatch_async=False,
        )
        assert res_asr == "asr_dispatched"
        assert dispatched_texts == ["现在几点了"]
        if mode == "onebot":
            assert any(ACTION_PLAY_TTS in c for c in adb_cmds)
    finally:
        _reset_bridge()
        server.shutdown()
        server.server_close()
        t.join(timeout=3)
        runtime.close()


# ---------------------------------------------------------------------------
# 3. SpeakerAlarmRealtimePlaybackSink: WAV packaging, play hook, synchronous stop
# ---------------------------------------------------------------------------


def test_speaker_alarm_playback_sink_wav_play_and_sync_stop(tmp_path: Path) -> None:
    """SpeakerAlarmRealtimePlaybackSink writes WAV, triggers STREAM_ALARM service play, and stops synchronously."""
    adb_invocations: list[tuple[str, ...]] = []
    ready_callbacks: list[tuple[str, int]] = []

    sink = SpeakerAlarmRealtimePlaybackSink(
        output_dir=tmp_path / "audio_cache",
        on_audio_ready=lambda url, dur: ready_callbacks.append((url, dur)),
        service_origin="http://192.168.31.10:8875",
        adb_runner=lambda *args: adb_invocations.append(args) or _cp(),
    )

    assert sink.is_playing is False
    pcm_100ms = b"\x00\x12" * 2400  # 100ms @ 24kHz mono PCM16
    sink.play_pcm(RealtimeAudioChunk(data=pcm_100ms, sample_rate_hz=24000, channels=1, codec="pcm16"))
    assert sink.is_playing is True
    assert sink.written_files == []

    sink.flush()
    assert len(sink.written_files) == 1
    assert sink.last_wav_path is not None and sink.last_wav_path.is_file()
    assert sink.last_wav_path.read_bytes()[:4] == b"RIFF"
    assert len(ready_callbacks) == 1
    audio_url, dur_ms = ready_callbacks[0]
    assert audio_url.startswith("/api/audio/realtime_") and audio_url.endswith(".wav")
    assert dur_ms == 100

    assert len(adb_invocations) == 1
    play_args = list(adb_invocations[0])
    assert play_args == build_speaker_alarm_play_adb_args(
        audio_url,
        service_origin="http://192.168.31.10:8875",
    )
    assert ACTION_PLAY_TTS in play_args
    assert KIOSK_KEEPALIVE_COMPONENT in play_args

    # Barge-in stop() must synchronously cancel playback and emit ACTION_STOP_TTS
    sink.stop()
    assert sink.is_playing is False
    assert sink.stop_count == 1
    assert len(adb_invocations) == 2
    assert list(adb_invocations[1]) == build_speaker_alarm_stop_adb_args()
    assert ACTION_STOP_TTS in adb_invocations[1]

    # Buffered PCM discarded on stop(): subsequent flush() produces no WAV and no play call
    sink.play_pcm(RealtimeAudioChunk(data=pcm_100ms, sample_rate_hz=24000, channels=1, codec="pcm16"))
    assert sink.is_playing is True
    sink.stop()
    assert sink.is_playing is False
    sink.flush()
    assert len(sink.written_files) == 1
    assert len(ready_callbacks) == 1
    assert len(adb_invocations) == 3  # only the second stop()


def test_runtime_start_realtime_prefers_speaker_sink_for_device_handoff_and_falls_back_to_wav_orb(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """start_realtime_host_session uses SpeakerAlarm sink for device handoff and WavOrb for headless/PC."""
    monkeypatch.delenv("LX04_SERIAL", raising=False)
    runtime = _make_runtime(tmp_path, mode="realtime_voice", provider="local_loopback")
    try:
        # 1. Headless/PC default -> WavOrbRealtimePlaybackSink
        st_pc = runtime.start_realtime_host_session()
        assert st_pc["running"] is True
        assert st_pc["device_handoff"] is False
        assert st_pc["playback_sink"] == "wav_orb"
        runtime.stop_realtime_host_session()

        # 2. Device handoff without serial/hooks in auto mode -> safe fallback to wav_orb
        st_headless_handoff = runtime.start_realtime_host_session(device_handoff=True)
        assert st_headless_handoff["device_handoff"] is True
        assert st_headless_handoff["playback_sink"] == "wav_orb"
        runtime.stop_realtime_host_session()

        # 3. Device handoff with hooks still prefers speaker_stream (PCM pull, not adb WAV)
        alarm_hooks_used: list[str] = []
        runtime.set_realtime_speaker_hooks(
            play_hook=lambda url, dur: alarm_hooks_used.append("play"),
            stop_hook=lambda: alarm_hooks_used.append("stop"),
        )
        st_dev = runtime.start_realtime_host_session(
            device_handoff=True,
            service_origin="http://192.168.31.10:8875",
        )
        assert st_dev["device_handoff"] is True
        assert st_dev["playback_sink"] == "speaker_stream"

        sink = runtime.get_realtime_speaker_stream_sink()
        assert sink is not None
        runtime.submit_realtime_host_text("音箱喇叭下行测试", emit_audio=True)
        _wait_until(lambda: sink.total_bytes > 0)

        runtime.interrupt_realtime_host_session()
        assert sink.stop_count >= 1
        assert alarm_hooks_used == []
    finally:
        runtime.close()


# ---------------------------------------------------------------------------
# 4. Session stop & idle timeout -> standby cleanup hook + clean next wake
# ---------------------------------------------------------------------------


def test_realtime_session_stop_and_idle_timeout_invoke_standby_cleanup_and_allow_next_wake(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both explicit session stop and idle timeout restore standby (unmute, PLAY_AUDIO allow, PhoneBox home) and clear active flag."""
    _reset_bridge()
    runtime = _make_runtime(
        tmp_path,
        mode="realtime_voice",
        provider="local_loopback",
        handoff_after_xiaoai_wake=True,
    )
    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    adb_cmds: list[str] = []
    pb_gotos: list[str] = []
    mute_guard = _StubMuteGuard()
    standby_calls: list[dict[str, Any]] = []

    monkeypatch.setattr(device_wake_bridge, "SERIAL", "TEST-LX04-02")
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: mute_guard)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda page, countdown=0: pb_gotos.append(page) or True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_schedule_ensure_process_warm", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "REALTIME_STATUS_POLL_INTERVAL_SECONDS", 0.03)
    monkeypatch.setattr(device_wake_bridge, "WAKE_ACK_GRACE_SECONDS", 5.0)
    runtime.set_realtime_speaker_hooks(adb_runner=lambda *args: adb_cmds.append(" ".join(args)) or _cp())

    orig_hangup = device_wake_bridge.hangup_to_standby

    def _spy_hangup(**kwargs: Any) -> bool:
        res = orig_hangup(**kwargs)
        standby_calls.append(dict(kwargs))
        return res

    monkeypatch.setattr(device_wake_bridge, "hangup_to_standby", _spy_hangup)

    try:
        # Part A: Explicit session stop -> bridge monitor triggers standby cleanup
        assert device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base=base,
            use_adb=True,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        ) is True
        assert device_wake_bridge.is_realtime_session_active() is True
        _wait_until(lambda: _http_json(f"{base}/api/realtime/session/status")[1]["ready"] is True)

        code_stop, st_stop = _http_json(f"{base}/api/realtime/session/stop", {})
        assert code_stop == 200
        assert st_stop["running"] is False

        _wait_until(lambda: len(standby_calls) == 1)
        assert device_wake_bridge.is_realtime_session_active() is False
        assert pb_gotos[-1] == "home"
        assert any(device_wake_bridge.ACTION_STOP_REALTIME_MIC in c for c in adb_cmds)
        # Mode 3 realtime keeps micolauncher PLAY_AUDIO=ignore across standby to prevent
        # native XiaoAi audio from overlapping the next call (only official alarm / bridge exit /
        # switching back to Path B restores PLAY_AUDIO allow).
        assert not any("PLAY_AUDIO allow" in c for c in adb_cmds)
        assert not any("RECORD_AUDIO ignore" in c for c in adb_cmds)
        assert not any("RECORD_AUDIO allow" in c for c in adb_cmds)
        assert not any("stop mivpm" in c for c in adb_cmds)
        assert not any("-STOP" in c for c in adb_cmds)
        assert any("ACTION_AUDIO_RESTORE" in c for c in adb_cmds)
        assert any(ev.startswith("release:hangup_to_standby") for ev in mute_guard.events)

        # Part B: Next wake after standby starts fresh, then host idle timeout triggers standby cleanup too!
        device_wake_bridge._last_won = 0.0
        pb_gotos.clear()
        adb_cmds.clear()
        assert device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base=base,
            use_adb=True,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        ) is True
        assert device_wake_bridge.is_realtime_session_active() is True
        assert pb_gotos == [DEFAULT_ORB_PAGE_ID]
        assert not any(device_wake_bridge.ACTION_STOP_REALTIME_MIC in c for c in adb_cmds)
        _wait_until(lambda: _http_json(f"{base}/api/realtime/session/status")[1].get("ready") is True)
        time.sleep(0.35)
        assert device_wake_bridge.is_realtime_session_active() is True
        _, st_empty = _http_json(f"{base}/api/realtime/session/status")
        assert st_empty["running"] is True
        assert st_empty.get("idle_waiting_for_user_audio") is True

        # Speech replaces the long no-input guard with the short idle clock.
        code_re, _ = _http_json(
            f"{base}/api/realtime/session/start",
            {
                "device_handoff": True,
                "close_on_idle_timeout": True,
                "idle_timeout_seconds": 0.12,
                "playback_sink": "wav_orb",
            },
        )
        assert code_re == 200
        if device_wake_bridge.is_realtime_session_active():
            _wait_until(
                lambda: _http_json(f"{base}/api/realtime/session/status")[1].get("ready") is True,
                timeout=3.0,
            )
            pcm = struct.pack("<320h", *([8000] * 320))
            mic_req = urllib.request.Request(
                f"{base}/api/realtime/mic?rate=16000&channels=1&codec=pcm16",
                data=pcm,
                method="POST",
            )
            with urllib.request.urlopen(mic_req, timeout=3) as mic_resp:
                assert mic_resp.status == 200
        _wait_until(lambda: len(standby_calls) == 2, timeout=3.0)
        assert len(standby_calls) == 2
        assert device_wake_bridge.is_realtime_session_active() is False
        assert pb_gotos[-1] == "home"
        assert not any("PLAY_AUDIO allow" in c for c in adb_cmds)
    finally:
        _reset_bridge()
        server.shutdown()
        server.server_close()
        t.join(timeout=3)
        runtime.close()


def test_realtime_official_mute_does_not_master_mute_alarm(monkeypatch: pytest.MonkeyPatch) -> None:
    """STREAM_ALARM is silent under master_mute. Realtime turns suppress with appops only."""
    _reset_bridge()
    guard = _StubMuteGuard()
    adb_cmds: list[str] = []
    monkeypatch.setattr(device_wake_bridge, "SERIAL", "TEST-LX04-MUTE")
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: guard)
    device_wake_bridge._realtime_session_active = True
    try:
        assert device_wake_bridge._engage_official_mute("post_wake_ack", use_adb=True) is True
        assert not any(ev.startswith("acquire_fast") for ev in guard.events)
        assert any(ev.startswith("ensure_unmuted:realtime_post_wake_ack") for ev in guard.events)
        assert any("PLAY_AUDIO ignore" in cmd for cmd in adb_cmds)
        assert not any("ACTION_AUDIO_MUTE" in cmd for cmd in adb_cmds)
    finally:
        _reset_bridge()


def test_post_wake_ack_while_handoff_pending_skips_master_mute(monkeypatch: pytest.MonkeyPatch) -> None:
    """post_wake_ack during session/start must not acquire master_mute (ALARM downlink)."""
    _reset_bridge()
    guard = _StubMuteGuard()
    adb_cmds: list[str] = []
    monkeypatch.setattr(device_wake_bridge, "SERIAL", "TEST-LX04-PEND")
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: guard)
    device_wake_bridge._in_call = True
    device_wake_bridge._wake_epoch = 7
    device_wake_bridge._mark_realtime_handoff_pending(7)
    try:
        assert device_wake_bridge.is_realtime_handoff_pending() is True
        assert device_wake_bridge.is_realtime_session_active() is False
        assert device_wake_bridge._engage_official_mute("post_wake_ack", use_adb=True) is True
        assert not any(ev.startswith("acquire_fast") for ev in guard.events)
        assert any(ev.startswith("ensure_unmuted:realtime_post_wake_ack") for ev in guard.events)
    finally:
        _reset_bridge()


def test_wake_ack_timer_cancelled_when_realtime_handoff_starts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Handoff entry cancels the wake-ack mute timer so a late callback cannot re-mute."""
    _reset_bridge()
    runtime = _make_runtime(tmp_path, handoff_after_xiaoai_wake=True)
    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    guard = _StubMuteGuard()
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: guard)
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: _cp())
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda *a, **kw: True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "WAKE_ACK_GRACE_SECONDS", 2.0)
    try:
        assert device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base=base,
            use_adb=False,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert device_wake_bridge._wake_ack_mute_timer is None
        assert device_wake_bridge.is_realtime_session_active() is True
        assert not any(ev.startswith("acquire_fast:post_wake_ack") for ev in guard.events)
    finally:
        _reset_bridge()
        server.shutdown()
        server.server_close()
        t.join(timeout=3)
        runtime.close()


def test_orb_idle_without_user_audio_does_not_hang_up(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_bridge()
    finished: list[str] = []
    monkeypatch.setattr(
        device_wake_bridge,
        "_finish_realtime_handoff_to_standby",
        lambda **kwargs: finished.append(str(kwargs.get("reason"))) or True,
    )

    def _status(path: str, payload: dict[str, Any] | None = None, **_kwargs: Any) -> dict[str, Any]:
        if path.endswith("/session/stop"):
            return {"ok": True}
        return {
            "running": True,
            "ready": True,
            "orb_state": "idle",
            "user_text": "",
            "user_speech_seen": False,
            "audio_bytes_played": 0,
            "turns_completed": 0,
            "mic_frames_sent": 40,
        }

    monkeypatch.setattr(device_wake_bridge, "api_json", _status)
    device_wake_bridge._realtime_session_active = True
    device_wake_bridge._realtime_session_epoch = 3
    device_wake_bridge._realtime_session_started_at = time.monotonic()
    device_wake_bridge._realtime_session_seen_non_idle = True
    try:
        assert device_wake_bridge.poll_realtime_session_status(use_adb=False) == "running"
        assert finished == []
        assert device_wake_bridge.is_realtime_session_active() is True

        def _spoken(path: str, payload: dict[str, Any] | None = None, **_kwargs: Any) -> dict[str, Any]:
            data = _status(path, payload)
            data["user_speech_seen"] = True
            return data

        monkeypatch.setattr(device_wake_bridge, "api_json", _spoken)
        assert device_wake_bridge.poll_realtime_session_status(use_adb=False) == "standby_idle"
        assert finished == ["orb_idle"]
    finally:
        _reset_bridge()


def test_pcm_posted_while_session_is_opening_is_flushed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Device mic is armed before session.start returns. Those frames must reach the model."""
    runtime = _make_runtime(tmp_path)
    started = threading.Event()
    orig_open = LocalLoopbackRealtimeBackend.open_session

    async def _slow_open(self: LocalLoopbackRealtimeBackend) -> None:
        started.set()
        await asyncio.sleep(0.35)
        await orig_open(self)

    monkeypatch.setattr(LocalLoopbackRealtimeBackend, "open_session", _slow_open)
    pcm = struct.pack("<320h", *([8000] * 320))
    holder: dict[str, Any] = {}

    def _start() -> None:
        try:
            holder["status"] = runtime.start_realtime_host_session(device_handoff=True)
        except Exception as exc:
            holder["error"] = exc

    thread = threading.Thread(target=_start)
    thread.start()
    assert started.wait(3.0)
    buffered = runtime.push_realtime_mic_audio(pcm, sample_rate_hz=16000)
    assert buffered.get("buffered") is True
    assert buffered["frames_sent"] == 0
    thread.join(5.0)
    assert "error" not in holder
    status = runtime.realtime_host_status()
    assert status["running"] is True
    assert status["mic_bytes_sent"] >= len(pcm)
    assert status["user_speech_seen"] is True
    runtime.close()


def test_stale_mic_stop_does_not_drop_the_newer_epoch(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_bridge()
    cmds: list[str] = []
    monkeypatch.setattr(device_wake_bridge, "SERIAL", "TEST-LX04-EPOCH")
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: cmds.append(" ".join(args)) or _cp())
    device_wake_bridge._realtime_mic_epoch = 2
    uplink = device_wake_bridge.KioskServiceRealtimeMicUplink()
    uplink._active = True
    device_wake_bridge._realtime_mic_uplink = uplink
    try:
        device_wake_bridge._stop_realtime_mic_uplink(use_adb=True, epoch=1)
        assert device_wake_bridge._realtime_mic_uplink is uplink
        assert uplink.active is True
        assert not any(device_wake_bridge.ACTION_STOP_REALTIME_MIC in cmd for cmd in cmds)

        device_wake_bridge._stop_realtime_mic_uplink(use_adb=True, epoch=2)
        assert any(device_wake_bridge.ACTION_STOP_REALTIME_MIC in cmd for cmd in cmds)
        assert any("mic_epoch 2" in cmd for cmd in cmds)
        assert device_wake_bridge._realtime_mic_uplink is None
    finally:
        _reset_bridge()


def test_android_kiosk_mode3_stop_tts_and_realtime_mic_contract() -> None:
    """Verify Android kiosk service wires ACTION_STOP_TTS and continuous /api/realtime/mic without changing DEFAULT_ORB_PAGE_ID."""
    assert DEFAULT_ORB_PAGE_ID == "laoai-orb"

    keepalive_src = (APK_JAVA_DIR / "KioskKeepAliveService.java").read_text(encoding="utf-8")
    helper_src = (APK_JAVA_DIR / "WakeSpeechHelper.java").read_text(encoding="utf-8")

    assert 'ACTION_STOP_TTS = "io.github.gundamff.lx04onebot.ACTION_STOP_TTS"' in keepalive_src
    assert 'ACTION_START_REALTIME_MIC' in keepalive_src
    assert 'ACTION_STOP_REALTIME_MIC' in keepalive_src
    assert "WakeSpeechHelper.stopPlaybackOnly(this);" in keepalive_src
    assert "WakeSpeechHelper.startRealtimeMicUplink(this, startUrl, epoch);" in keepalive_src
    assert "WakeSpeechHelper.stopRealtimeMicUplink(epoch);" in keepalive_src
    assert "ensureRealtimeMicWorker" in keepalive_src

    assert "stopPlaybackOnly(Context ctx)" in helper_src
    assert "startRealtimeMicUplink(" in helper_src
    assert "armRealtimeMicUplink(" in helper_src
    assert "stopRealtimeMicUplink()" in helper_src
    assert "ignore stale stop" in helper_src
    assert "reclaim after idle" in helper_src
    assert "ignore arm already stopped" in helper_src
    assert "ignore stop epoch=" in helper_src
    assert "realtime_mic not ready code=" in helper_src
    assert "stopped by host code=400" not in helper_src
    assert "/api/realtime/mic?rate=" in helper_src
    assert "armRealtimeNativeDuplex" in helper_src
    assert "DoubaoSeeduplexNativeSession" in helper_src
    contract_src = (APK_JAVA_DIR / "SpeakerApiContract.java").read_text(encoding="utf-8")
    assert "realtime-duplex/start" in contract_src
    overlay_src = (APK_JAVA_DIR / "ConversationOverlayHelper.java").read_text(encoding="utf-8")
    assert "ForegroundCallback" in overlay_src
    assert "no opaque overlay" in overlay_src.lower() or "no opaque" in overlay_src
    assert "0xFF141720" not in overlay_src
    assert "PixelFormat.OPAQUE" not in overlay_src
    duplex_src = (APK_JAVA_DIR / "DoubaoSeeduplexNativeSession.java").read_text(encoding="utf-8")
    assert "computeOrbStateForTelemetry" in duplex_src
    assert "audioBytesPlayed.get() > 0 ? \"speaking\"" not in duplex_src
    assert "realtime_mic local capture released" in helper_src
    assert "realtime_mic waiting for mic" in helper_src
    assert "REALTIME_CALL_AUDIO_SOURCES" in helper_src
    assert "AudioSource.VOICE_COMMUNICATION" in helper_src
    assert "MODE2_AUDIO_SOURCES" in helper_src
    mode2_list = helper_src.split("MODE2_AUDIO_SOURCES", 1)[1].split(";", 1)[0]
    assert "AudioSource.MIC" in mode2_list
    assert "AudioSource.VOICE_COMMUNICATION" not in mode2_list
    attempts = re.search(r"REALTIME_MIC_OPEN_ATTEMPTS = (\d+)", helper_src)
    assert attempts is not None and int(attempts.group(1)) >= 100
    assert "RETRY_SLEEP_MS = 80L" in helper_src

    bridge_src = (SCRIPTS_DIR / "device_wake_bridge.py").read_text(encoding="utf-8")
    assert "official ASR final -> realtime user text" not in bridge_src
    assert "/api/realtime/session/user_text" not in bridge_src
    assert "continuous mic is the realtime uplink" in bridge_src
    assert 'adb("shell", "stop", "mivpm")' not in bridge_src
    assert 'kill", "-STOP"' not in bridge_src
    assert "VOICE_COMMUNICATION" in bridge_src
    http_src = (APK_JAVA_DIR / "SpeakerHttpServer.java").read_text(encoding="utf-8")
    contract_src = (APK_JAVA_DIR / "SpeakerApiContract.java").read_text(encoding="utf-8")
    assert "/v1/realtime-mic/start" in contract_src
    assert "ROUTE_REALTIME_MIC_START" in http_src
    assert "mic_epoch" in http_src


def test_realtime_arb_won_suppresses_competing_playback_synchronously_before_show_orb_and_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In realtime handoff_will_start, arb_won immediately sends PLAY_AUDIO ignore + media_session pause synchronously."""
    _reset_bridge()
    adb_cmds: list[str] = []
    cmds_before_show_orb: list[str] = []
    mute_guard = _StubMuteGuard()

    with device_wake_bridge._lock:
        device_wake_bridge._runtime_conversation_mode = device_wake_bridge.REALTIME_CONVERSATION_MODE
        device_wake_bridge._runtime_realtime_handoff = True

    monkeypatch.setattr(device_wake_bridge, "SERIAL", "TEST-LX04-ARB")
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: mute_guard)
    monkeypatch.setattr(device_wake_bridge, "REALTIME_NATIVE_RESUPPRESS_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(device_wake_bridge, "_device_reachable_service_origin", lambda *_: "")

    def _spy_show_orb(**_kwargs: Any) -> dict[str, Any]:
        cmds_before_show_orb.extend(adb_cmds)
        return {
            "conversation_mode": device_wake_bridge.REALTIME_CONVERSATION_MODE,
            "realtime_handoff_after_xiaoai_wake": True,
        }

    monkeypatch.setattr(device_wake_bridge, "show_orb", _spy_show_orb)
    monkeypatch.setattr(device_wake_bridge, "start_realtime_handoff_session", lambda **_: {"running": True})

    try:
        accepted = device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert accepted is True
        assert any("cmd media_session dispatch pause" in cmd for cmd in cmds_before_show_orb)
        assert any("com.xiaomi.micolauncher PLAY_AUDIO ignore" in cmd for cmd in cmds_before_show_orb)
        assert not any("ACTION_AUDIO_MUTE" in cmd for cmd in adb_cmds)
        assert not any("KEYCODE_BACK" in cmd for cmd in adb_cmds)
        assert not any("stop mivpm" in cmd for cmd in adb_cmds)
        assert not any(ev.startswith("acquire_fast") for ev in mute_guard.events)
    finally:
        _reset_bridge()


def test_realtime_arb_won_skips_suppress_when_official_alarm_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When an official alarm is active, realtime arb_won must not pause media_session or ignore micolauncher."""
    _reset_bridge()
    adb_cmds: list[str] = []
    mute_guard = _StubMuteGuard()

    with device_wake_bridge._lock:
        device_wake_bridge._runtime_conversation_mode = device_wake_bridge.REALTIME_CONVERSATION_MODE
        device_wake_bridge._runtime_realtime_handoff = True
        device_wake_bridge._official_alarm_until = time.time() + 30.0

    monkeypatch.setattr(device_wake_bridge, "SERIAL", "TEST-LX04-ALARM")
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: mute_guard)
    monkeypatch.setattr(device_wake_bridge, "_device_reachable_service_origin", lambda *_: "")
    monkeypatch.setattr(device_wake_bridge, "show_orb", lambda **_: {})
    monkeypatch.setattr(device_wake_bridge, "start_realtime_handoff_session", lambda **_: {"running": True})

    try:
        accepted = device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert accepted is True
        assert not any("cmd media_session dispatch pause" in cmd for cmd in adb_cmds)
        assert not any("com.xiaomi.micolauncher PLAY_AUDIO ignore" in cmd for cmd in adb_cmds)
    finally:
        _reset_bridge()
