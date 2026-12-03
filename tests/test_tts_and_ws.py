"""Tests for real RFC 6455 OneBot WebSocket modes (local echo & forward WS) and real WAV TTS."""

from __future__ import annotations

import asyncio
import json
import wave
from pathlib import Path

from lx04_onebot.config import OneBotConfig, TTSConfig
from lx04_onebot.models import AsrTranscript
from lx04_onebot.onebot import (
    LocalEchoOneBotGateway,
    OneBotForwardWSServer,
    connect_stdlib_ws,
)
from lx04_onebot.tts import AutoTTSProvider, WavFallbackTTS


def test_local_echo_onebot_ws_real_roundtrip() -> None:
    async def _run() -> None:
        cfg = OneBotConfig(mode="local_echo_ws", self_id=100000001, user_id=200000001)
        gateway = LocalEchoOneBotGateway(cfg)
        await gateway.start()
        try:
            assert gateway.is_connected is True
            reply = await gateway.ask(
                AsrTranscript(text="你好，测试标准 OneBot", device_id="lx04-desk-01"),
                timeout_seconds=5.0,
            )
            assert "OneBot" in reply.text
            assert reply.source == "onebot-local-echo-ws"
        finally:
            await gateway.stop()

    asyncio.run(_run())


def test_forward_ws_server_roundtrip_with_stdlib_client() -> None:
    async def _run() -> None:
        cfg = OneBotConfig(
            mode="forward_ws",
            forward_ws_host="127.0.0.1",
            forward_ws_port=0,
            self_id=100000002,
            user_id=200000002,
        )
        server = OneBotForwardWSServer(cfg)
        await server.start()
        try:
            url = f"ws://127.0.0.1:{server.bound_port}/"
            client = await connect_stdlib_ws(url)

            # Receive initial lifecycle connect event
            lifecycle = json.loads(await client.recv())
            assert lifecycle["post_type"] == "meta_event"
            assert lifecycle["meta_event_type"] == "lifecycle"

            async def _bot_side() -> None:
                msg_evt = json.loads(await client.recv())
                assert msg_evt["post_type"] == "message"
                assert msg_evt["raw_message"] == "正向测试"
                await client.send(
                    json.dumps(
                        {
                            "action": "send_private_msg",
                            "params": {
                                "user_id": msg_evt["user_id"],
                                "message": [{"type": "text", "data": {"text": "正向 WS 收到：正向测试"}}],
                            },
                            "echo": "fwd-1",
                        },
                        ensure_ascii=False,
                    )
                )
                ack = json.loads(await client.recv())
                assert ack["status"] == "ok"
                assert ack["echo"] == "fwd-1"

            bot_task = asyncio.create_task(_bot_side())
            reply = await server.ask(
                AsrTranscript(text="正向测试", device_id="lx04-desk-01"),
                timeout_seconds=5.0,
            )
            await bot_task
            assert reply.text == "正向 WS 收到：正向测试"
            assert reply.source == "onebot-forward-ws"
            await client.close()
        finally:
            await server.stop()

    asyncio.run(_run())


def test_wav_fallback_tts_writes_valid_playable_wav(tmp_path: Path) -> None:
    async def _run() -> None:
        tts = WavFallbackTTS(output_dir=tmp_path, volume=80, play_audio=False)
        result = await tts.speak("测试无引擎兜底音频文件写入")
        assert result is not None
        assert result.fallback_used is True
        assert result.audio_path is not None
        wav_file = Path(result.audio_path)
        assert wav_file.is_file()
        assert wav_file.stat().st_size > 1000
        with wave.open(str(wav_file), "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getframerate() == 22050
            assert wf.getnframes() > 0

    asyncio.run(_run())


def test_auto_tts_synthesizes_real_audio_file_to_disk(tmp_path: Path) -> None:
    async def _run() -> None:
        cfg = TTSConfig(
            provider="auto",
            output_dir=str(tmp_path),
            play_audio=False,
            save_audio=True,
        )
        tts = AutoTTSProvider(cfg)
        result = await tts.speak("你好，这是真实语音文件合成测试。")
        assert result is not None
        assert result.audio_path is not None
        audio_file = Path(result.audio_path)
        assert audio_file.is_file()
        assert audio_file.stat().st_size > 1000
        if audio_file.suffix.lower() == ".wav":
            with wave.open(str(audio_file), "rb") as wf:
                assert wf.getnframes() > 0

    asyncio.run(_run())
