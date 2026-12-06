"""Unit tests for Xiaomi MiMo TTS provider (mocked HTTP; no real API key required)."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import wave
from pathlib import Path
from unittest.mock import patch

import pytest

from lx04_onebot.config import TTSConfig
from lx04_onebot.tts import AutoTTSProvider, create_tts_provider
from lx04_onebot.tts.mimo_tts import MiMoTTSProvider


def _tiny_wav_bytes(frames: int = 2205, rate: int = 22050) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


def _fake_mimo_response(audio: bytes) -> bytes:
    payload = {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": "mimo-v2.5-tts",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "audio": {
                        "id": "aud-1",
                        "data": base64.b64encode(audio).decode("ascii"),
                        "expires_at": None,
                        "transcript": None,
                    },
                },
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    return json.dumps(payload).encode("utf-8")


def test_create_tts_provider_mimo() -> None:
    cfg = TTSConfig(provider="mimo_tts", output_dir="audio_cache", play_audio=False)
    provider = create_tts_provider(cfg)
    # without key, factory falls back to Auto — force key present via monkeypatch in other tests
    assert provider is not None


def test_mimo_tts_writes_wav_from_mocked_response(tmp_path: Path) -> None:
    audio = _tiny_wav_bytes()
    raw = _fake_mimo_response(audio)
    cfg = TTSConfig(
        provider="mimo_tts",
        output_dir=str(tmp_path),
        play_audio=False,
        mimo_voice="茉莉",
        mimo_model="mimo-v2.5-tts",
    )

    class _Resp:
        status = 200
        def read(self) -> bytes:
            return raw
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    with patch.object(TTSConfig, "resolve_mimo_api_key", return_value="sk-test-not-real"):
        with patch("urllib.request.urlopen", return_value=_Resp()):
            tts = MiMoTTSProvider(cfg)
            result = asyncio.run(tts.speak("米摩测试播报"))

    assert result is not None
    assert result.provider == "mimo_tts"
    assert result.mime_type == "audio/wav"
    assert result.played_locally is False
    assert result.fallback_used is False
    assert result.audio_path is not None
    path = Path(result.audio_path)
    assert path.is_file()
    assert path.read_bytes() == audio
    assert "限时免费" in result.detail


def test_mimo_tts_requires_api_key(tmp_path: Path) -> None:
    cfg = TTSConfig(provider="mimo_tts", output_dir=str(tmp_path), play_audio=False)
    with patch.object(TTSConfig, "resolve_mimo_api_key", return_value=None):
        tts = MiMoTTSProvider(cfg)
        with pytest.raises(RuntimeError, match="API key"):
            asyncio.run(tts.speak("没有密钥应失败"))


def test_auto_tts_prefers_mimo_when_key_present(tmp_path: Path) -> None:
    cfg = TTSConfig(provider="auto", output_dir=str(tmp_path), play_audio=False)
    audio = _tiny_wav_bytes()
    raw = _fake_mimo_response(audio)

    class _Resp:
        status = 200
        def read(self) -> bytes:
            return raw
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    with patch.object(TTSConfig, "resolve_mimo_api_key", return_value="sk-test-not-real"):
        with patch("urllib.request.urlopen", return_value=_Resp()):
            tts = AutoTTSProvider(cfg)
            result = asyncio.run(tts.speak("自动优先米摩"))

    assert result is not None
    assert result.provider == "mimo_tts"
    assert Path(result.audio_path).is_file()


def test_create_mimo_with_key_returns_mimo_provider() -> None:
    cfg = TTSConfig(provider="mimo_tts", output_dir="audio_cache", play_audio=False)
    with patch.object(TTSConfig, "resolve_mimo_api_key", return_value="sk-test-not-real"):
        provider = create_tts_provider(cfg)
    assert isinstance(provider, MiMoTTSProvider)


def test_tts_config_mimo_fields() -> None:
    cfg = TTSConfig(provider="mimo_tts", mimo_voice="冰糖")
    assert cfg.mimo_voice == "冰糖"
    assert cfg.mimo_model == "mimo-v2.5-tts"
    assert callable(cfg.resolve_mimo_api_key)
