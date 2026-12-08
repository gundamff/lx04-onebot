import asyncio
import struct
import threading
import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import patch

from lx04_onebot.realtime.base import RealtimeAudioChunk, RealtimeEvent
from lx04_onebot.realtime.host_session import RealtimeHostConfig, RealtimeHostSession


def _pcm(peak: int, samples: int = 320) -> bytes:
    return struct.pack("<" + "h" * samples, *([peak] * samples))


class _Backend:
    provider_name = "mock"

    def __init__(self):
        self.audio = []
        self.mutes = []
        self.commits = 0
        self._q = asyncio.Queue()

    async def open_session(self):
        await self._q.put(RealtimeEvent(kind="session_ready", text="", metadata={"session_id": "s1"}))

    async def close_session(self):
        return None

    async def send_audio(self, chunk):
        self.audio.append(chunk)

    async def commit_input_audio(self):
        self.commits += 1

    async def set_input_audio_muted(self, muted: bool):
        self.mutes.append(bool(muted))

    async def interrupt(self):
        return None

    async def receive_events(self):
        while True:
            item = await self._q.get()
            if item is None:
                break
            yield item


class _Orb:
    def set_preview_orb_state(self, *a, **k):
        return None


class HostUnmuteAndCommitTests(unittest.TestCase):
    def test_unmute_on_first_silent_frame_then_commit_after_speech(self):
        backend = _Backend()
        session = RealtimeHostSession(
            backend,
            orb=_Orb(),
            config=RealtimeHostConfig(
                mute_input_until_mic=True,
                defer_idle_until_user_audio=True,
                close_on_idle_timeout=False,
                idle_timeout_seconds=30,
            ),
        )

        async def _run():
            await session.start()
            await asyncio.sleep(0.05)
            self.assertIn(True, backend.mutes)
            await session.push_mic_pcm(_pcm(0))
            self.assertIn(False, backend.mutes)
            await session.push_mic_pcm(_pcm(5000))
            for _ in range(8):
                await session.push_mic_pcm(_pcm(0))
                await asyncio.sleep(0.12)
            self.assertGreaterEqual(backend.commits, 1)
            await session.stop()

        asyncio.run(_run())


class MicArmingPrerollTests(unittest.TestCase):
    def test_mic_post_buffers_before_session_assigned(self):
        from lx04_onebot.web.runtime import PreviewRuntime

        rt = PreviewRuntime.__new__(PreviewRuntime)
        rt._lock = threading.RLock()
        rt._realtime_session = None
        rt._realtime_mic_arming = False
        rt._realtime_mic_preroll = deque()
        rt._realtime_mic_preroll_bytes = 0
        rt._realtime_device_handoff = False
        rt._realtime_playback_sink_name = ""
        rt.config = SimpleNamespace(
            conversation=SimpleNamespace(mode="realtime_voice"),
            realtime=SimpleNamespace(provider="doubao_seeduplex", handoff_after_xiaoai_wake=True),
        )

        with self.assertRaises(ValueError):
            rt.push_realtime_mic_audio(_pcm(3000, samples=1600))

        with rt._lock:
            rt._realtime_mic_arming = True
        with patch.object(PreviewRuntime, "realtime_host_status", return_value={"running": False}):
            res = rt.push_realtime_mic_audio(_pcm(3000, samples=1600), sample_rate_hz=16000, channels=1, codec="pcm16")
        self.assertTrue(res.get("ok"))
        self.assertTrue(res.get("buffered"))
        self.assertGreater(rt._realtime_mic_preroll_bytes, 0)


if __name__ == "__main__":
    unittest.main()
