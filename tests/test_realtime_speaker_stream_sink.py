"""SpeakerStreamRealtimePlaybackSink: continuous PCM for device AudioTrack pull."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from lx04_onebot.realtime.base import RealtimeAudioChunk
from lx04_onebot.realtime.playback import SpeakerStreamRealtimePlaybackSink


def test_stream_sink_buffers_pcm_without_wav_segments(tmp_path: Path) -> None:
    sink = SpeakerStreamRealtimePlaybackSink(output_dir=tmp_path / "cache")
    pcm = b"\x01\x00" * 4800  # 200ms @ 24kHz
    sink.play_pcm(RealtimeAudioChunk(data=pcm, sample_rate_hz=24000, channels=1, codec="pcm16"))
    assert sink.is_playing is True
    assert not list((tmp_path / "cache").glob("*.wav"))

    collected = bytearray()

    def _reader() -> None:
        for chunk in sink.iter_stream_chunks(read_timeout=0.1):
            collected.extend(chunk)

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    t.join(timeout=2.0)
    assert len(collected) == len(pcm)


def test_stream_sink_stop_ends_iterator_for_barge_in_flush(tmp_path: Path) -> None:
    sink = SpeakerStreamRealtimePlaybackSink(output_dir=tmp_path / "cache")
    sink.play_pcm(RealtimeAudioChunk(data=b"\x00\x01" * 1200, sample_rate_hz=24000, channels=1))

    out: list[bytes] = []

    def _reader() -> None:
        for chunk in sink.iter_stream_chunks(read_timeout=0.2):
            out.append(chunk)

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    import time

    time.sleep(0.05)
    sink.stop()
    t.join(timeout=2.0)
    assert sink.stop_count == 1
    assert sum(len(c) for c in out) > 0