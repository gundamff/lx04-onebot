"""Tests for T-35: agent-controlled turn_complete / hangup protocol and morning-log hardening."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import OneBotConfig
from lx04_onebot.models import AsrTranscript
from lx04_onebot.onebot.forward_ws import OneBotForwardWSServer
from lx04_onebot.onebot.protocol import (
    LX04_TURN_COMPLETE_MARKER,
    LX04_TURN_INTERMEDIATE_MARKER,
    parse_turn_control,
    strip_lx04_control_markers,
)
from lx04_onebot.onebot.reverse_ws import OneBotReverseWSClient
from lx04_onebot.onebot.stdlib_ws import connect_stdlib_ws
from lx04_onebot.text import markdown_to_speaker_plain

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge  # noqa: E402
import lx04_audio_mute  # noqa: E402


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["adb"], returncode=returncode, stdout=stdout, stderr=stderr)


def _reset_bridge_state() -> None:
    device_wake_bridge._cancel_hangup_timer()
    device_wake_bridge._cancel_reassert_timer()
    device_wake_bridge._cancel_post_tts_unmute_timer()
    device_wake_bridge._cancel_wake_ack_mute_timer()
    device_wake_bridge._cancel_no_asr_timer()
    device_wake_bridge._cancel_warm_timer()
    device_wake_bridge.clear_official_alarm_state()
    device_wake_bridge._set_phonebox_current_page(None)
    device_wake_bridge._in_call = False
    device_wake_bridge._device_speech_active = False
    device_wake_bridge._turn_complete = True
    device_wake_bridge._last_won = 0.0
    device_wake_bridge._last_hangup_at = 0.0
    device_wake_bridge._last_text = ""
    device_wake_bridge._last_at = 0.0
    device_wake_bridge._last_text_epoch = -1
    device_wake_bridge._last_turn_reply_started_epoch = -1
    device_wake_bridge._last_turn_reply_text = ""
    device_wake_bridge._query_in_flight_text = ""


def test_parse_turn_control_and_marker_stripping() -> None:
    """Turn control markers and params parse accurately and are stripped before TTS/captions."""
    clean, tc, is_think = parse_turn_control(f"下载总量 2983 次 {LX04_TURN_COMPLETE_MARKER}")
    assert clean == "下载总量 2983 次"
    assert tc is True
    assert is_think is False

    clean2, tc2, is_think2 = parse_turn_control(f"先找一下。 {LX04_TURN_INTERMEDIATE_MARKER}")
    assert clean2 == "先找一下。"
    assert tc2 is False
    assert is_think2 is False

    clean3, tc3, is_think3 = parse_turn_control(
        "查不到，登录态已经失效。",
        {"lx04_turn_complete": True},
    )
    assert clean3 == "查不到，登录态已经失效。"
    assert tc3 is True
    assert is_think3 is False

    clean4, tc4, _ = parse_turn_control(
        "正在拉取数据",
        {"message": "正在拉取数据 [CQ:lx04,turn_complete=0]"},
        raw_message="正在拉取数据 [CQ:lx04,turn_complete=0]",
    )
    assert clean4 == "正在拉取数据"
    assert tc4 is False

    clean5, tc5, _ = parse_turn_control("普通无标记回复")
    assert clean5 == "普通无标记回复"
    assert tc5 is None

    assert strip_lx04_control_markers(f"你好 {LX04_TURN_COMPLETE_MARKER}") == "你好"
    assert markdown_to_speaker_plain(f"**2983 次** {LX04_TURN_COMPLETE_MARKER}") == "2983 次"


def test_reverse_ws_ignores_intermediate_messages_until_explicit_turn_complete() -> None:
    """Reverse WS does not finish ask() on intermediate tool-loop chatter; only finishes on turn_complete."""

    class FakeWS:
        def __init__(self, frames: list[dict[str, Any]]) -> None:
            self.sent: list[dict[str, Any]] = []
            self._q: asyncio.Queue[str] = asyncio.Queue()
            self._frames = list(frames)
            self._pushed = False

        async def send(self, data: str) -> None:
            pkt = json.loads(data)
            self.sent.append(pkt)
            if pkt.get("post_type") == "message" and not self._pushed:
                self._pushed = True
                for item in self._frames:
                    await self._q.put(json.dumps(item, ensure_ascii=False))

        async def recv(self) -> str:
            return await self._q.get()

        async def close(self) -> None:
            return

    async def _run() -> None:
        thinking_log: list[tuple[str, str]] = []
        turn_done_events: list[dict[str, Any]] = []
        ws = FakeWS(
            [
                {"action": "lx04_turn_begin", "params": {"turn_id": "t-1"}, "echo": "b1"},
                {
                    "action": "send_private_msg",
                    "params": {
                        "message": "我去拉取 releases 数据。",
                        "lx04_turn_complete": False,
                    },
                    "echo": "m1",
                },
                {
                    "action": "send_private_msg",
                    "params": {"message": "还在重试中"},
                    "echo": "m2",
                },
                {
                    "action": "send_private_msg",
                    "params": {
                        "message": f"SaveSmith（存档酱）GitHub 下载总量：2983 次 {LX04_TURN_COMPLETE_MARKER}"
                    },
                    "echo": "m3",
                },
            ]
        )

        async def _factory(url: str, headers: dict[str, str]) -> FakeWS:
            return ws

        client = OneBotReverseWSClient(
            OneBotConfig(mode="reverse_ws", reverse_ws_url="ws://127.0.0.1:6199/ws", heartbeat_interval_seconds=0),
            transport_factory=_factory,
            on_thinking=lambda txt, stage: thinking_log.append((txt, stage)),
            on_turn_complete=lambda info: turn_done_events.append(info),
        )
        await client.start()
        try:
            reply = await client.ask(AsrTranscript(text="查一下存档酱下载量", device_id="lx04"), timeout_seconds=3.0)
            assert reply.text == "SaveSmith（存档酱）GitHub 下载总量：2983 次"
            assert LX04_TURN_COMPLETE_MARKER not in reply.text
            assert reply.turn_complete is True
            assert reply.metadata["turn_complete"] is True
            assert reply.metadata["turn_complete_explicit"] is True
            # Intermediate chatter went to thinking stream, NOT concatenated into final TTS
            assert ("我去拉取 releases 数据。", "tool_progress") in thinking_log
            assert ("还在重试中", "tool_progress") in thinking_log
            assert len(turn_done_events) == 1
        finally:
            await client.stop()

    asyncio.run(_run())


def test_reverse_ws_turn_begin_then_standalone_turn_complete_action_and_timeout_fallback() -> None:
    """Standalone lx04_turn_complete ends ask() with latest buffered reply; missing end signal times out safely."""

    class ScriptedWS:
        def __init__(self, batches: list[list[dict[str, Any]]]) -> None:
            self._batches = list(batches)
            self._q: asyncio.Queue[str] = asyncio.Queue()

        async def send(self, data: str) -> None:
            pkt = json.loads(data)
            if pkt.get("post_type") == "message" and self._batches:
                for item in self._batches.pop(0):
                    await self._q.put(json.dumps(item, ensure_ascii=False))

        async def recv(self) -> str:
            return await self._q.get()

        async def close(self) -> None:
            return

    async def _run() -> None:
        ws1 = ScriptedWS(
            [
                [
                    {"action": "lx04_turn_begin", "params": {"turn_id": "t-2"}, "echo": "b"},
                    {"action": "send_private_msg", "params": {"message": "先找一下。"}, "echo": "p1"},
                    {"action": "send_private_msg", "params": {"message": "查不到，登录态已经失效。"}, "echo": "p2"},
                    {"action": "lx04_turn_complete", "params": {"turn_id": "t-2", "reason": "completed"}, "echo": "e"},
                ],
                [
                    {"action": "lx04_turn_begin", "params": {"turn_id": "t-3"}, "echo": "b3"},
                    {"action": "send_private_msg", "params": {"message": "一直在查…", "lx04_turn_complete": False}, "echo": "p3"},
                    # Never sends turn_complete -> must timeout safely
                ],
            ]
        )
        ws2 = ScriptedWS(
            [
                [
                    {
                        "action": "send_private_msg",
                        "params": {"message": f"恢复正常 {LX04_TURN_COMPLETE_MARKER}"},
                        "echo": "ok",
                    }
                ]
            ]
        )
        pool = [ws1, ws2]

        async def _factory(url: str, headers: dict[str, str]) -> ScriptedWS:
            return pool.pop(0)

        client = OneBotReverseWSClient(
            OneBotConfig(mode="reverse_ws", reverse_ws_url="ws://127.0.0.1:6199/ws", heartbeat_interval_seconds=0),
            transport_factory=_factory,
        )
        await client.start()
        try:
            r1 = await client.ask(AsrTranscript(text="查抖音粉丝", device_id="lx04"), timeout_seconds=3.0)
            # Only latest reply, never concatenated with "先找一下。"
            assert r1.text == "查不到，登录态已经失效。"
            assert "先找一下" not in r1.text
            assert r1.turn_complete is True

            with pytest.raises(TimeoutError):
                await client.ask(AsrTranscript(text="卡住不发结束", device_id="lx04"), timeout_seconds=0.25)

            # Next turn recovers cleanly after reconnect
            r3 = await client.ask(AsrTranscript(text="下一轮", device_id="lx04"), timeout_seconds=3.0)
            assert r3.text == "恢复正常"
        finally:
            await client.stop()

    asyncio.run(_run())


def test_forward_ws_ignores_intermediate_and_finishes_on_turn_complete() -> None:
    """Forward WS mirrors Reverse WS turn_complete semantics symmetrically."""

    async def _run() -> None:
        thoughts: list[tuple[str, str]] = []
        server = OneBotForwardWSServer(
            OneBotConfig(mode="forward_ws", forward_ws_host="127.0.0.1", forward_ws_port=0),
            on_thinking=lambda txt, stage: thoughts.append((txt, stage)),
        )
        await server.start()
        try:
            bot_ws = await connect_stdlib_ws(f"ws://127.0.0.1:{server.bound_port}/", {})

            async def _bot_side() -> None:
                # Consume lifecycle connect + user message
                _ = await bot_ws.recv()
                _ = await bot_ws.recv()
                await bot_ws.send(
                    json.dumps(
                        {
                            "action": "send_private_msg",
                            "params": {"message": f"先查一下 {LX04_TURN_INTERMEDIATE_MARKER}"},
                            "echo": "fwd-1",
                        },
                        ensure_ascii=False,
                    )
                )
                _ = await bot_ws.recv()
                await bot_ws.send(
                    json.dumps(
                        {
                            "action": "send_private_msg",
                            "params": {"message": f"最终结论：完成。 {LX04_TURN_COMPLETE_MARKER}"},
                            "echo": "fwd-2",
                        },
                        ensure_ascii=False,
                    )
                )
                _ = await bot_ws.recv()

            task = asyncio.create_task(_bot_side())
            reply = await server.ask(AsrTranscript(text="正向轮次测试", device_id="lx04"), timeout_seconds=5.0)
            await task
            await bot_ws.close()
            assert reply.text == "最终结论：完成。"
            assert reply.turn_complete is True
            assert ("先查一下", "tool_progress") in thoughts
        finally:
            await server.stop()

    asyncio.run(_run())


def test_bridge_does_not_hangup_on_first_tts_when_turn_incomplete_and_hangs_up_on_agent_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Path B bridge holds orb in thinking when turn_complete=False, ignores premature tts_play done, hangs up on agent end."""
    scheduled_hangups: list[tuple[float, dict[str, Any]]] = []
    orb_calls: list[tuple[str, str, dict[str, Any]]] = []
    play_calls: list[str] = []

    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: _cp())
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda *a, **kw: True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_ensure_phonebox_idle_for_duration", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_notify_server_tts_done", lambda **kw: None)
    monkeypatch.setattr(
        device_wake_bridge,
        "set_orb",
        lambda state, subtitle, **kw: orb_calls.append((state, subtitle, kw)) or {"orb_state": state},
    )
    monkeypatch.setattr(
        device_wake_bridge,
        "play_tts_on_device",
        lambda audio_url, **kw: play_calls.append(audio_url) or True,
    )
    monkeypatch.setattr(
        device_wake_bridge,
        "_schedule_hangup",
        lambda delay, **kw: scheduled_hangups.append((delay, kw)),
    )
    monkeypatch.setattr(device_wake_bridge, "_active_asr_mode", device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT)
    monkeypatch.setattr(device_wake_bridge, "_active_ui_mode", device_wake_bridge.UI_MODE_PHONEBOX_PAGE)
    monkeypatch.setattr(device_wake_bridge, "TURN_INCOMPLETE_MAX_WAIT_SECONDS", 120.0)
    monkeypatch.setattr(
        device_wake_bridge,
        "api_json",
        lambda path, payload=None, **kw: {
            "handled": True,
            "turn_complete": False,
            "reply_text": "我去拉取数据。",
            "audio_url": "/api/audio/step1.wav",
            "audio_duration_ms": 4000,
        },
    )
    _reset_bridge_state()

    try:
        device_wake_bridge._in_call = True
        res = device_wake_bridge.handle_query(
            "查一下存档酱下载量",
            use_adb=False,
            schedule_hangup=True,
            api_base="http://127.0.0.1:8875",
            bypass_dedup=True,
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert res is not None and res["turn_complete"] is False
        assert device_wake_bridge._turn_complete is False
        # Must NOT arm short 18s TTS hangup; only total safety ceiling (120s)
        assert len(scheduled_hangups) == 1
        assert scheduled_hangups[0][0] == pytest.approx(120.0)

        # First TTS finishes while turn is STILL incomplete -> MUST NOT hang up! Returns awaiting_turn_complete + thinking orb
        scheduled_hangups.clear()
        ev_res = device_wake_bridge.handle_wake_speech_event(
            "tts_play completed url=http://127.0.0.1:8875/api/audio/step1.wav",
            use_adb=False,
            api_base="http://127.0.0.1:8875",
        )
        assert ev_res == "awaiting_turn_complete"
        assert orb_calls[-1][0] == "thinking"
        assert orb_calls[-1][2].get("keep_orb") is True
        assert scheduled_hangups[-1][0] == pytest.approx(120.0)

        # Agent signals turn_complete after speech finished -> schedules normal hangup now
        scheduled_hangups.clear()
        end_res = device_wake_bridge.on_agent_turn_complete(
            use_adb=False,
            api_base="http://127.0.0.1:8875",
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
        )
        assert end_res == "hangup_scheduled"
        assert len(scheduled_hangups) == 1
        assert scheduled_hangups[0][0] == pytest.approx(device_wake_bridge.POST_TTS_HANGUP_DELAY_SECONDS)

        # If agent signals turn_complete WHILE TTS is still playing, defer hangup until tts_play completed
        scheduled_hangups.clear()
        device_wake_bridge._in_call = True
        device_wake_bridge._device_speech_active = True
        device_wake_bridge._turn_complete = False
        defer_res = device_wake_bridge.on_agent_turn_complete(use_adb=False)
        assert defer_res == "awaiting_tts_done"
        assert scheduled_hangups == []
        done_res = device_wake_bridge.handle_wake_speech_event(
            "tts_play completed url=http://127.0.0.1:8875/api/audio/final.wav",
            use_adb=False,
            api_base="http://127.0.0.1:8875",
        )
        assert done_res == "completed_hangup"
        assert scheduled_hangups[-1][0] == pytest.approx(device_wake_bridge.POST_TTS_HANGUP_DELAY_SECONDS)
    finally:
        _reset_bridge_state()


def test_morning_log_concatenated_store_alerts_and_same_epoch_soft_wait_asr_dedup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hardening against exact 09:25 storeAlertscom false-alarm lines and 09:04 post-timeout duplicate mico_speech."""
    # 1. Exact concatenated logcat strings observed at 09:25:11 in morning logs (even if ring/fire appears)
    morning_false_alarms = [
        "12-07 09:25:11.187   998  1173 I MICO.alarm: [refreshToken] storeAlertscom.xiaomi.ai.api.Alerts$StoreAlerts@7e7754a",
        "12-07 09:25:11.686   998   998 I MICO.alarm: [main] storeAlertscom.xiaomi.ai.api.Alerts$StoreAlerts@b2db5d8",
        "12-07 09:25:11.700   998   998 I MICO.alarm: [main] storeAlertscom.xiaomi.ai.api.Alerts$StoreAlerts@b2db5d8 trigger",
    ]
    for line in morning_false_alarms:
        assert device_wake_bridge.is_official_alarm_line(line) is False

    # 2. Queued mico_speech arriving >45s later after a soft-wait timeout in the SAME wake epoch is STILL deduped
    chat_calls: list[str] = []
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: _cp())
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda *a, **kw: True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_ensure_phonebox_idle_for_duration", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_schedule_hangup", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "set_orb", lambda *a, **kw: {"orb_state": a[0] if a else "thinking"})
    monkeypatch.setattr(device_wake_bridge, "CHAT_FAILURE_SOFT_WAIT_SECONDS", 25.0)

    def _timeout_chat(path: str, payload: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
        chat_calls.append(str((payload or {}).get("text") or ""))
        raise RuntimeError("HTTP 500: OneBot/AstrBot 回复超时（45.0s）")

    monkeypatch.setattr(device_wake_bridge, "api_json", _timeout_chat)
    _reset_bridge_state()

    try:
        assert device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base="http://127.0.0.1:8875",
            use_adb=False,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        ) is True

        first = device_wake_bridge.handle_query(
            "你记忆库里都有什么",
            use_adb=False,
            schedule_hangup=True,
            api_base="http://127.0.0.1:8875",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            asr_source="mico_cap",
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert first is not None and first.get("soft_wait") is True
        assert len(chat_calls) == 1

        # Simulate >45s elapsed while still in the same wake epoch (in_call=True, _query_in_flight_text cleared)
        device_wake_bridge._last_at = time.time() - (device_wake_bridge.ASR_FINAL_DEDUP_SECONDS + 10.0)
        late_dup = device_wake_bridge.handle_query(
            "你记忆库里都有什么",
            use_adb=False,
            schedule_hangup=True,
            api_base="http://127.0.0.1:8875",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            asr_source="mico_speech",
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert late_dup is None
        assert len(chat_calls) == 1
    finally:
        _reset_bridge_state()
