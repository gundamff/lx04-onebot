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
    AppConfig,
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
from lx04_onebot.web import PreviewRuntime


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
    monkeypatch.setenv("LX04_REALTIME_API_KEY", "shared-environment-key")
    assert RealtimeVoiceConfig(provider="gemini_live").resolve_api_key(secrets_file=secrets_path) is None
    monkeypatch.delenv("LX04_REALTIME_API_KEY")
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
            voice="Puck",
        )
        backend = GeminiLiveRealtimeBackend(
            cfg,
            secrets_file=tmp_path / "missing.json",
            connect_fn=fake_connect,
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
        assert setup_msg["setup"]["model"] == "models/gemini-live-1"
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

        # Host stops playback locally; server VAD handles actual speech barge-in.
        await backend.interrupt()
        assert len(fake_ws.sent) == 2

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


def test_google_live_ignores_thoughts_and_discards_audio_in_interrupted_message() -> None:
    backend = GeminiLiveRealtimeBackend(RealtimeVoiceConfig(provider="gemini_live"))
    content = {
        "modelTurn": {"parts": [
            {"thought": True, "text": "private model output"},
            {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": "AQI="}},
        ]},
        "turnComplete": True,
    }
    assert [ev.kind for ev in backend.parse_server_message({"serverContent": content})] == [
        "assistant_audio", "turn_complete",
    ]
    assert [ev.kind for ev in backend.parse_server_message({"serverContent": {
        **content, "interrupted": True,
    }})] == ["interrupted", "turn_complete"]


def test_google_live_does_not_send_key_to_a_previous_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_realtime_envs(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "fake-google-key")
    connections: list[str] = []
    backend = GeminiLiveRealtimeBackend(RealtimeVoiceConfig(
        provider="gemini_live", endpoint_url=DEFAULT_DOUBAO_SEEDUPLEX_ENDPOINT,
    ), secrets_file=tmp_path / "missing.json", connect_fn=connections.append)
    with pytest.raises(RuntimeError, match="generativelanguage.googleapis.com") as rejected:
        asyncio.run(backend.open_session())
    assert not connections
    assert "fake-google-key" not in str(rejected.value)


def test_google_manual_interrupt_suppresses_audio_until_the_turn_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_realtime_envs(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "fake-google-key")
    ws = FakeWebSocket([json.dumps({"setupComplete": {}})])
    backend = GeminiLiveRealtimeBackend(RealtimeVoiceConfig(provider="gemini_live"), connect_fn=lambda _: ws)

    def audio(data: str) -> str:
        return json.dumps({"serverContent": {"modelTurn": {"parts": [
            {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": data}},
        ]}}})

    async def run() -> None:
        await backend.open_session()
        try:
            events = backend.receive_events()
            await anext(events)  # session_ready
            ws.push_incoming(audio("AQI="))
            assert (await asyncio.wait_for(anext(events), timeout=1)).kind == "assistant_audio"
            await backend.interrupt()
            ws.push_incoming(audio("AwQ="))  # late audio from the manually stopped turn
            ws.push_incoming(json.dumps({"serverContent": {"turnComplete": True}}))
            ws.push_incoming(audio("BQY="))
            assert (await asyncio.wait_for(anext(events), timeout=1)).kind == "turn_complete"
            next_turn = await asyncio.wait_for(anext(events), timeout=1)
            assert next_turn.audio is not None and next_turn.audio.data == b"\x05\x06"
        finally:
            await backend.close_session()

    asyncio.run(run())


def test_switch_to_google_live_uses_host_secrets_and_speaker_relay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_realtime_envs(monkeypatch)
    config_path = tmp_path / "config.local.toml"
    secrets_path = tmp_path / "host-secrets.json"
    save_config_toml(AppConfig(realtime=RealtimeVoiceConfig(
        provider="doubao_seeduplex", endpoint_url=DEFAULT_DOUBAO_SEEDUPLEX_ENDPOINT,
        model="doubao-test-model", voice="doubao-test-voice", api_key_env="CUSTOM_RT_KEY",
    )), config_path)
    secrets_path.write_text(json.dumps({
        "realtime_api_key": "fake-legacy-doubao-key",
    }), encoding="utf-8")
    monkeypatch.setenv("CUSTOM_RT_KEY", "fake-custom-doubao-key")
    runtime = PreviewRuntime(local_config_path=config_path, secrets_path=secrets_path)
    monkeypatch.setattr(runtime, "_schedule_device_config_sync", lambda _: None)
    fake_ws = FakeWebSocket([json.dumps({"setupComplete": {}})])
    connections: list[str] = []

    async def connect(_self: Any, url: str) -> FakeWebSocket:
        connections.append(url)
        return fake_ws

    monkeypatch.setattr(GeminiLiveRealtimeBackend, "_connect_ws", connect)
    try:
        result = runtime.update_basic_settings({
            "axes": {"dialogue": "realtime", "backend": "realtime_adapter", "wake": "native_xiaoai"},
            "realtime": {"provider": "gemini_live"},
        })
        rt_cfg = result["settings"]["realtime"]
        assert not rt_cfg["has_api_key"]
        assert not runtime.test_connection()["ok"]
        assert [rt_cfg[k] for k in ("endpoint_url", "model", "voice")] == ["", "", "default"]
        assert result["settings"]["conversation"]["mode"] == "realtime_voice"
        saved = runtime.update_basic_settings({"realtime": {"api_key": "fake-google-host-key"}})
        assert saved["settings"]["realtime"]["has_api_key"]
        assert "fake-google-host-key" not in json.dumps(saved)
        assert "fake-google-host-key" not in config_path.read_text(encoding="utf-8")
        assert json.loads(secrets_path.read_text(encoding="utf-8")) == {
            "gemini_live_api_key": "fake-google-host-key",
            "realtime_api_key": "fake-legacy-doubao-key",
        }
        bootstrap = runtime.build_device_sync_config()["realtime"]
        assert "api_key" not in bootstrap
        state = runtime.start_realtime_host_session(device_handoff=True, service_origin="http://127.0.0.1:8875")
        assert state["provider"] == "gemini_live"
        assert state["playback_sink"] == "speaker_stream"
        assert connections == [f"{DEFAULT_GEMINI_LIVE_ENDPOINT}?key=fake-google-host-key"]
        assert runtime.test_connection()["has_api_key"]
        runtime.stop_realtime_host_session()
        assert fake_ws.closed

        # A settings POST must not persist a pasted credential in a publicly returned URL.
        for bad_url in ("http://example.test/live", f"{DEFAULT_GEMINI_LIVE_ENDPOINT}?key=fake-pasted-secret"):
            with pytest.raises(ConfigError) as rejected:
                runtime.update_basic_settings({"realtime": {"endpoint_url": bad_url}})
            assert "fake-pasted-secret" not in str(rejected.value)
        assert "fake-pasted-secret" not in config_path.read_text(encoding="utf-8")
        assert "fake-pasted-secret" not in json.dumps(runtime.get_basic_settings_payload())
        runtime.config = load_config(config_path)
        back = runtime.update_basic_settings({"realtime": {"provider": "doubao_seeduplex"}})["settings"]["realtime"]
        assert back["endpoint_url"] == DEFAULT_DOUBAO_SEEDUPLEX_ENDPOINT
        assert back["model"] == "doubao-test-model"
        assert back["voice"] == "doubao-test-voice"
        assert back["api_key_env"] == "CUSTOM_RT_KEY"
    finally:
        runtime.close()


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

        # User audio is PCM append. Official ASR text is not a conversation.item.create.
        assert not hasattr(backend, "submit_user_text")
        await backend.set_input_audio_muted(True)
        await backend.set_input_audio_muted(False)
        assert json.loads(fake_ws.sent[3])["type"] == "input_audio_mute.commit"
        assert json.loads(fake_ws.sent[4])["type"] == "input_audio_unmute.commit"
        assert all("conversation.item.create" not in msg for msg in fake_ws.sent)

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
