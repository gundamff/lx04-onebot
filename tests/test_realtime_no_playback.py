"""Regression: Seeduplex downlink must reach STREAM_ALARM (no silent in-memory buffer)."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from lx04_onebot.realtime.base import RealtimeAudioChunk, RealtimeEvent
from lx04_onebot.realtime.host_session import RealtimeHostConfig, RealtimeHostSession
from lx04_onebot.realtime.playback import SpeakerAlarmRealtimePlaybackSink


class _Cp:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class SpeakerAlarmAutoFlushTests(unittest.TestCase):
    def test_auto_flush_dispatches_play_without_explicit_flush(self) -> None:
        plays: list[tuple] = []
        with tempfile.TemporaryDirectory() as td:
            sink = SpeakerAlarmRealtimePlaybackSink(
                output_dir=Path(td) / "audio_cache",
                service_origin="http://192.168.31.10:8875",
                adb_runner=lambda *args: plays.append(args) or _Cp(),
                auto_flush_ms=200,
            )
            # 240ms @ 24kHz mono pcm16
            pcm = b"\x01\x00" * 5760
            sink.play_pcm(RealtimeAudioChunk(data=pcm, sample_rate_hz=24000, channels=1, codec="pcm16"))
            self.assertGreaterEqual(len(plays), 1, "auto_flush must dispatch play without audio.done")
            self.assertGreaterEqual(len(sink.written_files), 1)
            self.assertTrue(sink.written_files[0].is_file())

    def test_runtime_or_default_enables_positive_auto_flush(self) -> None:
        runtime = Path("src/lx04_onebot/web/runtime.py").read_text(encoding="utf-8")
        playback = Path("src/lx04_onebot/realtime/playback.py").read_text(encoding="utf-8")
        enabled = (
            "auto_flush_ms=320" in runtime
            or "auto_flush_ms = 320" in runtime
            or "DEFAULT_SPEAKER_ALARM_AUTO_FLUSH_MS" in runtime
            or "auto_flush_ms: int = 320" in playback
        )
        self.assertTrue(enabled, "device_handoff SpeakerAlarm must auto-flush streaming PCM")


class _FakeBackend:
    provider_name = "doubao_seeduplex"

    async def open_session(self) -> None:
        return None

    async def close_session(self) -> None:
        return None

    async def send_audio(self, chunk: RealtimeAudioChunk) -> None:
        return None

    async def receive_events(self):
        if False:
            yield None


class _Orb:
    def __init__(self) -> None:
        self.marks: list[str] = []
        self.states: list[str] = []

    def set_preview_orb_state(self, state: str, **kwargs):
        self.states.append(state)
        return {"ok": True, "state": state}

    def mark_turn_complete(self, reason: str = "") -> None:
        self.marks.append(reason)


class EmptyResponseDoneTests(unittest.TestCase):
    def test_empty_response_done_does_not_mark_agent_turn_complete(self) -> None:
        async def _run() -> None:
            backend = _FakeBackend()
            orb = _Orb()
            with tempfile.TemporaryDirectory() as td:
                sink = SpeakerAlarmRealtimePlaybackSink(
                    output_dir=Path(td),
                    adb_runner=lambda *args: _Cp(),
                    auto_flush_ms=200,
                )
                session = RealtimeHostSession(
                    backend,
                    orb=orb,
                    playback_sink=sink,
                    config=RealtimeHostConfig(idle_timeout_seconds=30, close_on_idle_timeout=False),
                )
                # Minimal start state
                session._running = True
                session._ready = True
                await session._handle_event(
                    RealtimeEvent(kind="session_ready", text="ok", metadata={"session_id": "s1"})
                )
                await session._handle_event(
                    RealtimeEvent(
                        kind="turn_complete",
                        text="",
                        metadata={"provider": "doubao_seeduplex", "event_type": "response.done"},
                    )
                )
                st = session.snapshot()
                self.assertEqual(st.turns_completed, 0)
                self.assertEqual(orb.marks, [])
                self.assertEqual(st.orb_state, "listening")

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
