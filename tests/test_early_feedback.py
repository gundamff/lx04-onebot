"""Tests for host-side early processing feedback (immediate thinking orb + safe cancellable filler)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import (
    AppConfig,
    ConfigError,
    DisplayConfig,
    EarlyFeedbackConfig,
    TTSConfig,
    load_config,
    save_config_toml,
    validate_config,
)
from lx04_onebot.early_feedback import (
    EARLY_FILLER_FILENAME_PREFIX,
    EarlyFeedbackController,
    FillerAudioCache,
    FillerAudioClip,
    is_early_filler_audio_url,
    pick_filler_phrase,
)
from lx04_onebot.realtime import (
    ACTION_PLAY_TTS,
    ACTION_STOP_TTS,
    RealtimeAudioChunk,
    RealtimeEvent,
    RealtimeHostConfig,
    RealtimeHostSession,
    RealtimeSessionInfo,
    RealtimeVoiceBackend,
    RecordingRealtimePlaybackSink,
    SpeakerAlarmRealtimePlaybackSink,
)
from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge  # noqa: E402


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["adb"], returncode=returncode, stdout=stdout, stderr=stderr)


def _http_json(url: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json; charset=utf-8"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _reset_bridge() -> None:
    device_wake_bridge._cancel_hangup_timer()
    device_wake_bridge._cancel_reassert_timer()
    device_wake_bridge._cancel_post_tts_unmute_timer()
    device_wake_bridge._cancel_wake_ack_mute_timer()
    device_wake_bridge._cancel_no_asr_timer()
    device_wake_bridge._cancel_warm_timer()
    device_wake_bridge.reset_early_feedback_state()
    device_wake_bridge.reset_realtime_handoff_state(clear_cached_mode=True)
    device_wake_bridge.clear_official_alarm_state()
    device_wake_bridge._set_phonebox_current_page(None)
    device_wake_bridge._last_won = 0.0
    device_wake_bridge._last_hangup_at = 0.0
    device_wake_bridge._in_call = False
    device_wake_bridge._device_speech_active = False
    device_wake_bridge._filler_speech_active = False
    device_wake_bridge._turn_complete = True
    device_wake_bridge._last_text = ""
    device_wake_bridge._last_at = 0.0
    device_wake_bridge._last_text_epoch = -1
    device_wake_bridge._asr_received_epoch = -1
    device_wake_bridge._last_turn_reply_started_epoch = -1
    device_wake_bridge._last_turn_reply_text = ""
    device_wake_bridge._query_in_flight_text = ""


class _MockRealtimeBackend(RealtimeVoiceBackend):
    def __init__(self) -> None:
        self._queue: asyncio.Queue[RealtimeEvent | None] = asyncio.Queue()
        self.opened = False

    @property
    def provider_name(self) -> str:
        return "mock_early_rt"

    async def describe(self) -> RealtimeSessionInfo:
        return RealtimeSessionInfo(
            provider=self.provider_name,
            endpoint_url="mock://early",
            implemented=True,
            connected=self.opened,
            has_api_key=False,
            handoff_after_xiaoai_wake=True,
            detail="mock",
        )

    async def open_session(self) -> None:
        self.opened = True

    async def send_audio(self, chunk: RealtimeAudioChunk) -> None:
        return None

    async def interrupt(self) -> None:
        return None

    async def push(self, event: RealtimeEvent) -> None:
        await self._queue.put(event)

    async def receive_events(self) -> AsyncIterator[RealtimeEvent]:
        while True:
            ev = await self._queue.get()
            if ev is None:
                break
            yield ev

    async def close_session(self) -> None:
        self.opened = False
        await self._queue.put(None)


async def _wait_until_async(predicate: Any, *, timeout: float = 2.0, step: float = 0.01) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("Timed out waiting for async condition")
        await asyncio.sleep(step)


def _wait_until(predicate: Any, *, timeout: float = 3.0, step: float = 0.01) -> None:
    deadline = time.time() + timeout
    while not predicate():
        if time.time() >= deadline:
            raise AssertionError("Timed out waiting for condition")
        time.sleep(step)


# ---------------------------------------------------------------------------
# 1. Config, phrase selection, and local wav_fallback filler cache
# ---------------------------------------------------------------------------


def test_early_feedback_config_defaults_validation_and_roundtrip(tmp_path: Path) -> None:
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    assert cfg.early_feedback.enabled is True
    assert cfg.early_feedback.speak_filler is True
    assert cfg.early_feedback.filler_phrases == ("嗯…", "好的，稍等。", "我想想。")
    assert cfg.early_feedback.min_expected_wait_ms == 400
    assert cfg.early_feedback.realtime_speak_filler is False

    # Roundtrip persistence
    out = save_config_toml(cfg, tmp_path / "config.local.toml")
    reloaded = load_config(out)
    assert reloaded.early_feedback == cfg.early_feedback

    # Negative wait rejected
    bad = AppConfig(early_feedback=EarlyFeedbackConfig(min_expected_wait_ms=-1))
    with pytest.raises(ConfigError, match="min_expected_wait_ms"):
        validate_config(bad)

    # User-facing Chinese comments in [early_feedback] avoid Path B / vendor jargon
    raw_example = (REPO_ROOT / "config" / "config.example.toml").read_text(encoding="utf-8")
    ef_section = raw_example.split("[early_feedback]", 1)[1].split("[maintenance]", 1)[0]
    assert "Path B" not in ef_section
    assert "PhoneBox" not in ef_section
    assert "MiMo" not in ef_section
    assert "过渡语" in ef_section


def test_filler_audio_cache_wav_fallback_synthesis_cache_hit_and_http_serving(tmp_path: Path) -> None:
    # Deterministic hash pick & rotation
    p1 = pick_filler_phrase("今天天气怎么样")
    assert p1 in {"嗯…", "好的，稍等。", "我想想。"}
    assert pick_filler_phrase("今天天气怎么样") == p1
    rotated = {pick_filler_phrase("今天天气怎么样", salt=s) for s in range(3)}
    assert len(rotated) == 3

    assert is_early_filler_audio_url(f"/api/audio/{EARLY_FILLER_FILENAME_PREFIX}abc123.wav") is True
    assert is_early_filler_audio_url("tts_play completed url=http://127.0.0.1:8875/api/audio/early_filler_abc123.wav") is True
    assert is_early_filler_audio_url("/api/audio/tts_fallback_123.wav") is False

    # Local cache synthesizes <= 1.5s WAV on first use with wav_fallback (no MiMo key needed)
    cache = FillerAudioCache(cache_dir=tmp_path / "audio_cache" / "early_filler")
    tts_cfg = TTSConfig(provider="wav_fallback", output_dir=str(tmp_path / "audio_cache"), play_audio=True)
    clip1 = cache.get_or_synthesize("好的，稍等。", tts_config=tts_cfg)
    assert clip1 is not None
    assert clip1.cached is False
    assert clip1.wav_path is not None and clip1.wav_path.is_file()
    assert clip1.wav_path.read_bytes()[:4] == b"RIFF"
    assert clip1.audio_url.startswith(f"/api/audio/{EARLY_FILLER_FILENAME_PREFIX}")
    assert 0 < clip1.duration_ms <= 1500

    # Second call is an instant disk cache hit
    clip2 = cache.get_or_synthesize("好的，稍等。", tts_config=tts_cfg)
    assert clip2 is not None
    assert clip2.cached is True
    assert clip2.wav_path == clip1.wav_path

    # End-to-end HTTP endpoint /api/early-feedback/filler + /api/audio/ serving
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    runtime.config = replace(
        runtime.config,
        tts=replace(runtime.config.tts, provider="wav_fallback", output_dir=str(tmp_path / "srv_audio"), play_audio=False),
    )
    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        code, res = _http_json(f"{base}/api/early-feedback/filler", {"text": "帮我查一下日程"})
        assert code == 200
        assert res["ok"] is True
        assert res["early_filler"] is True
        assert res["audio_url"].startswith(f"/api/audio/{EARLY_FILLER_FILENAME_PREFIX}")
        assert 0 < res["duration_ms"] <= 1500

        with urllib.request.urlopen(f"{base}{res['audio_url']}", timeout=5) as resp:
            assert resp.status == 200
            assert resp.read(4) == b"RIFF"

        code_spec, spec = _http_json(f"{base}{res['audio_spectrum_url']}")
        assert code_spec == 200
        assert spec["duration_ms"] > 0
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=3)
        runtime.close()


# ---------------------------------------------------------------------------
# 2. Controller guardrails: generation id, cancel on formal TTS, abandon on slow synth
# ---------------------------------------------------------------------------


def test_controller_cancels_playing_filler_when_formal_tts_arrives() -> None:
    """Filler starts with generation id; when formal TTS arrives, filler stop_fn runs synchronously."""
    ctrl = EarlyFeedbackController(
        EarlyFeedbackConfig(enabled=True, speak_filler=True, min_expected_wait_ms=0)
    )
    played_event = threading.Event()
    events: list[str] = []

    turn = ctrl.begin_turn("讲一个故事", stage="waiting_agent", thinking_label="正在思考…")
    assert turn.generation == 1
    assert turn.phrase in {"嗯…", "好的，稍等。", "我想想。"}

    def _synth(phrase: str) -> FillerAudioClip:
        events.append(f"synth:{phrase}")
        return FillerAudioClip(
            phrase=phrase,
            wav_path=None,
            audio_url="/api/audio/early_filler_gen1.wav",
            duration_ms=600,
        )

    def _play(clip: FillerAudioClip) -> bool:
        events.append(f"play_filler:{clip.audio_url}")
        played_event.set()
        return True

    def _stop() -> None:
        events.append("stop_filler")

    worker = ctrl.schedule_filler(turn, synth_fn=_synth, play_fn=_play, stop_fn=_stop)
    assert worker is not None
    assert played_event.wait(timeout=2.0)
    assert ctrl.is_filler_playing() is True

    # Formal reply TTS arrives -> MUST synchronously stop filler before formal TTS starts
    was_stopped = ctrl.cancel_for_formal_audio(turn.generation)
    events.append("play_formal:/api/audio/formal_reply.wav")

    assert was_stopped is True
    assert ctrl.is_filler_playing() is False
    assert events.index("play_filler:/api/audio/early_filler_gen1.wav") < events.index("stop_filler")
    assert events.index("stop_filler") < events.index("play_formal:/api/audio/formal_reply.wav")
    assert ctrl.stats()["fillers_started"] == 1
    assert ctrl.stats()["fillers_cancelled"] == 1

    # Never start another filler for the same generation after formal speaking has begun
    late_worker = ctrl.schedule_filler(turn, synth_fn=_synth, play_fn=_play, stop_fn=_stop)
    assert late_worker is None


def test_controller_abandons_filler_when_formal_audio_ready_during_synthesis() -> None:
    """If filler is still synthesizing when formal audio becomes ready, abandon filler completely."""
    ctrl = EarlyFeedbackController(
        EarlyFeedbackConfig(enabled=True, speak_filler=True, min_expected_wait_ms=0)
    )
    synth_entered = threading.Event()
    release_synth = threading.Event()
    play_calls: list[str] = []
    stop_calls: list[str] = []

    turn = ctrl.begin_turn("查一下明天的航班")

    def _slow_synth(phrase: str) -> FillerAudioClip:
        synth_entered.set()
        release_synth.wait(timeout=3.0)
        return FillerAudioClip(
            phrase=phrase,
            wav_path=None,
            audio_url="/api/audio/early_filler_late.wav",
            duration_ms=500,
        )

    worker = ctrl.schedule_filler(
        turn,
        synth_fn=_slow_synth,
        play_fn=lambda clip: play_calls.append(clip.audio_url) or True,
        stop_fn=lambda: stop_calls.append("stop"),
    )
    assert worker is not None
    assert synth_entered.wait(timeout=2.0)

    # Formal reply arrives BEFORE synthesis finishes -> cancel does not block on slow synth
    stopped = ctrl.cancel_for_formal_audio(turn.generation)
    assert stopped is False
    assert stop_calls == []

    # Now slow synth completes -> filler MUST be abandoned, never played!
    release_synth.set()
    worker.join(timeout=2.0)
    assert play_calls == []
    assert stop_calls == []
    assert ctrl.stats()["fillers_started"] == 0
    assert ctrl.stats()["fillers_abandoned"] >= 1


# ---------------------------------------------------------------------------
# 3. Turn handle_query integration: immediate thinking + filler cancel + no idle/hangup on filler end
# ---------------------------------------------------------------------------


def test_turn_handle_query_enters_thinking_before_chat_returns_and_cancels_filler_on_formal_tts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Turn Path B: orb enters thinking ASAP before /api/chat returns; filler plays via STREAM_ALARM & stops on formal TTS."""
    _reset_bridge()
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    runtime.config = replace(
        runtime.config,
        onebot=replace(runtime.config.onebot, mode="mock"),
        display=replace(runtime.config.display, thinking_label="正在为您查询…"),
        early_feedback=replace(
            runtime.config.early_feedback,
            enabled=True,
            speak_filler=True,
            min_expected_wait_ms=40,
        ),
        tts=replace(
            runtime.config.tts,
            provider="wav_fallback",
            output_dir=str(tmp_path / "audio_cache"),
            play_audio=False,
        ),
    )

    chat_entered = threading.Event()
    release_chat = threading.Event()
    orig_run_text_turn = runtime.run_text_turn
    orb_during_chat: dict[str, Any] = {}

    def _delayed_text_turn(text: str, **kwargs: Any) -> dict[str, Any]:
        # Verify play_on_host_speaker=False on turn device path
        assert kwargs.get("play_on_host_speaker") is False
        orb_during_chat.update(runtime.get_orb_snapshot())
        chat_entered.set()
        release_chat.wait(timeout=5.0)
        return orig_run_text_turn(text, **kwargs)

    monkeypatch.setattr(runtime, "run_text_turn", _delayed_text_turn)

    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    adb_cmds: list[str] = []
    played_urls: list[str] = []
    stop_calls: list[str] = []

    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda *a, **kw: True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_ensure_phonebox_idle_for_duration", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_schedule_hangup", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "UNMUTE_SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(
        device_wake_bridge,
        "play_tts_on_device",
        lambda url, **kw: played_urls.append(url) or True,
    )
    monkeypatch.setattr(
        device_wake_bridge,
        "_stop_tts_via_service",
        lambda: stop_calls.append("stop_tts"),
    )

    try:
        # Pre-seed wake call state and sync display.thinking_label + early_feedback via show_orb
        assert device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base=base,
            use_adb=False,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        ) is True

        result_box: dict[str, Any] = {}

        def _run_turn() -> None:
            result_box["res"] = device_wake_bridge.handle_query(
                "明天下雨吗",
                use_adb=True,
                schedule_hangup=True,
                api_base=base,
                asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
                ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            )

        q_thread = threading.Thread(target=_run_turn, daemon=True)
        q_thread.start()

        # 1. Orb MUST already be in thinking with user_text and display.thinking_label BEFORE /api/chat returns!
        assert chat_entered.wait(timeout=3.0)
        assert orb_during_chat["orb_state"] == "thinking"
        assert orb_during_chat["thinking_stage"] == "waiting_agent"
        assert orb_during_chat["thinking_detail"] == "正在为您查询…"
        assert orb_during_chat["caption_user"] == "明天下雨吗"
        assert orb_during_chat["caption_ai"] == ""
        assert orb_during_chat["keep_orb"] is True

        # 2. Because /api/chat is still running past min_expected_wait_ms (40ms), early filler plays on device path
        _wait_until(lambda: any(is_early_filler_audio_url(u) for u in played_urls), timeout=3.0)
        filler_url = played_urls[0]
        assert is_early_filler_audio_url(filler_url)
        # Orb stays in thinking while filler plays (never prematurely speaking or idle!)
        assert runtime.get_orb_snapshot()["orb_state"] == "thinking"
        assert runtime.get_orb_snapshot()["keep_orb"] is True

        # 3. Release /api/chat -> formal reply cancels filler synchronously, switches orb to speaking, plays formal WAV
        release_chat.set()
        q_thread.join(timeout=5.0)
        res = result_box["res"]
        assert res is not None and res["handled"] is True
        assert stop_calls == ["stop_tts"]
        assert len(played_urls) == 2
        assert played_urls[0] == filler_url
        assert played_urls[1] == res["audio_url"]
        assert not is_early_filler_audio_url(played_urls[1])

        snap_after = runtime.get_orb_snapshot()
        assert snap_after["orb_state"] == "speaking"
        assert snap_after["keep_orb"] is True
        assert snap_after["last_audio_url"] == res["audio_url"]
    finally:
        release_chat.set()
        _reset_bridge()
        server.shutdown()
        server.server_close()
        srv_thread.join(timeout=3)
        runtime.close()


def test_filler_completion_before_formal_reply_stays_in_thinking_and_never_hangs_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After filler ends with no formal audio yet, orb stays in thinking (does NOT go idle or hang up)."""
    _reset_bridge()
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    scheduled_hangups: list[float] = []
    monkeypatch.setattr(
        device_wake_bridge,
        "_schedule_hangup",
        lambda delay, **kw: scheduled_hangups.append(delay),
    )
    monkeypatch.setattr(device_wake_bridge, "_active_asr_mode", device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT)

    try:
        # Enter thinking state as happens right after ASR final
        snap_think = runtime.set_preview_orb_state(
            "thinking",
            "思考中…",
            user_text="帮我总结一下今天的会议",
            thinking_stage="waiting_agent",
            thinking_detail="思考中…",
            keep_orb=True,
        )
        assert snap_think["orb_state"] == "thinking"

        # 1. Android APK posts /api/orb/tts-done for early_filler_*.wav -> server MUST keep thinking & keep_orb=True!
        snap_after_done = runtime.mark_tts_done(
            audio_url="/api/audio/early_filler_deadbeef1234.wav",
            reason="tts_completed",
        )
        assert snap_after_done["orb_state"] == "thinking"
        assert snap_after_done["keep_orb"] is True
        assert snap_after_done["thinking_stage"] == "waiting_agent"
        assert snap_after_done["thinking_detail"] == "思考中…"
        assert snap_after_done["caption_user"] == "帮我总结一下今天的会议"

        # 2. Wake bridge receives Lx04WakeSpeech filler start & completed lines -> MUST NOT schedule hangup!
        device_wake_bridge._in_call = True
        device_wake_bridge._turn_complete = False
        r_start = device_wake_bridge.handle_wake_speech_event(
            "tts_play start url=http://127.0.0.1:8875/api/audio/early_filler_deadbeef1234.wav stream=ALARM",
            use_adb=False,
        )
        assert r_start == "filler_active"
        assert device_wake_bridge._filler_speech_active is True
        assert device_wake_bridge._device_speech_active is False

        r_done = device_wake_bridge.handle_wake_speech_event(
            "tts_play completed url=http://127.0.0.1:8875/api/audio/early_filler_deadbeef1234.wav",
            use_adb=False,
        )
        assert r_done == "filler_completed"
        assert device_wake_bridge._filler_speech_active is False
        assert scheduled_hangups == []
    finally:
        _reset_bridge()
        runtime.close()


# ---------------------------------------------------------------------------
# 4. Realtime Mode 3: immediate thinking (delay=0) + optional stoppable filler
# ---------------------------------------------------------------------------


def test_realtime_user_transcript_enters_thinking_immediately_without_delay(tmp_path: Path) -> None:
    """Realtime default thinking_delay_seconds==0 enters thinking immediately on user_transcript."""
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    runtime.config = replace(
        runtime.config,
        display=replace(runtime.config.display, thinking_label="马上回答…"),
    )

    async def _run() -> None:
        backend = _MockRealtimeBackend()
        sink = RecordingRealtimePlaybackSink()
        # Default config: thinking_delay_seconds == 0.0
        default_cfg = RealtimeHostConfig(thinking_text=runtime.config.display.thinking_label)
        assert default_cfg.thinking_delay_seconds == 0.0

        session = RealtimeHostSession(
            backend,
            orb=runtime,
            playback_sink=sink,
            config=default_cfg,
        )
        await session.start()
        try:
            await backend.push(RealtimeEvent(kind="session_ready"))
            await _wait_until_async(lambda: session.snapshot().ready is True)
            assert runtime.get_orb_snapshot()["orb_state"] == "listening"

            t0 = time.perf_counter()
            await backend.push(
                RealtimeEvent(
                    kind="user_transcript",
                    text="北京今天几度",
                    metadata={"final": True},
                )
            )
            await _wait_until_async(lambda: runtime.get_orb_snapshot()["orb_state"] == "thinking", timeout=0.5)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            assert elapsed_ms < 200.0  # Immediate (< old 250ms delay)

            orb = runtime.get_orb_snapshot()
            assert orb["orb_state"] == "thinking"
            assert orb["thinking_stage"] == "waiting_realtime"
            assert orb["thinking_detail"] == "马上回答…"
            assert orb["caption_user"] == "北京今天几度"
            assert orb["caption_ai"] == ""
            assert orb["keep_orb"] is True
            # Default realtime_speak_filler=False -> zero filler audio injected into sink
            assert sink.chunks == []
        finally:
            await session.stop()
            runtime.close()

    asyncio.run(_run())


def test_realtime_stoppable_filler_plays_on_speaker_alarm_sink_and_stops_sync_on_formal_audio(
    tmp_path: Path,
) -> None:
    """When realtime_speak_filler=True, filler plays via SpeakerAlarm sink and stops synchronously on assistant_audio."""
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )

    async def _run() -> None:
        backend = _MockRealtimeBackend()
        adb_cmds: list[list[str]] = []
        sink = SpeakerAlarmRealtimePlaybackSink(
            output_dir=tmp_path / "rt_audio",
            service_origin="http://127.0.0.1:8875",
            adb_runner=lambda *args: adb_cmds.append(list(args)) or _cp(),
        )
        cache = FillerAudioCache(cache_dir=tmp_path / "rt_audio" / "early_filler")
        tts_cfg = TTSConfig(provider="wav_fallback", output_dir=str(tmp_path / "rt_audio"), play_audio=False)
        ef_cfg = EarlyFeedbackConfig(
            enabled=True,
            speak_filler=True,
            min_expected_wait_ms=20,
            realtime_speak_filler=True,
        )
        session = RealtimeHostSession(
            backend,
            orb=runtime,
            playback_sink=sink,
            config=RealtimeHostConfig(
                thinking_text="思考中…",
                thinking_delay_seconds=0.0,
                early_feedback=ef_cfg,
            ),
            filler_cache=cache,
            tts_config=tts_cfg,
        )
        await session.start()
        try:
            await backend.push(RealtimeEvent(kind="session_ready"))
            await _wait_until_async(lambda: session.snapshot().ready is True)

            await backend.push(
                RealtimeEvent(
                    kind="user_transcript",
                    text="帮我查一个复杂问题",
                    metadata={"final": True},
                )
            )
            await _wait_until_async(lambda: runtime.get_orb_snapshot()["orb_state"] == "thinking")
            await _wait_until_async(
                lambda: any(ACTION_PLAY_TTS in cmd for cmd in adb_cmds),
                timeout=2.0,
            )
            # Filler played via STREAM_ALARM while orb remains in thinking
            assert any(is_early_filler_audio_url(" ".join(cmd)) for cmd in adb_cmds)
            assert runtime.get_orb_snapshot()["orb_state"] == "thinking"

            # Formal assistant_audio arrives -> MUST synchronously stop filler (ACTION_STOP_TTS) before playing formal PCM
            formal_pcm = b"\x01\x02" * 240
            await backend.push(
                RealtimeEvent(
                    kind="assistant_audio",
                    audio=RealtimeAudioChunk(data=formal_pcm, sample_rate_hz=24000, channels=1, codec="pcm16"),
                )
            )
            await backend.push(RealtimeEvent(kind="assistant_audio_done"))
            await _wait_until_async(lambda: session.snapshot().audio_chunks_played == 1)

            assert runtime.get_orb_snapshot()["orb_state"] == "speaking"
            assert sink.stop_count >= 1
            joined = [" ".join(cmd) for cmd in adb_cmds]
            idx_filler = next(i for i, c in enumerate(joined) if is_early_filler_audio_url(c))
            idx_stop = next(i for i, c in enumerate(joined) if ACTION_STOP_TTS in c)
            idx_formal = next(i for i, c in enumerate(joined) if "/api/audio/realtime_" in c)
            assert idx_filler < idx_stop < idx_formal
            assert session.early_feedback_stats()["fillers_cancelled"] == 1
        finally:
            await session.stop()
            runtime.close()

    asyncio.run(_run())


def test_turn_handle_query_abandons_slow_filler_synth_when_formal_chat_returns_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In turn handle_query, if filler synth finishes after formal /api/chat returns, filler is abandoned and never played."""
    _reset_bridge()
    synth_started = threading.Event()
    release_synth = threading.Event()
    played_urls: list[str] = []
    stop_calls: list[str] = []

    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: _cp())
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda *a, **kw: True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_ensure_phonebox_idle_for_duration", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_schedule_hangup", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "set_orb", lambda *a, **kw: {"orb_state": a[0] if a else "thinking"})
    monkeypatch.setattr(
        device_wake_bridge,
        "play_tts_on_device",
        lambda url, **kw: played_urls.append(url) or True,
    )
    monkeypatch.setattr(
        device_wake_bridge,
        "_stop_tts_via_service",
        lambda: stop_calls.append("stop"),
    )

    device_wake_bridge.get_early_feedback_controller().update_config(
        EarlyFeedbackConfig(enabled=True, speak_filler=True, min_expected_wait_ms=0)
    )

    def _slow_fetch(text: str, *, salt: int = 0, api_base: str | None = None) -> FillerAudioClip:
        synth_started.set()
        release_synth.wait(timeout=3.0)
        return FillerAudioClip(
            phrase="我想想。",
            wav_path=None,
            audio_url="/api/audio/early_filler_slow123.wav",
            duration_ms=500,
        )

    def _chat_after_synth_starts(path: str, payload: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
        assert path == "/api/chat"
        synth_started.wait(timeout=2.0)
        return {
            "handled": True,
            "reply_text": "正式回答在这里。",
            "audio_url": "/api/audio/formal_only.wav",
            "audio_duration_ms": 2500,
        }

    monkeypatch.setattr(device_wake_bridge, "fetch_early_filler", _slow_fetch)
    monkeypatch.setattr(device_wake_bridge, "api_json", _chat_after_synth_starts)

    try:
        device_wake_bridge._in_call = True
        res = device_wake_bridge.handle_query(
            "测试慢合成丢弃",
            use_adb=False,
            schedule_hangup=False,
            api_base="http://127.0.0.1:8875",
            bypass_dedup=True,
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert res is not None and res["handled"] is True
        assert played_urls == ["/api/audio/formal_only.wav"]
        assert stop_calls == []

        # Release slow filler synthesis AFTER formal reply already played -> MUST be abandoned!
        release_synth.set()
        time.sleep(0.08)
        assert played_urls == ["/api/audio/formal_only.wav"]
        assert device_wake_bridge.get_early_feedback_controller().stats()["fillers_abandoned"] >= 1
    finally:
        release_synth.set()
        _reset_bridge()


def test_realtime_partial_transcript_and_barge_in_cancels_filler(tmp_path: Path) -> None:
    """Explicit partial stays listening with live user_text; final enters thinking immediately; barge-in stops filler."""
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )

    async def _run() -> None:
        backend = _MockRealtimeBackend()
        sink = RecordingRealtimePlaybackSink()
        cache = FillerAudioCache(cache_dir=tmp_path / "rt_barge" / "early_filler")
        tts_cfg = TTSConfig(provider="wav_fallback", output_dir=str(tmp_path / "rt_barge"), play_audio=False)
        ef_cfg = EarlyFeedbackConfig(
            enabled=True,
            speak_filler=True,
            min_expected_wait_ms=20,
            realtime_speak_filler=True,
        )
        session = RealtimeHostSession(
            backend,
            orb=runtime,
            playback_sink=sink,
            config=RealtimeHostConfig(
                thinking_text="思考中…",
                thinking_delay_seconds=0.0,
                partial_thinking_delay_seconds=5.0,
                early_feedback=ef_cfg,
            ),
            filler_cache=cache,
            tts_config=tts_cfg,
        )
        await session.start()
        try:
            await backend.push(RealtimeEvent(kind="session_ready"))
            await _wait_until_async(lambda: session.snapshot().ready is True)

            # Explicit partial stays listening with live user_text (no AI mirroring)
            await backend.push(
                RealtimeEvent(kind="user_transcript", text="明天的", metadata={"final": False})
            )
            await _wait_until_async(lambda: runtime.get_orb_snapshot()["caption_user"] == "明天的")
            assert runtime.get_orb_snapshot()["orb_state"] == "listening"
            assert runtime.get_orb_snapshot()["caption_ai"] == ""

            # Final transcript enters thinking immediately & starts stoppable filler after 20ms
            await backend.push(
                RealtimeEvent(kind="user_transcript", text="明天的日程有哪些", metadata={"final": True})
            )
            await _wait_until_async(lambda: runtime.get_orb_snapshot()["orb_state"] == "thinking", timeout=0.5)
            await _wait_until_async(lambda: len(sink.chunks) >= 1, timeout=2.0)

            # Barge-in interrupted synchronously stops filler playback
            await backend.push(RealtimeEvent(kind="interrupted", text="barge-in"))
            await _wait_until_async(lambda: session.snapshot().interrupt_count == 1)
            assert sink.is_playing is False
            assert sink.stop_count >= 1
            assert runtime.get_orb_snapshot()["orb_state"] == "listening"
        finally:
            await session.stop()
            runtime.close()

    asyncio.run(_run())

