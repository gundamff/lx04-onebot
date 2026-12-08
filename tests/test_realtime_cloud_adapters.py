"""Offline tests for Mode 3 cloud realtime adapters (gemini_live, doubao_seeduplex) and secret resolution."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import (
    ConfigError,
    RealtimeVoiceConfig,
    load_config,
    resolve_provider_api_key,
    save_config_toml,
)
from lx04_onebot.realtime import (
    DoubaoSeeduplexRealtimeBackend,
    GeminiLiveRealtimeBackend,
    LocalLoopbackRealtimeBackend,
    RealtimeAudioChunk,
    RealtimeVoiceBackendStub,
    create_realtime_backend,
)
from lx04_onebot.realtime.doubao_seeduplex import (
    DEFAULT_DOUBAO_SEEDUPLEX_ENDPOINT,
    DEFAULT_DOUBAO_SEEDUPLEX_MODEL,
    DEFAULT_DOUBAO_SEEDUPLEX_VOICE,
)
from lx04_onebot.realtime.gemini_live import (
    DEFAULT_GEMINI_LIVE_ENDPOINT,
    DEFAULT_GEMINI_LIVE_MODEL,
)


class FakeWebSocket:
    """In-memory async WebSocket stand-in for offline protocol unit tests."""

    def __init__(self, incoming: list[str | bytes] | None = None, *, close_ack: bool = False) -> None:
        self.sent: list[str] = []
        self.closed = False
        self._close_ack = close_ack
        self._incoming: asyncio.Queue[str | bytes | None] = asyncio.Queue()
        for item in incoming or []:
            self._incoming.put_nowait(item)

    def push_incoming(self, frame: str | bytes | None) -> None:
        self._incoming.put_nowait(frame)

    async def send(self, data: str) -> None:
        self.sent.append(data)
        if self._close_ack:
            try:
                parsed = json.loads(data)
            except json.JSONDecodeError:
                parsed = {}
            if isinstance(parsed, dict) and parsed.get("type") == "session.close":
                await self._incoming.put(json.dumps({"type": "session.closed"}))

    async def recv(self) -> str | bytes:
        item = await self._incoming.get()
        if item is None:
            raise StopAsyncIteration("fake ws closed")
        return item

    async def close(self) -> None:
        self.closed = True
        self._incoming.put_nowait(None)


def _clear_realtime_envs(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "LX04_REALTIME_API_KEY",
        "LX04_GEMINI_LIVE_API_KEY",
        "GEMINI_API_KEY",
        "LX04_DOUBAO_SEEDUPLEX_API_KEY",
        "VOLCENGINE_API_KEY",
        "LX04_DOUBAO_APP_ID",
        "VOLCENGINE_APP_ID",
        "LX04_DOUBAO_ACCESS_KEY",
        "VOLCENGINE_ACCESS_KEY",
        "LX04_DOUBAO_RESOURCE_ID",
        "VOLCENGINE_RESOURCE_ID",
        "CUSTOM_RT_KEY",
    ):
        monkeypatch.delenv(var, raising=False)


def test_factory_returns_real_adapters_for_gemini_and_doubao_and_stubs_for_others() -> None:
    assert isinstance(
        create_realtime_backend(RealtimeVoiceConfig(provider="gemini_live")),
        GeminiLiveRealtimeBackend,
    )
    assert isinstance(
        create_realtime_backend(RealtimeVoiceConfig(provider="doubao_seeduplex")),
        DoubaoSeeduplexRealtimeBackend,
    )
    assert isinstance(
        create_realtime_backend(RealtimeVoiceConfig(provider="local_loopback")),
        LocalLoopbackRealtimeBackend,
    )
    assert isinstance(
        create_realtime_backend(RealtimeVoiceConfig(provider="openai_realtime")),
        RealtimeVoiceBackendStub,
    )
    assert isinstance(
        create_realtime_backend(RealtimeVoiceConfig(provider="hermes")),
        RealtimeVoiceBackendStub,
    )


def test_provider_secret_resolution_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_realtime_envs(monkeypatch)
    secrets_path = tmp_path / "secrets.local.json"
    secrets_path.write_text(
        json.dumps(
            {
                "realtime_api_key": "legacy-shared-key",
                "gemini_live_api_key": "local-gemini-key",
                "volcengine_api_key": "local-volc-key",
                "doubao_seeduplex_api_key": "local-doubao-key",
            }
        ),
        encoding="utf-8",
    )

    # 1. Local provider-specific keys take precedence over legacy realtime_api_key
    assert (
        RealtimeVoiceConfig(provider="gemini_live").resolve_api_key(secrets_file=secrets_path)
        == "local-gemini-key"
    )
    assert (
        RealtimeVoiceConfig(provider="doubao_seeduplex").resolve_api_key(secrets_file=secrets_path)
        == "local-doubao-key"
    )
    assert (
        RealtimeVoiceConfig(provider="openai_realtime").resolve_api_key(secrets_file=secrets_path)
        == "legacy-shared-key"
    )

    # 2. Doubao falls back from doubao_seeduplex_api_key -> volcengine_api_key -> realtime_api_key
    secrets_path.write_text(
        json.dumps({"realtime_api_key": "legacy-shared-key", "volcengine_api_key": "local-volc-key"}),
        encoding="utf-8",
    )
    assert (
        RealtimeVoiceConfig(provider="doubao_seeduplex").resolve_api_key(secrets_file=secrets_path)
        == "local-volc-key"
    )
    secrets_path.write_text(json.dumps({"realtime_api_key": "legacy-shared-key"}), encoding="utf-8")
    assert (
        RealtimeVoiceConfig(provider="gemini_live").resolve_api_key(secrets_file=secrets_path)
        == "legacy-shared-key"
    )
    assert (
        RealtimeVoiceConfig(provider="doubao_seeduplex").resolve_api_key(secrets_file=secrets_path)
        == "legacy-shared-key"
    )

    # 3. Provider-specific env vars beat local secrets (and LX04_* beats generic vendor env)
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-generic")
    assert (
        resolve_provider_api_key("gemini_live", api_key_env="LX04_REALTIME_API_KEY", secrets_file=secrets_path)
        == "env-gemini-generic"
    )
    monkeypatch.setenv("LX04_GEMINI_LIVE_API_KEY", "env-gemini-lx04")
    assert (
        resolve_provider_api_key("gemini_live", api_key_env="LX04_REALTIME_API_KEY", secrets_file=secrets_path)
        == "env-gemini-lx04"
    )

    monkeypatch.setenv("VOLCENGINE_API_KEY", "env-volc-generic")
    assert (
        resolve_provider_api_key("doubao_seeduplex", api_key_env="LX04_REALTIME_API_KEY", secrets_file=secrets_path)
        == "env-volc-generic"
    )
    monkeypatch.setenv("LX04_DOUBAO_SEEDUPLEX_API_KEY", "env-doubao-lx04")
    assert (
        resolve_provider_api_key("doubao_seeduplex", api_key_env="LX04_REALTIME_API_KEY", secrets_file=secrets_path)
        == "env-doubao-lx04"
    )

    # 4. Explicit api_key_env override wins over everything
    monkeypatch.setenv("CUSTOM_RT_KEY", "env-explicit-override")
    assert (
        RealtimeVoiceConfig(provider="gemini_live", api_key_env="CUSTOM_RT_KEY").resolve_api_key(
            secrets_file=secrets_path
        )
        == "env-explicit-override"
    )
    assert (
        RealtimeVoiceConfig(provider="doubao_seeduplex", api_key_env="CUSTOM_RT_KEY").resolve_api_key(
            secrets_file=secrets_path
        )
        == "env-explicit-override"
    )


def test_describe_reports_implemented_and_key_status_without_leaking_secrets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_realtime_envs(monkeypatch)
    missing_secrets = tmp_path / "missing.json"
    fake_secret = "super-secret-value-never-log"

    async def _run() -> None:
        g_cfg = RealtimeVoiceConfig(
            provider="gemini_live",
            endpoint_url="loopback://local",
        )
        g = GeminiLiveRealtimeBackend(g_cfg, secrets_file=missing_secrets)
        info_no_key = await g.describe()
        assert info_no_key.implemented is True
        assert info_no_key.connected is False
        assert info_no_key.has_api_key is False
        assert info_no_key.endpoint_url == DEFAULT_GEMINI_LIVE_ENDPOINT

        monkeypatch.setenv("LX04_GEMINI_LIVE_API_KEY", fake_secret)
        info_with_key = await g.describe()
        assert info_with_key.has_api_key is True
        assert fake_secret not in info_with_key.endpoint_url
        assert fake_secret not in info_with_key.detail

        d_cfg = RealtimeVoiceConfig(
            provider="doubao_seeduplex",
            endpoint_url="wss://<REALTIME_BACKEND_HOST>/v1/realtime",
        )
        d = DoubaoSeeduplexRealtimeBackend(d_cfg, secrets_file=missing_secrets)
        d_no_key = await d.describe()
        assert d_no_key.implemented is True
        assert d_no_key.connected is False
        assert d_no_key.has_api_key is False
        assert d_no_key.endpoint_url == DEFAULT_DOUBAO_SEEDUPLEX_ENDPOINT

        monkeypatch.setenv("VOLCENGINE_API_KEY", fake_secret)
        d_with_key = await d.describe()
        assert d_with_key.has_api_key is True
        assert fake_secret not in d_with_key.endpoint_url
        assert fake_secret not in d_with_key.detail

    asyncio.run(_run())


def test_gemini_live_protocol_open_stream_interrupt_receive_and_close(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_realtime_envs(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key-123")

    pcm_out = b"\x01\x02\x03\x04" * 16
    fake_ws = FakeWebSocket(
        incoming=[
            # Gemini Live commonly sends JSON over binary frames too
            json.dumps({"setupComplete": {}}).encode("utf-8"),
            json.dumps({"serverContent": {"inputTranscription": {"text": "今天天气怎么样", "finished": True}}}),
            json.dumps(
                {
                    "serverContent": {
                        "outputTranscription": {"text": "今天晴转多云。"},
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
    captured_urls: list[str] = []

    async def fake_connect(url: str) -> FakeWebSocket:
        captured_urls.append(url)
        return fake_ws

    async def _run() -> None:
        cfg = RealtimeVoiceConfig(
            provider="gemini_live",
            endpoint_url="loopback://local",
            model="gemini-2.5-flash-native-audio-preview-12-2025",
            voice="Puck",
        )
        backend = GeminiLiveRealtimeBackend(
            cfg,
            secrets_file=tmp_path / "missing.json",
            connect_fn=fake_connect,
            enable_fallback=False,
        )

        # Safe no-op before open
        await backend.interrupt()
        await backend.close_session()

        await backend.open_session()
        assert len(captured_urls) == 1
        assert "key=fake-gemini-key-123" in captured_urls[0]

        info = await backend.describe()
        assert info.connected is True
        assert "fake-gemini-key-123" not in info.endpoint_url

        # Verify setup frame
        setup_msg = json.loads(fake_ws.sent[0])
        assert setup_msg["setup"]["model"] == DEFAULT_GEMINI_LIVE_MODEL
        assert setup_msg["setup"]["generationConfig"]["responseModalities"] == ["AUDIO"]
        assert (
            setup_msg["setup"]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"]
            == "Puck"
        )

        # Verify send_audio encodes PCM16 base64
        mic_bytes = b"\x10\x20" * 320
        await backend.send_audio(RealtimeAudioChunk(data=mic_bytes, sample_rate_hz=16000))
        audio_msg = json.loads(fake_ws.sent[1])
        assert audio_msg["realtimeInput"]["audio"]["mimeType"] == "audio/pcm;rate=16000"
        assert base64.b64decode(audio_msg["realtimeInput"]["audio"]["data"]) == mic_bytes

        # Verify interrupt sends clientContent turnComplete
        await backend.interrupt()
        interrupt_msg = json.loads(fake_ws.sent[2])
        assert interrupt_msg == {"clientContent": {"turnComplete": True}}

        # Collect mapped server events
        collected = []
        async for ev in backend.receive_events():
            collected.append(ev)
            if ev.kind == "interrupted":
                break

        kinds = [e.kind for e in collected]
        assert kinds == ["session_ready", "user_transcript", "assistant_text", "assistant_audio", "interrupted"]
        assert collected[1].text == "今天天气怎么样"
        assert collected[2].text == "今天晴转多云。"
        assert collected[3].audio is not None
        assert collected[3].audio.data == pcm_out
        assert collected[3].audio.sample_rate_hz == 24000
        assert collected[3].metadata["sample_rate_hz"] == 24000

        # Close is idempotent and cleans up
        await backend.close_session()
        await backend.close_session()
        assert fake_ws.closed is True
        assert (await backend.describe()).connected is False

    asyncio.run(_run())


def test_doubao_seeduplex_protocol_open_stream_interrupt_receive_and_close(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_realtime_envs(monkeypatch)
    monkeypatch.setenv("LX04_DOUBAO_SEEDUPLEX_API_KEY", "fake-doubao-key-456")

    pcm_out = b"\xaa\xbb\xcc\xdd" * 20
    fake_ws = FakeWebSocket(
        incoming=[
            json.dumps({"type": "session.created", "session": {"id": "sess-999"}}),
            json.dumps(
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": "帮我定个闹钟",
                }
            ),
            json.dumps({"type": "response.output_audio_transcript.delta", "delta": "好的，几点？"}),
            json.dumps(
                {
                    "type": "response.output_audio.delta",
                    "delta": base64.b64encode(pcm_out).decode("ascii"),
                }
            ),
            json.dumps({"type": "response.cancelled"}),
        ],
        close_ack=True,
    )
    captured_calls: list[tuple[str, dict[str, str]]] = []

    async def fake_connect(url: str, *, additional_headers: dict[str, str]) -> FakeWebSocket:
        captured_calls.append((url, dict(additional_headers)))
        return fake_ws

    async def _run() -> None:
        cfg = RealtimeVoiceConfig(
            provider="doubao_seeduplex",
            endpoint_url="loopback://local",
            voice="default",
        )
        backend = DoubaoSeeduplexRealtimeBackend(
            cfg,
            secrets_file=tmp_path / "missing.json",
            connect_fn=fake_connect,
        )

        # Safe no-op before open
        await backend.interrupt()
        await backend.close_session()

        await backend.open_session()
        assert len(captured_calls) == 1
        url, headers = captured_calls[0]
        assert url == DEFAULT_DOUBAO_SEEDUPLEX_ENDPOINT
        assert headers["X-Api-Key"] == "fake-doubao-key-456"
        assert "X-Api-Connect-Id" in headers
        # Legacy headers are NOT invented when not configured
        assert "X-Api-App-ID" not in headers
        assert "X-Api-Access-Key" not in headers

        # Verify session.create payload shape
        create_msg = json.loads(fake_ws.sent[0])
        assert create_msg["type"] == "session.create"
        assert create_msg["session"]["model"] == DEFAULT_DOUBAO_SEEDUPLEX_MODEL
        assert create_msg["session"]["audio"]["input"]["format"] == {"type": "pcm", "rate": 16000}
        assert create_msg["session"]["audio"]["output"]["format"] == {"type": "pcm_s16le", "rate": 24000}
        assert create_msg["session"]["audio"]["output"]["voice"] == DEFAULT_DOUBAO_SEEDUPLEX_VOICE

        # Verify send_audio sends input_audio_buffer.append with base64 audio
        mic_bytes = b"\x05\x06" * 320
        await backend.send_audio(RealtimeAudioChunk(data=mic_bytes, sample_rate_hz=16000))
        audio_msg = json.loads(fake_ws.sent[1])
        assert audio_msg["type"] == "input_audio_buffer.append"
        assert base64.b64decode(audio_msg["audio"]) == mic_bytes

        # Verify interrupt sends response.cancel
        await backend.interrupt()
        cancel_msg = json.loads(fake_ws.sent[2])
        assert cancel_msg == {"type": "response.cancel"}

        # Official ASR text is a user conversation item. speech_text_buffer.commit
        # would speak the user's words back instead of answering them.
        await backend.submit_user_text("你喜欢吃什么")
        text_msg = json.loads(fake_ws.sent[3])
        assert text_msg["type"] == "conversation.item.create"
        assert text_msg["items"][0]["role"] == "user"
        assert text_msg["items"][0]["content"] == [{"type": "input_text", "text": "你喜欢吃什么"}]
        assert "speech_text_buffer" not in fake_ws.sent[3]

        await backend.set_input_audio_muted(True)
        await backend.set_input_audio_muted(False)
        assert json.loads(fake_ws.sent[4])["type"] == "input_audio_mute.commit"
        assert json.loads(fake_ws.sent[5])["type"] == "input_audio_unmute.commit"

        # Collect mapped server events
        collected = []
        async for ev in backend.receive_events():
            collected.append(ev)
            if ev.kind == "interrupted":
                break

        kinds = [e.kind for e in collected]
        assert kinds == ["session_ready", "user_transcript", "assistant_text", "assistant_audio", "interrupted"]
        assert backend.session_id == "sess-999"
        assert collected[1].text == "帮我定个闹钟"
        assert collected[2].text == "好的，几点？"
        assert collected[3].audio is not None
        assert collected[3].audio.data == pcm_out
        assert collected[3].audio.sample_rate_hz == 24000
        assert collected[3].metadata["sample_rate_hz"] == 24000

        # Close sends session.close, receives ack, closes WS, and is idempotent
        await backend.close_session()
        await backend.close_session()
        close_msgs = [json.loads(m) for m in fake_ws.sent if json.loads(m).get("type") == "session.close"]
        assert len(close_msgs) == 1
        assert fake_ws.closed is True
        assert (await backend.describe()).connected is False

    asyncio.run(_run())


def test_missing_api_key_and_redacted_errors_and_missing_websockets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_realtime_envs(monkeypatch)
    missing_secrets = tmp_path / "missing.json"

    async def _run() -> None:
        g = GeminiLiveRealtimeBackend(RealtimeVoiceConfig(provider="gemini_live"), secrets_file=missing_secrets)
        with pytest.raises(ConfigError, match="LX04_GEMINI_LIVE_API_KEY"):
            await g.open_session()

        d = DoubaoSeeduplexRealtimeBackend(
            RealtimeVoiceConfig(provider="doubao_seeduplex"), secrets_file=missing_secrets
        )
        with pytest.raises(ConfigError, match="LX04_DOUBAO_SEEDUPLEX_API_KEY"):
            await d.open_session()

        # Error messages must redact secret keys
        secret_val = "AIzaSySecretTokenValueForTest"
        monkeypatch.setenv("GEMINI_API_KEY", secret_val)

        async def failing_gemini_connect(url: str) -> Any:
            raise OSError(f"Handshake failed for {url}")

        g_err = GeminiLiveRealtimeBackend(
            RealtimeVoiceConfig(provider="gemini_live"),
            secrets_file=missing_secrets,
            connect_fn=failing_gemini_connect,
            enable_fallback=False,
        )
        with pytest.raises(RuntimeError) as exc_info:
            await g_err.open_session()
        assert secret_val not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)

        # Doubao 401/403 hints missing legacy fields without leaking key
        doubao_secret = "volc-secret-token-789"
        monkeypatch.setenv("VOLCENGINE_API_KEY", doubao_secret)

        async def failing_doubao_connect(url: str, *, additional_headers: dict[str, str]) -> Any:
            raise OSError(f"HTTP 401 Unauthorized X-Api-Key={additional_headers['X-Api-Key']}")

        d_err = DoubaoSeeduplexRealtimeBackend(
            RealtimeVoiceConfig(provider="doubao_seeduplex"),
            secrets_file=missing_secrets,
            connect_fn=failing_doubao_connect,
        )
        with pytest.raises(RuntimeError) as d_exc:
            await d_err.open_session()
        msg = str(d_exc.value)
        assert doubao_secret not in msg
        assert "X-Api-App-ID" in msg
        assert "X-Api-Access-Key" in msg

        # Missing websockets package raises clear RuntimeError mentioning lx04-onebot[ws]
        monkeypatch.setitem(sys.modules, "websockets", None)  # type: ignore[arg-type]
        g_no_ws = GeminiLiveRealtimeBackend(
            RealtimeVoiceConfig(provider="gemini_live"),
            secrets_file=missing_secrets,
            enable_fallback=False,
        )
        with pytest.raises(RuntimeError, match=r"lx04-onebot\[ws\]"):
            await g_no_ws.open_session()

        d_no_ws = DoubaoSeeduplexRealtimeBackend(
            RealtimeVoiceConfig(provider="doubao_seeduplex"),
            secrets_file=missing_secrets,
        )
        with pytest.raises(RuntimeError, match=r"lx04-onebot\[ws\]"):
            await d_no_ws.open_session()

    asyncio.run(_run())


def test_realtime_model_config_roundtrip(tmp_path: Path) -> None:
    cfg_path = tmp_path / "rt.toml"
    cfg_path.write_text(
        '\n'.join(
            [
                "[realtime]",
                'provider = "gemini_live"',
                'model = "gemini-2.5-flash-native-audio-preview-12-2025"',
                'voice = "Puck"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    loaded = load_config(cfg_path)
    assert loaded.realtime.provider == "gemini_live"
    assert loaded.realtime.model == "gemini-2.5-flash-native-audio-preview-12-2025"
    assert loaded.realtime.voice == "Puck"

    saved = save_config_toml(loaded, tmp_path / "rt_saved.toml")
    reloaded = load_config(saved)
    assert reloaded == loaded
