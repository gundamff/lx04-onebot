"""Unit tests for Mode 3 host-side realtime voice event consumption loop, playback sink, uplink, and runtime API."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import threading
import time
import urllib.error
import urllib.request
import wave
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import ConfigError, RealtimeVoiceConfig, load_config
from lx04_onebot.realtime import (
    DEFAULT_PCM16_FRAME_BYTES,
    AsyncIterableMicSource,
    DoubaoSeeduplexRealtimeBackend,
    GeminiLiveRealtimeBackend,
    LocalLoopbackRealtimeBackend,
    NullRealtimePlaybackSink,
    QueueRealtimeMicSource,
    RealtimeAudioChunk,
    RealtimeEvent,
    RealtimeHostConfig,
    RealtimeHostSession,
    RealtimeSessionInfo,
    RealtimeToolCall,
    RealtimeVoiceBackend,
    RecordingRealtimePlaybackSink,
    WavOrbRealtimePlaybackSink,
    pcm_chunks_from_wav_bytes,
    slice_pcm_frames,
)
from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]


class MockRealtimeBackend(RealtimeVoiceBackend):
    """Queue-driven offline mock backend for deterministic host-loop tests."""

    def __init__(self, *, provider: str = "mock_realtime", fail_after_events: bool = False) -> None:
        self._provider = provider
        self._fail_after_events = fail_after_events
        self._queue: asyncio.Queue[RealtimeEvent | None] = asyncio.Queue()
        self.opened = False
        self.closed = False
        self.open_count = 0
        self.close_count = 0
        self.interrupt_count = 0
        self.commit_count = 0
        self.submitted_user_texts: list[str] = []
        self.sent_audio: list[RealtimeAudioChunk] = []

    @property
    def provider_name(self) -> str:
        return self._provider

    async def describe(self) -> RealtimeSessionInfo:
        return RealtimeSessionInfo(
            provider=self._provider,
            endpoint_url="mock://realtime",
            implemented=True,
            connected=self.opened and not self.closed,
            has_api_key=False,
            handoff_after_xiaoai_wake=True,
            detail="mock realtime backend",
        )

    async def open_session(self) -> None:
        self.opened = True
        self.closed = False
        self.open_count += 1

    async def send_audio(self, chunk: RealtimeAudioChunk) -> None:
        if not self.opened or self.closed:
            raise RuntimeError("mock realtime backend is not open")
        self.sent_audio.append(chunk)

    async def interrupt(self) -> None:
        self.interrupt_count += 1

    async def commit_input_audio(self) -> None:
        self.commit_count += 1

    async def submit_user_text(self, text: str) -> None:
        self.submitted_user_texts.append(text)

    async def push(self, event: RealtimeEvent) -> None:
        await self._queue.put(event)

    async def finish_stream(self) -> None:
        await self._queue.put(None)

    async def receive_events(self) -> AsyncIterator[RealtimeEvent]:
        while True:
            item = await self._queue.get()
            if item is None:
                if self._fail_after_events:
                    raise RuntimeError("simulated stream crash")
                break
            yield item

    async def close_session(self) -> None:
        self.closed = True
        self.opened = False
        self.close_count += 1
        await self._queue.put(None)


def _make_runtime(tmp_path: Path, *, mode: str = "realtime_voice", provider: str = "local_loopback") -> PreviewRuntime:
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    runtime.config = replace(
        cfg,
        conversation=replace(cfg.conversation, mode=mode),
        realtime=replace(cfg.realtime, provider=provider, endpoint_url="loopback://local"),
        tts=replace(cfg.tts, output_dir=str(tmp_path / "audio_cache"), play_audio=False, provider="wav_fallback"),
    )
    return runtime


def _make_wav_bytes(pcm_bytes: bytes, *, sample_rate_hz: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate_hz)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


async def _wait_until(predicate: Any, *, timeout: float = 2.0, step: float = 0.01) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("Timed out waiting for condition in realtime host-loop test")
        await asyncio.sleep(step)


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


# ---------------------------------------------------------------------------
# 1. Event -> captions, thinking state, never mirror user ASR onto AI line
# ---------------------------------------------------------------------------


def test_event_loop_captions_thinking_and_no_user_asr_mirroring(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)

    async def _run() -> None:
        backend = MockRealtimeBackend()
        sink = RecordingRealtimePlaybackSink()
        session = RealtimeHostSession(
            backend,
            orb=runtime,
            playback_sink=sink,
            config=RealtimeHostConfig(
                thinking_text="思考中",
                thinking_delay_seconds=0.04,
                idle_timeout_seconds=10.0,
            ),
        )
        await session.start()
        try:
            await backend.push(RealtimeEvent(kind="session_ready", text="ready", metadata={"session_id": "s-01"}))
            await _wait_until(lambda: session.snapshot().ready is True)

            orb = runtime.get_orb_snapshot()
            assert orb["orb_state"] == "listening"
            assert orb["caption_user"] == ""
            assert orb["caption_ai"] == ""
            assert session.snapshot().session_id == "s-01"

            # User transcript updates green user line; MUST NOT mirror user ASR onto white AI line.
            await backend.push(
                RealtimeEvent(
                    kind="user_transcript",
                    text="今天天气怎么样",
                    metadata={"final": True},
                )
            )
            await _wait_until(lambda: session.snapshot().user_text == "今天天气怎么样")
            orb_listen = runtime.get_orb_snapshot()
            assert orb_listen["caption_user"] == "今天天气怎么样"
            assert orb_listen["user_text"] == "今天天气怎么样"
            assert orb_listen["caption_ai"] == ""
            assert orb_listen["orb_state"] in {"listening", "thinking"}

            # While waiting for model output, orb transitions to thinking with "思考中"
            # and still NEVER copies user ASR onto caption_ai.
            await _wait_until(lambda: runtime.get_orb_snapshot()["orb_state"] == "thinking")
            orb_think = runtime.get_orb_snapshot()
            assert orb_think["orb_state"] == "thinking"
            assert orb_think["caption_user"] == "今天天气怎么样"
            assert orb_think["caption_ai"] == ""
            assert "思考中" in orb_think["thinking_text"]
            assert "思考中" in orb_think["thinking_detail"]

            # Streamed assistant_text updates white AI caption and clears thinking.
            await backend.push(RealtimeEvent(kind="assistant_text", text="今天北京"))
            await backend.push(RealtimeEvent(kind="assistant_text", text="晴转多云。"))
            await _wait_until(lambda: session.snapshot().assistant_text == "今天北京晴转多云。")
            orb_speak = runtime.get_orb_snapshot()
            assert orb_speak["orb_state"] == "speaking"
            assert orb_speak["caption_user"] == "今天天气怎么样"
            assert orb_speak["caption_ai"] == "今天北京晴转多云。"
            assert orb_speak["thinking_text"] == ""
            assert orb_speak["thinking_detail"] == ""
        finally:
            await session.stop()
            runtime.close()

    asyncio.run(_run())


def test_startup_watch_does_not_commit_or_stop_without_mic_audio(tmp_path: Path) -> None:
    """Empty 12s commit used to end a silent turn before official ASR text arrived."""
    runtime = _make_runtime(tmp_path)

    async def _run() -> None:
        backend = MockRealtimeBackend()
        session = RealtimeHostSession(
            backend,
            orb=runtime,
            playback_sink=NullRealtimePlaybackSink(),
            config=RealtimeHostConfig(idle_timeout_seconds=30.0, close_on_idle_timeout=True),
        )
        await session.start()
        try:
            await backend.push(RealtimeEvent(kind="session_ready", text="ready"))
            await _wait_until(lambda: session.snapshot().ready is True)
            await asyncio.sleep(1.2)
            assert session.is_running is True
            assert backend.commit_count == 0
            assert session.snapshot().turns_completed == 0
        finally:
            await session.stop()
            runtime.close()

    asyncio.run(_run())


def test_continuous_mic_enters_backend_and_unmutes_official_text_does_not(tmp_path: Path) -> None:
    """PCM is the user turn. Official ASR text is not injected, and unmute waits for PCM."""
    runtime = _make_runtime(tmp_path)

    async def _run() -> None:
        backend = MockRealtimeBackend()
        sink = RecordingRealtimePlaybackSink()
        muted: list[bool] = []

        async def _set_muted(flag: bool) -> None:
            muted.append(bool(flag))

        backend.set_input_audio_muted = _set_muted  # type: ignore[attr-defined]
        session = RealtimeHostSession(
            backend,
            orb=runtime,
            playback_sink=sink,
            config=RealtimeHostConfig(
                thinking_delay_seconds=10.0,
                mute_input_until_mic=True,
                idle_timeout_seconds=60.0,
            ),
        )
        await session.start()
        try:
            await backend.push(RealtimeEvent(kind="session_ready", text="ready"))
            await _wait_until(lambda: session.snapshot().ready is True and muted == [True])
            assert not hasattr(session, "submit_user_text")
            assert backend.submitted_user_texts == []
            assert session.snapshot().user_text == ""

            loud = b"\x40\x1f" * 640
            sent = await session.push_mic_pcm(loud, sample_rate_hz=16000)
            assert sent >= 1
            assert backend.sent_audio
            assert muted == [True, False]
            assert backend.submitted_user_texts == []
            assert session.snapshot().user_text == ""
            assert session.snapshot().turns_completed == 0
            assert session.snapshot().audio_bytes_played == 0

            await backend.push(
                RealtimeEvent(
                    kind="user_transcript",
                    text="你喜欢吃什么",
                    metadata={"final": True, "provider": "doubao_seeduplex"},
                )
            )
            downlink = b"\x01\x00" * 160
            await backend.push(
                RealtimeEvent(
                    kind="assistant_audio",
                    audio=RealtimeAudioChunk(data=downlink, sample_rate_hz=24000),
                )
            )
            await _wait_until(lambda: session.snapshot().user_text == "你喜欢吃什么")
            await _wait_until(lambda: session.snapshot().audio_bytes_played > 0)
            assert runtime.get_orb_snapshot()["caption_ai"] == ""
            assert backend.submitted_user_texts == []
        finally:
            await session.stop()
            runtime.close()

    asyncio.run(_run())


def test_user_speech_stopped_enters_thinking_immediately_without_mirroring(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)

    async def _run() -> None:
        backend = MockRealtimeBackend()
        session = RealtimeHostSession(
            backend,
            orb=runtime,
            playback_sink=NullRealtimePlaybackSink(),
            config=RealtimeHostConfig(thinking_delay_seconds=5.0, idle_timeout_seconds=10.0),
        )
        await session.start()
        try:
            await backend.push(RealtimeEvent(kind="session_ready"))
            await backend.push(RealtimeEvent(kind="user_transcript", text="明天下雨吗"))
            await _wait_until(lambda: runtime.get_orb_snapshot()["caption_user"] == "明天下雨吗")
            assert runtime.get_orb_snapshot()["orb_state"] == "listening"
            assert runtime.get_orb_snapshot()["caption_ai"] == ""

            # Explicit user_speech_stopped (e.g. Doubao VAD) enters thinking immediately.
            await backend.push(RealtimeEvent(kind="user_speech_stopped"))
            await _wait_until(lambda: runtime.get_orb_snapshot()["orb_state"] == "thinking")
            orb = runtime.get_orb_snapshot()
            assert orb["caption_user"] == "明天下雨吗"
            assert orb["caption_ai"] == ""
            assert "思考中" in orb["thinking_detail"]
        finally:
            await session.stop()
            runtime.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 2. assistant_audio -> sink.play_pcm AND interrupted -> sink.stop (barge-in)
# ---------------------------------------------------------------------------


def test_audio_playback_and_immediate_barge_in_keeps_both_captions_visible(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)

    async def _run() -> None:
        backend = MockRealtimeBackend()
        sink = RecordingRealtimePlaybackSink()
        session = RealtimeHostSession(
            backend,
            orb=runtime,
            playback_sink=sink,
            config=RealtimeHostConfig(thinking_delay_seconds=5.0, idle_timeout_seconds=10.0),
        )
        await session.start()
        try:
            await backend.push(RealtimeEvent(kind="session_ready"))
            await backend.push(RealtimeEvent(kind="user_transcript", text="讲一个睡前故事"))
            await backend.push(RealtimeEvent(kind="assistant_text", text="从前有一座安静的小山村"))
            pcm1 = b"\x01\x02" * 240
            pcm2 = b"\x03\x04" * 240
            await backend.push(
                RealtimeEvent(
                    kind="assistant_audio",
                    audio=RealtimeAudioChunk(data=pcm1, sample_rate_hz=24000, channels=1, codec="pcm16"),
                )
            )
            await backend.push(
                RealtimeEvent(
                    kind="assistant_audio",
                    audio=RealtimeAudioChunk(data=pcm2, sample_rate_hz=24000, channels=1, codec="pcm16"),
                )
            )
            await _wait_until(lambda: len(sink.chunks) == 2)
            assert sink.is_playing is True
            assert sink.total_bytes == len(pcm1) + len(pcm2)
            assert runtime.get_orb_snapshot()["orb_state"] == "speaking"

            # Barge-in interrupted event MUST stop playback synchronously AND keep BOTH captions visible.
            await backend.push(RealtimeEvent(kind="interrupted", text="barge-in"))
            await _wait_until(lambda: session.snapshot().interrupt_count == 1)

            assert sink.is_playing is False
            assert sink.stop_count == 1
            assert sink.active_chunks == []
            assert sink.events == [f"play:{len(pcm1)}", f"play:{len(pcm2)}", "stop"]

            orb_after_barge = runtime.get_orb_snapshot()
            assert orb_after_barge["orb_state"] == "listening"
            assert orb_after_barge["tts_active"] is False
            # Visual rule: BOTH green user line AND white assistant line stay visible on barge-in.
            assert orb_after_barge["caption_user"] == "讲一个睡前故事"
            assert orb_after_barge["caption_ai"] == "从前有一座安静的小山村"

            # Follow-up interrupting user utterance updates green line while preserving interrupted white line.
            await backend.push(RealtimeEvent(kind="user_transcript", text="换一个科幻故事"))
            await _wait_until(lambda: runtime.get_orb_snapshot()["caption_user"] == "换一个科幻故事")
            orb_follow = runtime.get_orb_snapshot()
            assert orb_follow["caption_user"] == "换一个科幻故事"
            assert orb_follow["caption_ai"] == "从前有一座安静的小山村"

            # Host-initiated interrupt() also stops sink immediately and forwards to backend.
            await backend.push(
                RealtimeEvent(
                    kind="assistant_audio",
                    audio=RealtimeAudioChunk(data=pcm1, sample_rate_hz=24000),
                )
            )
            await _wait_until(lambda: sink.is_playing is True)
            await session.interrupt()
            assert sink.is_playing is False
            assert backend.interrupt_count == 1
        finally:
            await session.stop()
            runtime.close()

    asyncio.run(_run())


def test_assistant_audio_before_text_never_copies_user_text_to_ai_caption(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)

    async def _run() -> None:
        backend = MockRealtimeBackend()
        sink = RecordingRealtimePlaybackSink()
        session = RealtimeHostSession(
            backend,
            orb=runtime,
            playback_sink=sink,
            config=RealtimeHostConfig(thinking_delay_seconds=5.0, idle_timeout_seconds=10.0),
        )
        await session.start()
        try:
            await backend.push(RealtimeEvent(kind="session_ready"))
            await backend.push(RealtimeEvent(kind="user_transcript", text="你好呀"))
            await backend.push(
                RealtimeEvent(
                    kind="assistant_audio",
                    audio=RealtimeAudioChunk(data=b"\x10\x20" * 160, sample_rate_hz=24000),
                )
            )
            await _wait_until(lambda: len(sink.chunks) == 1)
            orb = runtime.get_orb_snapshot()
            assert orb["orb_state"] == "speaking"
            assert orb["caption_user"] == "你好呀"
            assert orb["caption_ai"] == ""
        finally:
            await session.stop()
            runtime.close()

    asyncio.run(_run())


def test_wav_orb_playback_sink_writes_wav_and_cancels_cleanly_on_stop(tmp_path: Path) -> None:
    ready_calls: list[tuple[str, int]] = []
    sink = WavOrbRealtimePlaybackSink(
        output_dir=tmp_path / "audio_cache",
        on_audio_ready=lambda url, dur: ready_calls.append((url, dur)),
        play_locally=False,
    )
    pcm = b"\x00\x10" * 2400  # 100ms at 24kHz mono PCM16
    sink.play_pcm(RealtimeAudioChunk(data=pcm, sample_rate_hz=24000, channels=1, codec="pcm16"))
    assert sink.is_playing is True
    sink.flush()
    assert sink.is_playing is False
    assert len(ready_calls) == 1
    audio_url, duration_ms = ready_calls[0]
    assert audio_url.startswith("/api/audio/realtime_")
    assert audio_url.endswith(".wav")
    assert duration_ms == 100
    assert sink.last_wav_path is not None and sink.last_wav_path.is_file()

    # Verify stop() drops un-flushed PCM immediately without creating a WAV file.
    sink.play_pcm(RealtimeAudioChunk(data=pcm, sample_rate_hz=24000, channels=1, codec="pcm16"))
    assert sink.is_playing is True
    sink.stop()
    assert sink.is_playing is False
    sink.flush()
    assert len(ready_calls) == 1


# ---------------------------------------------------------------------------
# 3. Lifecycle state machine: turn_complete, idle timeout, closing/closed, error
# ---------------------------------------------------------------------------


def test_turn_complete_idle_timeout_session_closed_and_error_states(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)

    async def _run() -> None:
        # Part A: turn_complete -> listening -> idle after post_turn_idle_seconds
        backend_a = MockRealtimeBackend()
        sink_a = RecordingRealtimePlaybackSink()
        session_a = RealtimeHostSession(
            backend_a,
            orb=runtime,
            playback_sink=sink_a,
            config=RealtimeHostConfig(
                thinking_delay_seconds=5.0,
                idle_timeout_seconds=10.0,
                post_turn_idle_seconds=0.05,
            ),
        )
        await session_a.start()
        try:
            await backend_a.push(RealtimeEvent(kind="session_ready"))
            await backend_a.push(RealtimeEvent(kind="user_transcript", text="几点了"))
            await backend_a.push(RealtimeEvent(kind="assistant_text", text="现在是下午五点。"))
            await backend_a.push(
                RealtimeEvent(kind="assistant_audio", audio=RealtimeAudioChunk(data=b"\x01\x02" * 80))
            )
            await backend_a.push(RealtimeEvent(kind="turn_complete"))

            await _wait_until(lambda: session_a.snapshot().turns_completed == 1)
            assert sink_a.flush_count >= 1
            assert runtime.get_orb_snapshot()["turn_complete"] is True
            assert runtime.get_orb_snapshot()["thinking_text"] == ""

            # Post-turn idle timeout returns orb cleanly to idle.
            await _wait_until(lambda: runtime.get_orb_snapshot()["orb_state"] == "idle", timeout=1.0)
            assert runtime.get_orb_snapshot()["keep_orb"] is False

            # session_closing and session_closed stop playback and leave orb idle.
            await backend_a.push(RealtimeEvent(kind="session_closing", text="goAway"))
            await _wait_until(lambda: session_a.snapshot().closing is True)
            await backend_a.push(RealtimeEvent(kind="session_closed", text="closed"))
            await backend_a.finish_stream()
            await session_a.wait_closed()
            assert runtime.get_orb_snapshot()["orb_state"] == "idle"
            assert session_a.is_running is False
        finally:
            await session_a.stop()

        # Part B: idle timeout right after session_ready returns orb to idle
        backend_b = MockRealtimeBackend()
        session_b = RealtimeHostSession(
            backend_b,
            orb=runtime,
            config=RealtimeHostConfig(idle_timeout_seconds=0.05),
        )
        await session_b.start()
        try:
            await backend_b.push(RealtimeEvent(kind="session_ready"))
            await _wait_until(lambda: runtime.get_orb_snapshot()["orb_state"] == "listening")
            await _wait_until(lambda: runtime.get_orb_snapshot()["orb_state"] == "idle", timeout=1.0)
        finally:
            await session_b.stop()

        # Part C: error event sets orb to error (preserved after stream terminates until explicit stop())
        backend_c = MockRealtimeBackend()
        sink_c = RecordingRealtimePlaybackSink()
        session_c = RealtimeHostSession(backend_c, orb=runtime, playback_sink=sink_c)
        await session_c.start()
        try:
            await backend_c.push(RealtimeEvent(kind="session_ready"))
            await backend_c.push(
                RealtimeEvent(kind="assistant_audio", audio=RealtimeAudioChunk(data=b"\x01\x02" * 40))
            )
            await _wait_until(lambda: sink_c.is_playing is True)
            await backend_c.push(RealtimeEvent(kind="error", text="upstream disconnected"))
            await backend_c.finish_stream()
            await session_c.wait_closed()

            assert sink_c.is_playing is False
            orb_err = runtime.get_orb_snapshot()
            assert orb_err["orb_state"] == "error"
            assert "upstream disconnected" in orb_err["subtitle"]
            assert session_c.snapshot().last_error == "upstream disconnected"
        finally:
            await session_c.stop()
            assert runtime.get_orb_snapshot()["orb_state"] == "idle"
            runtime.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. Tool-call normalization (mock + Gemini Live toolCall + Doubao function_call)
# ---------------------------------------------------------------------------


def test_tool_call_reaches_stub_callback_from_mock_gemini_and_doubao(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    received: list[RealtimeToolCall] = []

    async def _async_tool_hook(tc: RealtimeToolCall) -> None:
        received.append(tc)

    async def _run() -> None:
        backend = MockRealtimeBackend()
        session = RealtimeHostSession(
            backend,
            orb=runtime,
            on_tool_call=_async_tool_hook,
            config=RealtimeHostConfig(thinking_delay_seconds=5.0),
        )
        await session.start()
        try:
            await backend.push(RealtimeEvent(kind="session_ready"))

            # 1) Direct normalized tool_call event from mock
            await backend.push(
                RealtimeEvent(
                    kind="tool_call",
                    text="get_weather",
                    metadata={
                        "provider": "mock_realtime",
                        "call_id": "call-mock-1",
                        "name": "get_weather",
                        "arguments": {"city": "上海"},
                    },
                )
            )

            # 2) Gemini Live raw toolCall -> parse_server_message -> host loop hook
            gemini = GeminiLiveRealtimeBackend(RealtimeVoiceConfig(provider="gemini_live"))
            gemini_events = gemini.parse_server_message(
                {
                    "toolCall": {
                        "functionCalls": [
                            {"id": "gem-call-2", "name": "set_timer", "args": {"minutes": 5}},
                        ]
                    }
                }
            )
            assert len(gemini_events) == 1 and gemini_events[0].kind == "tool_call"
            for ev in gemini_events:
                await backend.push(ev)

            # 3) Doubao Seeduplex raw response.function_call_arguments.done -> parse_server_message -> hook
            doubao = DoubaoSeeduplexRealtimeBackend(RealtimeVoiceConfig(provider="doubao_seeduplex"))
            doubao_events = doubao.parse_server_message(
                {
                    "type": "response.function_call_arguments.done",
                    "call_id": "db-call-3",
                    "name": "query_calendar",
                    "arguments": '{"date": "2026-12-07"}',
                }
            )
            assert len(doubao_events) == 1 and doubao_events[0].kind == "tool_call"
            for ev in doubao_events:
                await backend.push(ev)

            # Verify Doubao speech_stopped and output_audio.done mappings too
            assert doubao.parse_server_message({"type": "input_audio_buffer.speech_stopped"})[0].kind == "user_speech_stopped"
            assert doubao.parse_server_message({"type": "response.output_audio.done"})[0].kind == "assistant_audio_done"

            await _wait_until(lambda: len(received) == 3)

            assert [(tc.name, tc.call_id, tc.arguments, tc.provider) for tc in received] == [
                ("get_weather", "call-mock-1", {"city": "上海"}, "mock_realtime"),
                ("set_timer", "gem-call-2", {"minutes": 5}, "gemini_live"),
                ("query_calendar", "db-call-3", {"date": "2026-12-07"}, "doubao_seeduplex"),
            ]
            assert session.snapshot().tool_calls_count == 3
            assert runtime.get_orb_snapshot()["orb_state"] == "thinking"
        finally:
            await session.stop()
            runtime.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 5. Mic uplink framing (20ms / 640-byte PCM16) & Queue / AsyncIterable sources
# ---------------------------------------------------------------------------


def test_mic_uplink_framing_640_bytes_and_sources() -> None:
    # 100ms of 16kHz mono PCM16 = 3200 bytes -> five 640-byte (20ms) frames
    raw_100ms = bytes(range(256)) * 12 + bytes(range(128))
    assert len(raw_100ms) == 3200
    frames = slice_pcm_frames(RealtimeAudioChunk(data=raw_100ms, sample_rate_hz=16000))
    assert len(frames) == 5
    assert all(len(f.data) == DEFAULT_PCM16_FRAME_BYTES == 640 for f in frames)
    assert b"".join(f.data for f in frames) == raw_100ms

    wav_data = _make_wav_bytes(raw_100ms, sample_rate_hz=16000, channels=1)
    wav_frames = pcm_chunks_from_wav_bytes(wav_data)
    assert len(wav_frames) == 5
    assert all(len(f.data) == 640 for f in wav_frames)

    async def _run() -> None:
        backend = MockRealtimeBackend()
        mic = QueueRealtimeMicSource()
        session = RealtimeHostSession(backend, mic_source=mic)
        await session.start()
        try:
            # Feed 1600 bytes (50ms) -> 640 + 640 + 320 bytes
            await mic.push_pcm(b"\x11\x22" * 800, sample_rate_hz=16000)
            await _wait_until(lambda: len(backend.sent_audio) == 3)
            assert [len(c.data) for c in backend.sent_audio] == [640, 640, 320]

            # Direct push_mic_audio also frames into 640-byte chunks
            sent = await session.push_mic_audio(RealtimeAudioChunk(data=b"\x33\x44" * 640, sample_rate_hz=16000))
            assert sent == 2
            assert [len(c.data) for c in backend.sent_audio[-2:]] == [640, 640]
            assert session.snapshot().mic_frames_sent == 5
        finally:
            await session.stop()

        # AsyncIterableMicSource works cleanly too
        async def _gen() -> AsyncIterator[RealtimeAudioChunk]:
            yield RealtimeAudioChunk(data=b"\x01\x02" * 320, sample_rate_hz=16000)
            yield RealtimeAudioChunk(data=b"\x03\x04" * 320, sample_rate_hz=16000)

        backend2 = MockRealtimeBackend()
        session2 = RealtimeHostSession(backend2, mic_source=AsyncIterableMicSource(_gen()))
        await session2.start()
        try:
            await _wait_until(lambda: len(backend2.sent_audio) == 2)
            assert [len(c.data) for c in backend2.sent_audio] == [640, 640]
        finally:
            await session2.stop()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 6. PreviewRuntime + HTTP server integration & Mode 3 guardrail
# ---------------------------------------------------------------------------


def test_runtime_and_http_api_mode3_guardrail_and_local_loopback_session(tmp_path: Path) -> None:
    # A) Default Path B (conversation.mode = "onebot") rejects Mode 3 session start without disturbance.
    rt_path_b = _make_runtime(tmp_path / "pb", mode="onebot", provider="local_loopback")
    with pytest.raises(ConfigError, match="realtime_voice"):
        rt_path_b.start_realtime_host_session()
    rt_path_b.close()

    # B) Mode 3 local_loopback end-to-end via HTTP API + /api/orb + /api/audio
    runtime = _make_runtime(tmp_path / "rt", mode="realtime_voice", provider="local_loopback")
    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        code, st0 = _http_json(f"{base}/api/realtime/session/status")
        assert code == 200
        assert st0["mode_active"] is True
        assert st0["running"] is False

        code, started = _http_json(
            f"{base}/api/realtime/session/start",
            {"idle_timeout_seconds": 30.0, "thinking_delay_seconds": 0.2},
        )
        assert code == 200
        assert started["running"] is True
        assert started["provider"] == "local_loopback"

        # Wait for session_ready to drive /api/orb -> listening
        deadline = time.time() + 2.0
        while time.time() < deadline:
            _, orb_now = _http_json(f"{base}/api/orb")
            if orb_now["orb_state"] == "listening":
                break
            time.sleep(0.02)
        assert orb_now["orb_state"] == "listening"

        # Push 1280 bytes (40ms @ 16kHz mono PCM16) over /api/realtime/mic -> 2 x 640-byte frames
        wav_b64 = base64.b64encode(_make_wav_bytes(b"\x01\x02" * 640, sample_rate_hz=16000)).decode("ascii")
        code, mic_res = _http_json(
            f"{base}/api/realtime/mic",
            {"audio_base64": wav_b64, "is_wav": True},
        )
        assert code == 200
        assert mic_res["ok"] is True
        assert mic_res["frames_sent"] == 2
        assert mic_res["bytes_sent"] == 1280

        # Submit loopback text with audio -> exercises captions + WavOrbRealtimePlaybackSink + turn_complete
        code, txt_res = _http_json(
            f"{base}/api/realtime/session/text",
            {"text": "测试实时回环", "emit_audio": True},
        )
        assert code == 200
        assert txt_res["ok"] is True
        assert "测试实时回环" in txt_res["reply_text"]

        deadline = time.time() + 2.0
        st_done: dict[str, Any] = {}
        while time.time() < deadline:
            _, st_done = _http_json(f"{base}/api/realtime/session/status")
            if st_done["turns_completed"] >= 1:
                break
            time.sleep(0.02)
        assert st_done["turns_completed"] == 1
        assert st_done["audio_chunks_played"] >= 1
        assert st_done["user_text"] == "测试实时回环"
        assert "测试实时回环" in st_done["assistant_text"]

        _, orb_after = _http_json(f"{base}/api/orb")
        assert orb_after["caption_user"] == "测试实时回环"
        assert "测试实时回环" in orb_after["caption_ai"]
        assert orb_after["last_audio_url"] is not None
        assert orb_after["last_audio_url"].startswith("/api/audio/realtime_")

        # Published WAV is immediately fetchable via existing /api/audio/ endpoint
        with urllib.request.urlopen(f"{base}{orb_after['last_audio_url']}", timeout=5) as resp:
            assert resp.status == 200
            assert resp.read(4) == b"RIFF"

        # Interrupt endpoint works cleanly
        code, intr = _http_json(f"{base}/api/realtime/session/interrupt", {})
        assert code == 200
        assert intr["running"] is True

        # Stop returns orb cleanly to idle
        code, stopped = _http_json(f"{base}/api/realtime/session/stop", {})
        assert code == 200
        assert stopped["running"] is False
        _, orb_idle = _http_json(f"{base}/api/orb")
        assert orb_idle["orb_state"] == "idle"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        runtime.close()


def test_realtime_host_session_from_config_constructs_configured_backend() -> None:
    session = RealtimeHostSession.from_config(RealtimeVoiceConfig(provider="local_loopback"))
    assert isinstance(session.backend, LocalLoopbackRealtimeBackend)
    assert session.provider_name == "local_loopback"


def test_http_mode3_guardrail_returns_400_in_path_b_and_raw_pcm_mic_upload(tmp_path: Path) -> None:
    # Verify HTTP endpoint rejects starting Mode 3 while on default Path B (onebot)
    rt_pb = _make_runtime(tmp_path / "pb_http", mode="onebot", provider="local_loopback")
    srv_pb = create_web_server(rt_pb, host="127.0.0.1", port=0)
    _, port_pb = srv_pb.server_address
    t_pb = threading.Thread(target=srv_pb.serve_forever, daemon=True)
    t_pb.start()
    try:
        code, body = _http_json(f"http://127.0.0.1:{port_pb}/api/realtime/session/start", {})
        assert code == 400
        assert "realtime_voice" in body["error"]
    finally:
        srv_pb.shutdown()
        srv_pb.server_close()
        t_pb.join(timeout=3)
        rt_pb.close()

    # Verify raw binary PCM16 upload on POST /api/realtime/mic
    rt = _make_runtime(tmp_path / "rt_raw", mode="realtime_voice", provider="local_loopback")
    srv = create_web_server(rt, host="127.0.0.1", port=0)
    _, port = srv.server_address
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        code, _ = _http_json(f"{base}/api/realtime/session/start", {})
        assert code == 200
        req = urllib.request.Request(
            f"{base}/api/realtime/mic?rate=16000&channels=1",
            data=b"\x05\x06" * 960,  # 1920 bytes = 3 x 640-byte (20ms) frames
            headers={"Content-Type": "application/octet-stream"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            assert resp.status == 200
            mic_res = json.loads(resp.read().decode("utf-8"))
        assert mic_res["ok"] is True
        assert mic_res["frames_sent"] == 3
        assert mic_res["bytes_sent"] == 1920
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)
        rt.close()


def test_real_cloud_adapters_drive_host_session_loop_offline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Offline proof that GeminiLiveRealtimeBackend and DoubaoSeeduplexRealtimeBackend drive RealtimeHostSession."""

    class _FakeWS:
        def __init__(self, incoming: list[str], *, close_ack: bool = False) -> None:
            self.sent: list[str] = []
            self._close_ack = close_ack
            self._q: asyncio.Queue[str | None] = asyncio.Queue()
            for frame in incoming:
                self._q.put_nowait(frame)

        async def send(self, data: str) -> None:
            self.sent.append(data)
            if self._close_ack and json.loads(data).get("type") == "session.close":
                await self._q.put(json.dumps({"type": "session.closed"}))

        async def recv(self) -> str:
            item = await self._q.get()
            if item is None:
                raise StopAsyncIteration("closed")
            return item

        async def close(self) -> None:
            self._q.put_nowait(None)

    monkeypatch.setenv("LX04_GEMINI_LIVE_API_KEY", "offline-test-gemini-key")
    monkeypatch.setenv("LX04_DOUBAO_SEEDUPLEX_API_KEY", "offline-test-doubao-key")

    async def _run() -> None:
        pcm_out = b"\x01\x02" * 160
        rt_g = _make_runtime(tmp_path / "gem", mode="realtime_voice", provider="gemini_live")
        g_tools: list[RealtimeToolCall] = []
        g_sink = RecordingRealtimePlaybackSink()
        g_ws = _FakeWS(
            [
                json.dumps({"setupComplete": {}}),
                json.dumps({"serverContent": {"inputTranscription": {"text": "查一下天气", "finished": True}}}),
                json.dumps(
                    {
                        "toolCall": {
                            "functionCalls": [{"id": "g-1", "name": "weather_lookup", "args": {"city": "北京"}}]
                        }
                    }
                ),
                json.dumps(
                    {
                        "serverContent": {
                            "outputTranscription": {"text": "北京今天晴。"},
                            "modelTurn": {
                                "parts": [
                                    {
                                        "inlineData": {
                                            "mimeType": "audio/pcm;rate=24000",
                                            "data": base64.b64encode(pcm_out).decode("ascii"),
                                        }
                                    }
                                ]
                            },
                        }
                    }
                ),
                json.dumps({"serverContent": {"interrupted": True}}),
            ]
        )
        g_backend = GeminiLiveRealtimeBackend(
            RealtimeVoiceConfig(provider="gemini_live", endpoint_url="loopback://local"),
            secrets_file=tmp_path / "missing.json",
            connect_fn=lambda _url: g_ws,
            enable_fallback=False,
        )
        g_session = RealtimeHostSession(
            g_backend,
            orb=rt_g,
            playback_sink=g_sink,
            on_tool_call=lambda tc: g_tools.append(tc),
            config=RealtimeHostConfig(thinking_delay_seconds=5.0),
        )
        await g_session.start()
        try:
            await _wait_until(lambda: g_session.snapshot().interrupt_count == 1)
            assert len(g_tools) == 1 and g_tools[0].name == "weather_lookup"
            assert g_sink.total_bytes == len(pcm_out)
            assert g_sink.is_playing is False
            orb_g = rt_g.get_orb_snapshot()
            assert orb_g["orb_state"] == "listening"
            assert orb_g["caption_user"] == "查一下天气"
            assert orb_g["caption_ai"] == "北京今天晴。"
        finally:
            await g_session.stop()
            rt_g.close()

        rt_d = _make_runtime(tmp_path / "doubao", mode="realtime_voice", provider="doubao_seeduplex")
        d_tools: list[RealtimeToolCall] = []
        d_sink = RecordingRealtimePlaybackSink()
        d_ws = _FakeWS(
            [
                json.dumps({"type": "session.created", "session": {"id": "db-sess-1"}}),
                json.dumps(
                    {
                        "type": "conversation.item.input_audio_transcription.completed",
                        "transcript": "打开客厅灯",
                    }
                ),
                json.dumps({"type": "input_audio_buffer.speech_stopped"}),
                json.dumps(
                    {
                        "type": "response.function_call_arguments.done",
                        "call_id": "d-1",
                        "name": "toggle_light",
                        "arguments": '{"room": "living_room"}',
                    }
                ),
                json.dumps({"type": "response.output_audio_transcript.delta", "delta": "好的，已记录。"}),
                json.dumps(
                    {
                        "type": "response.output_audio.delta",
                        "delta": base64.b64encode(pcm_out).decode("ascii"),
                    }
                ),
                json.dumps({"type": "response.output_audio.done"}),
                json.dumps({"type": "response.done"}),
            ],
            close_ack=True,
        )
        d_backend = DoubaoSeeduplexRealtimeBackend(
            RealtimeVoiceConfig(provider="doubao_seeduplex", endpoint_url="loopback://local"),
            secrets_file=tmp_path / "missing.json",
            connect_fn=lambda _url, **_kw: d_ws,
        )
        d_session = RealtimeHostSession(
            d_backend,
            orb=rt_d,
            playback_sink=d_sink,
            on_tool_call=lambda tc: d_tools.append(tc),
            config=RealtimeHostConfig(thinking_delay_seconds=5.0, post_turn_idle_seconds=0.05),
        )
        await d_session.start()
        try:
            await _wait_until(lambda: d_session.snapshot().turns_completed == 1)
            assert len(d_tools) == 1
            assert d_tools[0].name == "toggle_light"
            assert d_tools[0].arguments == {"room": "living_room"}
            assert d_sink.total_bytes == len(pcm_out)
            assert d_sink.flush_count >= 1
            await _wait_until(lambda: rt_d.get_orb_snapshot()["orb_state"] == "idle", timeout=1.0)
            orb_d = rt_d.get_orb_snapshot()
            assert orb_d["caption_user"] == "打开客厅灯"
            assert orb_d["caption_ai"] == "好的，已记录。"
        finally:
            await d_session.stop()
            rt_d.close()

    asyncio.run(_run())

