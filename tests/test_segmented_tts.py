"""Tests for sentence-segmented TTS (splitter, parallel synth, WAV concat)."""

from __future__ import annotations

import asyncio
import io
import wave
from dataclasses import replace
from pathlib import Path

import pytest

from lx04_onebot.config import OneBotConfig, PipelineConfig, TTSConfig
from lx04_onebot.models import TTSResult
from lx04_onebot.onebot import MockOneBotClient
from lx04_onebot.pipeline import TurnBasedPipeline
from lx04_onebot.text import split_speaker_sentences
from lx04_onebot.tts import (
    ConsoleStubTTS,
    EdgeTTSProvider,
    HttpTTSProvider,
    LocalCommandTTS,
    MiMoTTSProvider,
    SegmentedTTSProvider,
    SystemTTSProvider,
    WavFallbackTTS,
)
from lx04_onebot.tts.base import TTSProvider
from lx04_onebot.tts.segmented import (
    concat_wav_files,
    provider_supports_segmented_wav,
    speak_plain_segmented,
)
from lx04_onebot.web import PreviewRuntime


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", []),
        ("   ", []),
        ("你好。", ["你好。"]),
        ("第一句。第二句！第三句？", ["第一句。", "第二句！", "第三句？"]),
        ("Hello! How are you? Fine.", ["Hello!", "How are you?", "Fine."]),
        ("完整一句。啊", ["完整一句。啊"]),  # trailing crumb merges
        ("第一句。\n第二句。", ["第一句。", "第二句。"]),
        ("只有逗号，没有句号，还是一句", ["只有逗号，没有句号，还是一句"]),
    ],
)
def test_split_speaker_sentences(raw: str, expected: list[str]) -> None:
    assert split_speaker_sentences(raw) == expected


def test_split_soft_wraps_long_clause() -> None:
    long = "这是一段没有句号但是特别特别特别特别特别特别特别特别特别特别特别长的说明文字需要软切分处理"
    parts = split_speaker_sentences(long, soft_max_chars=40)
    assert len(parts) >= 2
    assert "".join(parts) == long.replace(" ", "")


def _tiny_wav(frames: int = 1100, rate: int = 22050) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


class RecordingTTS(TTSProvider):
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self.calls: list[str] = []
        self._n = 0

    async def speak(self, text: str) -> TTSResult | None:
        cleaned = text.strip()
        self.calls.append(cleaned)
        self._n += 1
        path = self.output_dir / f"rec_{self._n}.wav"
        path.write_bytes(_tiny_wav(frames=800 + 100 * self._n))
        await asyncio.sleep(0)
        return TTSResult(text=cleaned, provider="recording", audio_path=str(path), mime_type="audio/wav")

    async def stop(self) -> None:
        return None


def test_speak_plain_segmented_parallel_order_and_concat(tmp_path: Path) -> None:
    tts = RecordingTTS(tmp_path)
    text = "第一句。第二句。第三句。"
    res = asyncio.run(speak_plain_segmented(tts, text, output_dir=tmp_path, max_parallel=3))
    assert res is not None
    assert len(tts.calls) == 3
    assert tts.calls == ["第一句。", "第二句。", "第三句。"]
    assert len(res.segments) == 3
    assert res.concat_used is True
    assert res.audio_path and Path(res.audio_path).is_file()
    assert res.audio_path.endswith(".wav")
    sizes = [Path(s.audio_path).stat().st_size for s in res.segments if s.audio_path]
    assert Path(res.audio_path).stat().st_size >= max(sizes)


def test_speak_plain_segmented_single_sentence_one_call(tmp_path: Path) -> None:
    tts = RecordingTTS(tmp_path)
    res = asyncio.run(speak_plain_segmented(tts, "只有一句。", output_dir=tmp_path))
    assert res is not None
    assert tts.calls == ["只有一句。"]
    assert len(res.segments) == 1
    assert res.concat_used is False


def test_concat_wav_files_rejects_mismatch(tmp_path: Path) -> None:
    a = tmp_path / "a.wav"
    b = tmp_path / "b.wav"
    a.write_bytes(_tiny_wav(rate=22050))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 400)
    b.write_bytes(buf.getvalue())
    out = tmp_path / "out.wav"
    assert concat_wav_files([a, b], out) is False
    assert not out.exists()


def test_pipeline_uses_segmented_tts(tmp_path: Path) -> None:
    tts = RecordingTTS(tmp_path)
    gateway = MockOneBotClient(responder=lambda _text: "答句一。答句二。答句三。")
    pipeline = TurnBasedPipeline(
        pipeline_config=PipelineConfig(),
        onebot_config=OneBotConfig(),
        gateway=gateway,
        tts=tts,
    )

    async def _run():
        await gateway.start()
        try:
            return await pipeline.submit_text_turn("你好")
        finally:
            await gateway.stop()

    record = asyncio.run(_run())
    assert record is not None
    assert record.spoken is True
    assert len(tts.calls) == 3
    assert len(record.tts_segments) == 3
    assert record.tts_concat_used is True
    assert record.audio_path and Path(record.audio_path).is_file()


def test_wav_fallback_segmented_still_works(tmp_path: Path) -> None:
    tts = WavFallbackTTS(output_dir=tmp_path, play_audio=False)
    res = asyncio.run(speak_plain_segmented(tts, "叮。咚。", output_dir=tmp_path))
    assert res is not None
    assert len(res.segments) == 2
    assert res.audio_path and Path(res.audio_path).is_file()


def test_console_stub_skips_segmentation_one_shot(caplog: pytest.LogCaptureFixture) -> None:
    tts = ConsoleStubTTS(echo_stdout=False)
    text = "第一行\n第二行。第三句！"
    res = asyncio.run(speak_plain_segmented(tts, text))
    assert res is None
    assert tts.spoken_texts == [text]
    assert "falling back" not in caplog.text


def test_custom_none_provider_does_not_double_speak_on_fallback() -> None:
    class _SilentCustomStub(TTSProvider):
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def speak(self, text: str) -> None:
            self.calls.append(text)
            return None

        async def stop(self) -> None:
            return None

    tts = _SilentCustomStub()
    res = asyncio.run(speak_plain_segmented(tts, "第一句。第二句。"))
    assert res is None
    # Must NOT append full text a second time via redundant fallback
    assert tts.calls == ["第一句。", "第二句。"]


def test_partial_missing_audio_falls_back_to_one_shot(tmp_path: Path) -> None:
    class _FlakyTTS(TTSProvider):
        def __init__(self) -> None:
            self.calls: list[str] = []
            self._n = 0

        async def speak(self, text: str) -> TTSResult | None:
            self.calls.append(text)
            self._n += 1
            if text == "第二句。":
                return None
            path = tmp_path / f"flaky_{self._n}.wav"
            path.write_bytes(_tiny_wav(frames=600))
            return TTSResult(text=text, provider="flaky", audio_path=str(path), mime_type="audio/wav")

        async def stop(self) -> None:
            return None

    tts = _FlakyTTS()
    res = asyncio.run(speak_plain_segmented(tts, "第一句。第二句。第三句。", output_dir=tmp_path))
    assert res is not None
    assert res.fallback_used is True
    assert res.concat_used is False
    assert res.audio_path and Path(res.audio_path).is_file()
    assert tts.calls[-1] == "第一句。第二句。第三句。"


def test_concat_mismatch_falls_back_to_one_shot_instead_of_truncating(tmp_path: Path) -> None:
    class _MismatchRateTTS(TTSProvider):
        def __init__(self) -> None:
            self.calls: list[str] = []
            self._n = 0

        async def speak(self, text: str) -> TTSResult:
            self.calls.append(text)
            self._n += 1
            rate = 16000 if self._n == 2 else 22050
            path = tmp_path / f"mm_{self._n}.wav"
            path.write_bytes(_tiny_wav(frames=500, rate=rate))
            return TTSResult(text=text, provider="mm", audio_path=str(path), mime_type="audio/wav")

        async def stop(self) -> None:
            return None

    tts = _MismatchRateTTS()
    res = asyncio.run(speak_plain_segmented(tts, "第一句。第二句。", output_dir=tmp_path))
    assert res is not None
    assert res.concat_used is False
    assert res.fallback_used is True
    assert res.audio_path and Path(res.audio_path).is_file()
    # One-shot fallback was called with the full reply so second sentence is not dropped
    assert tts.calls == ["第一句。", "第二句。", "第一句。第二句。"]
    assert res.audio_path.endswith("mm_3.wav")


def test_identical_repeated_sentences_parallel_no_collision(tmp_path: Path) -> None:
    tts = WavFallbackTTS(output_dir=tmp_path, play_audio=False)
    res = asyncio.run(speak_plain_segmented(tts, "好的。好的。好的。", output_dir=tmp_path, max_parallel=3))
    assert res is not None
    assert len(res.segments) == 3
    assert res.concat_used is True
    assert res.audio_path and Path(res.audio_path).is_file()
    seg_paths = [s.audio_path for s in res.segments]
    assert len(set(seg_paths)) == 3


def test_provider_supports_segmented_wav_capabilities(tmp_path: Path) -> None:
    assert provider_supports_segmented_wav(ConsoleStubTTS(echo_stdout=False)) is False
    assert provider_supports_segmented_wav(LocalCommandTTS(["echo"])) is False
    assert provider_supports_segmented_wav(HttpTTSProvider(TTSConfig())) is False
    assert provider_supports_segmented_wav(EdgeTTSProvider(TTSConfig(output_dir=str(tmp_path)))) is False
    assert provider_supports_segmented_wav(WavFallbackTTS(output_dir=tmp_path, play_audio=False)) is True
    assert provider_supports_segmented_wav(WavFallbackTTS(output_dir=tmp_path, play_audio=True)) is False
    assert provider_supports_segmented_wav(SystemTTSProvider(TTSConfig(output_dir=str(tmp_path), play_audio=False))) is True
    assert provider_supports_segmented_wav(SystemTTSProvider(TTSConfig(output_dir=str(tmp_path), play_audio=True))) is False
    assert provider_supports_segmented_wav(MiMoTTSProvider(TTSConfig(output_dir=str(tmp_path), mimo_audio_format="wav"))) is True
    assert provider_supports_segmented_wav(MiMoTTSProvider(TTSConfig(output_dir=str(tmp_path), mimo_audio_format="mp3"))) is False
    wrapped = SegmentedTTSProvider(RecordingTTS(tmp_path), output_dir=tmp_path)
    assert provider_supports_segmented_wav(wrapped) is False


def test_runtime_chat_turn_exposes_segmented_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    runtime = PreviewRuntime(
        example_config_path=repo_root / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=repo_root / "plugins",
    )
    runtime.config = replace(
        runtime.config,
        onebot=replace(runtime.config.onebot, mode="mock"),
        tts=replace(
            runtime.config.tts,
            provider="wav_fallback",
            output_dir=str(tmp_path / "audio"),
            play_audio=False,
        ),
    )
    monkeypatch.setattr(
        "lx04_onebot.web.runtime.create_onebot_gateway",
        lambda _cfg: MockOneBotClient(responder=lambda _text: "第一句完成。第二句完成！第三句完成？"),
    )
    try:
        item = runtime.run_text_turn("测试多句", play_on_host_speaker=False)
        assert item["handled"] is True
        assert item["audio_url"] and item["audio_url"].startswith("/api/audio/tts_segcat_")
        assert item["tts_concat_used"] is True
        assert item["tts_seg_count"] == 3
        assert len(item["audio_segments"]) == 3
        assert item["tts_total_synth_ms"] >= 0
        assert item["tts_first_seg_ms"] >= 0
        assert item["audio_duration_ms"] > 0
    finally:
        runtime.close()
