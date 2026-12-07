"""Regression tests for Path B wake stability, no premature home switch, 4-inch orb UI, and thinking state."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import OneBotConfig
from lx04_onebot.models import AsrTranscript, OrbDisplayState
from lx04_onebot.onebot.protocol import split_thinking_and_reply
from lx04_onebot.onebot.reverse_ws import OneBotReverseWSClient
from lx04_onebot.phonebox import DEFAULT_ORB_PAGE_ID, build_custom_html_orb_snippet, build_orb_page_config
from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge  # noqa: E402
import lx04_audio_mute  # noqa: E402


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["adb"], returncode=returncode, stdout=stdout, stderr=stderr)


def _http_json(url: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json; charset=utf-8"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# A.1: Deterministic wake-ack ('我在'), post-wake mute, idle unmute, TTS safety
# ---------------------------------------------------------------------------


def test_audio_mute_guard_force_release_clears_sticky_inactive_master_mute() -> None:
    """release(force=True) clears sticky device master_mute even when host guard._active is False."""
    master_muted = {"val": True}
    set_calls: list[bool] = []

    def fake_adb(*args: str) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)
        if "service call audio 6" in cmd:
            v = "00000001" if master_muted["val"] else "00000000"
            return _cp(stdout=f"Result: Parcel(00000000 {v} '........')")
        if "service call audio 7 i32 0" in cmd:
            master_muted["val"] = False
            set_calls.append(False)
            return _cp(stdout="Result: Parcel(00000000 '....')")
        return _cp(stdout="Result: Parcel(00000000 '....')")

    guard = lx04_audio_mute.AudioServiceMuteGuard(
        adb_runner=fake_adb,
        backend="master_mute",
        verify_with_dumpsys=False,
        log_fn=lambda _: None,
    )
    # Without force, inactive release is idempotent noop
    assert guard.release(reason="noop") is False
    assert master_muted["val"] is True
    assert set_calls == []

    # With force=True, probes isMasterMute and clears sticky mute
    assert guard.release(reason="before_our_tts_audible", force=True) is True
    assert master_muted["val"] is False
    assert set_calls == [False]


def test_allow_short_wake_ack_mutes_deterministically_after_grace_and_not_during_our_tts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A.1: allow_short lets '我在' play at WON, mutes after grace before NLP, never mutes during our TTS or warm."""
    mute_calls: list[str] = []
    adb_cmds: list[str] = []

    class StubGuard:
        def __init__(self) -> None:
            self._active = False

        def acquire(self, *, reason: str = "") -> lx04_audio_mute.MuteAcquireResult:
            return self.acquire_fast(reason=reason)

        def acquire_fast(self, *, reason: str = "") -> lx04_audio_mute.MuteAcquireResult:
            self._active = True
            mute_calls.append(f"acquire_fast:{reason}")
            return lx04_audio_mute.MuteAcquireResult(
                ok=True,
                backend_used="master_mute",
                muted_by_us=True,
                was_already_muted=False,
                snapshot=lx04_audio_mute.AudioMuteSnapshot(master_mute=False, raw_ok=True),
            )

        def release(self, *, reason: str = "") -> bool:
            self._active = False
            mute_calls.append(f"release:{reason}")
            return True

    stub = StubGuard()
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: stub)
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or _cp())
    monkeypatch.setattr(device_wake_bridge, "set_orb", lambda *a, **kw: {"orb_state": a[0] if a else "idle"})
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda *a, **kw: True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "WAKE_ACK_GRACE_SECONDS", 0.12)
    monkeypatch.setattr(device_wake_bridge, "WAKE_NO_ASR_TIMEOUT_SECONDS", 0.0)
    monkeypatch.setattr(device_wake_bridge, "_active_wake_ack_mode", device_wake_bridge.WAKE_ACK_MODE_ALLOW_SHORT)

    device_wake_bridge._last_won = 0.0
    device_wake_bridge._in_call = False
    device_wake_bridge._device_speech_active = False
    device_wake_bridge._last_scroll_suppress_at = 0.0
    device_wake_bridge._last_warm_at = 0.0

    try:
        # 1. WON in allow_short mode must NOT mute immediately (lets short '我在' play!)
        ok = device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert ok is True
        assert mute_calls == []  # No immediate mute at t=0 -> official '我在' plays cleanly

        # 2. After WAKE_ACK_GRACE_SECONDS (~0.12s in test), bridge mutes official NLP/Speak automatically
        deadline = time.time() + 1.0
        while not mute_calls and time.time() < deadline:
            time.sleep(0.02)
        assert mute_calls == ["acquire_fast:post_wake_ack"]

        # 3. While our own STREAM_ALARM TTS is playing, native Speak/ScrollText must NEVER re-mute master_mute!
        mute_calls.clear()
        device_wake_bridge._device_speech_active = True
        device_wake_bridge._last_scroll_suppress_at = 0.0
        device_wake_bridge.process_logcat_line(
            '12-06 14:41:28.000 I MICO.cap: SpeechSynthesizer.Speak text="late official"',
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert mute_calls == []  # Never silences our playing STREAM_ALARM TTS!

        # 4. ensure_process_warm during idle force-stop recovery must NEVER mute master_mute!
        device_wake_bridge._device_speech_active = False
        device_wake_bridge._last_warm_at = 0.0
        device_wake_bridge.ensure_process_warm(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            reason="force_stop_watch",
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert mute_calls == []
        assert device_wake_bridge.POST_TTS_PHONEBOX_MUTE_COOLDOWN_SECONDS <= 5.0
    finally:
        device_wake_bridge._cancel_wake_ack_mute_timer()
        device_wake_bridge._cancel_no_asr_timer()
        device_wake_bridge._cancel_hangup_timer()
        device_wake_bridge._cancel_post_tts_unmute_timer()


# ---------------------------------------------------------------------------
# A.2 & A.4: Safe idleSec bump, minDwell/countdown=0 preserved, custom-html-only
# ---------------------------------------------------------------------------


def test_ensure_phonebox_instant_switch_bumps_short_idle_sec_and_preserves_custom_html(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A.2/A.3/A.4: Force minDwell=0, switchCountdown=0, bump laoai-orb idleSec 15->300, keep options.url=''."""
    stored: dict[str, Any] = {
        "display": {"minDwellSec": 15, "switchCountdownSec": 3},
        "pages": [
            {"id": "home", "title": "首页", "idleSec": 0, "widgets": []},
            {
                "id": DEFAULT_ORB_PAGE_ID,
                "title": "老爱表情球",
                "idleSec": 15,
                "widgets": [
                    {
                        "id": "laoai-orb-widget",
                        "type": "html",
                        "options": {"url": "", "html": "<div>custom</div>", "transparent": True},
                    }
                ],
            },
        ],
    }
    put_payloads: list[dict[str, Any]] = []

    class FakePB:
        def get_settings(self) -> dict[str, Any]:
            return json.loads(json.dumps(stored))

        def put_settings(self, cfg: dict[str, Any]) -> dict[str, Any]:
            put_payloads.append(cfg)
            return {"ok": True}

    monkeypatch.setattr(device_wake_bridge, "get_phonebox_client", lambda: FakePB())
    monkeypatch.setattr(device_wake_bridge, "_phonebox_instant_switch_ready", False)
    monkeypatch.setattr(device_wake_bridge, "_phonebox_orb_idle_sec_ensured", 0)
    monkeypatch.setattr(device_wake_bridge, "PHONEBOX_ORB_PAGE", DEFAULT_ORB_PAGE_ID)

    device_wake_bridge._ensure_phonebox_instant_switch()
    assert len(put_payloads) == 1
    out = put_payloads[0]
    assert out["display"]["minDwellSec"] == 0
    assert out["display"]["switchCountdownSec"] == 0
    orb_pg = next(p for p in out["pages"] if p["id"] == DEFAULT_ORB_PAGE_ID)
    assert orb_pg["idleSec"] >= 300
    # Custom-html-only preserved untouched
    assert orb_pg["widgets"][0]["options"]["url"] == ""
    assert orb_pg["widgets"][0]["options"]["html"] == "<div>custom</div>"


def test_build_orb_page_config_defaults_to_custom_html_only_and_safe_idle_sec() -> None:
    page = build_orb_page_config("http://192.168.31.161:8875")
    assert page["idleSec"] >= 300
    widget = page["widgets"][0]
    assert (widget["x"], widget["y"], widget["w"], widget["h"]) == (0, 0, 12, 6)
    opts = widget["options"]
    assert opts["url"] == ""
    assert opts["transparent"] is False
    assert "thinkUi" in opts["html"]
    assert "wingL" in opts["html"] and "wingR" in opts["html"]
    assert "max-height: 64px" in opts["html"]
    assert "position: absolute" in opts["html"]


# ---------------------------------------------------------------------------
# C: Thinking stream protocol, HTTP API, and no false speaking->idle during synthesis
# ---------------------------------------------------------------------------


def test_split_thinking_and_reply_and_onebot_streaming_thinking_messages() -> None:
    """C.2: <think> blocks and lx04_thinking actions stream thinking without breaking final reply."""
    assert split_thinking_and_reply("<think>先查模型信息</think>我当前是测试模型。") == (
        "先查模型信息",
        "我当前是测试模型。",
    )
    assert split_thinking_and_reply("<thinking>仅思考内容</thinking>") == ("仅思考内容", "")
    assert split_thinking_and_reply("普通回复") == ("", "普通回复")

    class FakeWS:
        def __init__(self, incoming: list[dict[str, Any]]) -> None:
            self.sent: list[dict[str, Any]] = []
            self._q: asyncio.Queue[str] = asyncio.Queue()
            self._incoming = list(incoming)
            self._injected = False

        async def send(self, data: str) -> None:
            parsed = json.loads(data)
            self.sent.append(parsed)
            if parsed.get("post_type") == "message" and not self._injected:
                self._injected = True
                for item in self._incoming:
                    await self._q.put(json.dumps(item, ensure_ascii=False))

        async def recv(self) -> str:
            return await self._q.get()

        async def close(self) -> None:
            return

    async def _run() -> None:
        thoughts: list[tuple[str, str]] = []
        ws = FakeWS(
            [
                {
                    "action": "lx04_thinking",
                    "params": {"text": "步骤1：检索上下文", "stage": "thinking_stream"},
                    "echo": "t1",
                },
                {
                    "action": "send_private_msg",
                    "params": {"message": "<think>步骤2：组织简洁口语回答</think>"},
                    "echo": "t2",
                },
                {
                    "action": "send_private_msg",
                    "params": {"message": "<think>步骤3：复核</think>现在天气晴朗，适合出门。"},
                    "echo": "final",
                },
            ]
        )

        async def _factory(url: str, headers: dict[str, str]) -> FakeWS:
            return ws

        client = OneBotReverseWSClient(
            OneBotConfig(mode="reverse_ws", reverse_ws_url="ws://127.0.0.1:6199/ws", heartbeat_interval_seconds=0),
            transport_factory=_factory,
            on_thinking=lambda txt, stage: thoughts.append((txt, stage)),
        )
        await client.start()
        try:
            reply = await client.ask(AsrTranscript(text="今天天气", device_id="lx04-test"), timeout_seconds=5.0)
            assert reply.text == "现在天气晴朗，适合出门。"
            assert reply.metadata.get("thinking") == "步骤3：复核"
            assert thoughts == [
                ("步骤1：检索上下文", "thinking_stream"),
                ("步骤2：组织简洁口语回答", "thinking_stream"),
                ("步骤3：复核", "thinking_stream"),
            ]
        finally:
            await client.stop()

    asyncio.run(_run())


def test_runtime_thinking_api_and_no_false_speaking_to_idle_when_device_plays_tts(tmp_path: Path) -> None:
    """A.2 + C: POST /api/orb/thinking streams thoughts; play_on_host_speaker=False never flashes speaking->idle."""
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    runtime.config = replace(
        runtime.config,
        onebot=replace(runtime.config.onebot, mode="mock"),
        tts=replace(runtime.config.tts, provider="wav_fallback", output_dir=str(tmp_path / "audio"), play_audio=False),
    )

    observed_states: list[tuple[str, str, str]] = []
    orig_get = runtime.get_orb_snapshot

    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    try:
        # 1. Thinking state + /api/orb/thinking streaming appends text & keeps stage
        code, s1 = _http_json(
            f"{base}/api/orb/state",
            {
                "state": "thinking",
                "subtitle": "思考中…",
                "user_text": "你现在用的什么模型",
                "thinking_stage": "waiting_agent",
            },
        )
        assert code == 200
        assert s1["orb_state"] == "thinking"
        assert s1["caption_user"] == "你现在用的什么模型"
        assert s1["caption_ai"] == ""
        assert s1["thinking_stage"] == "waiting_agent"
        assert s1["thinking_started_at_ms"] > 0

        code, s2 = _http_json(
            f"{base}/api/orb/thinking",
            {"text": "第一段思考：检查配置", "append": True},
        )
        assert code == 200
        assert s2["orb_state"] == "thinking"
        assert s2["thinking_stage"] == "thinking_stream"
        assert "第一段思考" in s2["thinking_text"]
        assert s2["state_seq"] > s1["state_seq"]

        code, s3 = _http_json(
            f"{base}/api/orb/thinking",
            {"text": "第二段思考：组织口语回复", "append": True},
        )
        assert code == 200
        assert "第一段思考" in s3["thinking_text"]
        assert "第二段思考" in s3["thinking_text"]

        # 2. During run_text_turn(play_on_host_speaker=False), server NEVER sets orb_state='speaking'
        #    while synthesizing WAV (stays in thinking -> synthesizing -> idle, no speaking->idle blip!)
        stop_poll = threading.Event()

        def _watcher() -> None:
            while not stop_poll.is_set():
                snap = orig_get()
                entry = (snap["orb_state"], snap["thinking_stage"], snap["caption_ai"])
                if not observed_states or observed_states[-1] != entry:
                    observed_states.append(entry)
                time.sleep(0.002)

        wt = threading.Thread(target=_watcher, daemon=True)
        wt.start()
        code, chat_res = _http_json(
            f"{base}/api/chat",
            {"text": "测试合成阶段", "play_on_host_speaker": False},
        )
        stop_poll.set()
        wt.join(timeout=2)
        assert code == 200 and chat_res["handled"] is True
        assert all(st != "speaking" for st, _, _ in observed_states)
        # Never mirrored user text into caption_ai while thinking
        assert all(ai != "测试合成阶段" for st, _, ai in observed_states if st == "thinking")
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=3)
        runtime.close()


# ---------------------------------------------------------------------------
# B + C + A.2: Execute real Custom HTML snippet JS in Node to verify UI logic
# ---------------------------------------------------------------------------


def test_custom_html_orb_js_thinking_spectrum_and_safe_gohome_in_node() -> None:
    """Verify Custom HTML snippet JS: no premature goHome on speaking->idle->speaking, thinking feedback, real wings."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    html = build_custom_html_orb_snippet("http://127.0.0.1:8875", home_page="home", idle_return_seconds=120)
    m = re.search(r"<script>(.*)</script>", html, re.S)
    assert m is not None
    script_body = m.group(1)

    harness = (
        """
        function makeClassList(el) {
          const set = new Set();
          return {
            add(c) { set.add(c); el.className = Array.from(set).join(' '); },
            remove(c) { set.delete(c); el.className = Array.from(set).join(' '); },
            toggle(c, force) {
              const on = force === undefined ? !set.has(c) : !!force;
              if (on) set.add(c); else set.delete(c);
              el.className = Array.from(set).join(' ');
            },
            contains(c) { return set.has(c); }
          };
        }
        function makeEl(id) {
          const el = {
            id,
            className: '',
            textContent: '',
            style: {},
            attrs: {},
            scrollTop: 0,
            scrollHeight: 120,
            clientHeight: 40,
            children: [],
            setAttribute(k, v) { this.attrs[k] = String(v); },
            getAttribute(k) { return this.attrs[k]; },
            addEventListener() {},
            querySelectorAll() { return this.children; },
          };
          el.classList = makeClassList(el);
          return el;
        }
        const ids = ['w','q','abox','a','wingL','wingR','mouth','orb','homeBtn','tlabel','telapsed','tbar','tscroll','ttext'];
        const els = {};
        for (const id of ids) els[id] = makeEl(id);
        for (let i = 0; i < 5; i++) { els.wingL.children.push(makeEl('l'+i)); els.wingR.children.push(makeEl('r'+i)); }
        const gotoCalls = [];
        const timers = [];
        global.document = { getElementById: (id) => els[id] || null };
        global.window = { phonebox: { goto: (p) => gotoCalls.push(p), on: () => {} } };
        global.fetch = () => Promise.resolve({ ok: false, json: () => Promise.resolve(null) });
        global.requestAnimationFrame = () => 1;
        global.setInterval = () => 1;
        global.setTimeout = (fn, ms) => { const t = { fn, ms, cleared: false }; timers.push(t); return t; };
        global.clearTimeout = (t) => { if (t) t.cleared = true; };
        """
        + script_body
        + """
        const api = global.window.Lx04CustomOrb;
        if (!api || typeof api.applySnap !== 'function') throw new Error('missing Lx04CustomOrb');

        // 1. Thinking without stream -> explicit label + waiting copy (never empty!)
        api.applySnap({
          orb_state: 'thinking',
          caption_user: '你现在用的什么模型',
          thinking_stage: 'waiting_agent',
          thinking_detail: '思考中…',
          thinking_started_at_ms: Date.now() - 8000,
          state_seq: 1,
        });
        if (!els.tlabel.textContent.includes('思考')) throw new Error('missing thinking label: ' + els.tlabel.textContent);
        if (!els.telapsed.textContent.endsWith('s')) throw new Error('missing elapsed seconds: ' + els.telapsed.textContent);
        if (!els.ttext.textContent) throw new Error('empty thinking fallback text');

        // 2. Thinking with backend stream -> renders stream text
        api.applySnap({
          orb_state: 'thinking',
          caption_user: '你现在用的什么模型',
          thinking_stage: 'thinking_stream',
          thinking_text: '先读取模型配置并组织简短口语回答',
          state_seq: 2,
        });
        if (!els.ttext.textContent.includes('先读取模型配置')) throw new Error('thinking stream not rendered');

        // 3. Synthesizing stage -> stage-synth progress bar class
        api.applySnap({
          orb_state: 'thinking',
          caption_user: '你现在用的什么模型',
          thinking_stage: 'synthesizing',
          thinking_detail: '已收到回复，正在合成语音…',
          state_seq: 3,
        });
        if (!els.tbar.className.includes('stage-synth')) throw new Error('stage-synth missing: ' + els.tbar.className);

        // 4. Mid-session blip (speaking -> idle -> speaking) MUST NOT trigger goHome()!
        api.applySnap({ orb_state: 'speaking', caption_ai: '回复中', tts_active: true, state_seq: 4 });
        api.applySnap({ orb_state: 'idle', caption_ai: '回复中', tts_active: false, state_seq: 5 });
        api.applySnap({ orb_state: 'speaking', caption_ai: '回复中', tts_active: true, state_seq: 6 });
        for (const t of timers) { if (!t.cleared) t.fn(); }
        if (gotoCalls.length !== 0) throw new Error('premature goHome during active speaking! ' + JSON.stringify(gotoCalls));

        // 5. Genuine speaking -> idle (stays idle, tts_active=false) DOES return home
        timers.length = 0;
        api.applySnap({ orb_state: 'idle', caption_ai: '回复完毕', tts_active: false, state_seq: 7 });
        for (const t of timers) { if (!t.cleared) t.fn(); }
        if (gotoCalls.length !== 1 || gotoCalls[0] !== 'home') {
          throw new Error('expected goHome(home) after genuine idle, got ' + JSON.stringify(gotoCalls));
        }

        // 6. Markdown captions are flattened to readable plain text on 4-inch orb
        api.applySnap({
          orb_state: 'speaking',
          caption_user: '**今日**日程',
          caption_ai: '### 提醒\\n- **喝水**\\n- 查看[日历](https://example.com)',
          tts_active: true,
          state_seq: 8,
        });
        if (els.q.textContent !== '今日日程') throw new Error('user markdown not stripped: ' + els.q.textContent);
        if (els.a.textContent !== '提醒\\n喝水\\n查看日历') throw new Error('ai markdown not stripped: ' + els.a.textContent);
        console.log('CUSTOM_ORB_JS_OK');
        """
    )
    proc = subprocess.run([node, "-e", harness], capture_output=True, text=True, check=True, timeout=10)
    assert "CUSTOM_ORB_JS_OK" in proc.stdout


# ---------------------------------------------------------------------------
# Path B long-TTS UX: hangup fallback, dynamic idle bump, unmute settle,
# thinking heartbeat, and soft-wait without mid-retry unmute flash
# ---------------------------------------------------------------------------


def test_tts_hangup_fallback_follows_long_duration_with_ceiling_and_bumps_phonebox_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """169920ms reply schedules ~177.92s hangup (NOT 75s), ceiling applies, and PhoneBox idleSec covers long durations."""
    assert device_wake_bridge._compute_tts_hangup_fallback_seconds(169920) == pytest.approx(177.92, abs=0.05)
    assert device_wake_bridge._compute_tts_hangup_fallback_seconds(2000) == pytest.approx(
        device_wake_bridge.TTS_HANGUP_FALLBACK_MIN_SECONDS
    )
    assert device_wake_bridge._compute_tts_hangup_fallback_seconds(900_000) == pytest.approx(
        device_wake_bridge.TTS_HANGUP_FALLBACK_MAX_SECONDS
    )

    stored: dict[str, Any] = {
        "display": {"minDwellSec": 0, "switchCountdownSec": 0},
        "pages": [
            {"id": "home", "title": "首页", "idleSec": 0, "widgets": []},
            {"id": DEFAULT_ORB_PAGE_ID, "title": "老爱表情球", "idleSec": 120, "widgets": []},
        ],
    }
    put_payloads: list[dict[str, Any]] = []
    scheduled_hangups: list[tuple[float, dict[str, Any]]] = []

    class FakePB:
        def get_settings(self) -> dict[str, Any]:
            return json.loads(json.dumps(stored))

        def put_settings(self, cfg: dict[str, Any]) -> dict[str, Any]:
            stored["pages"] = json.loads(json.dumps(cfg["pages"]))
            stored["display"] = json.loads(json.dumps(cfg["display"]))
            put_payloads.append(cfg)
            return {"ok": True}

        def goto_page(self, page: str, *, countdown: int = 0) -> dict[str, Any]:
            return {"ok": True}

        def push_value(self, key: str, value: Any, *, ttl: int = 300) -> dict[str, Any]:
            return {"ok": True}

    monkeypatch.setattr(device_wake_bridge, "get_phonebox_client", lambda: FakePB())
    monkeypatch.setattr(device_wake_bridge, "_phonebox_instant_switch_ready", False)
    monkeypatch.setattr(device_wake_bridge, "_phonebox_orb_idle_sec_ensured", 0)
    monkeypatch.setattr(device_wake_bridge, "PHONEBOX_ORB_PAGE", DEFAULT_ORB_PAGE_ID)
    monkeypatch.setattr(device_wake_bridge, "set_orb", lambda *a, **kw: {"orb_state": a[0] if a else "idle"})
    monkeypatch.setattr(device_wake_bridge, "play_tts_on_device", lambda *a, **kw: True)
    monkeypatch.setattr(
        device_wake_bridge,
        "_schedule_hangup",
        lambda delay, **kw: scheduled_hangups.append((delay, kw)),
    )
    monkeypatch.setattr(
        device_wake_bridge,
        "api_json",
        lambda path, payload=None, **kw: {
            "handled": True,
            "reply_text": "这是一段很长的回答",
            "audio_url": "/api/audio/long_169s.wav",
            "audio_duration_ms": 169920,
        },
    )

    device_wake_bridge._last_text = ""
    device_wake_bridge._last_at = 0.0
    device_wake_bridge._device_speech_active = False
    device_wake_bridge._last_turn_reply_started_epoch = -1
    device_wake_bridge._last_turn_reply_text = ""
    device_wake_bridge._query_in_flight_text = ""

    res = device_wake_bridge.handle_query(
        "讲一个很长的故事",
        use_adb=False,
        schedule_hangup=True,
        api_base="http://127.0.0.1:8875",
        bypass_dedup=True,
        asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
        ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
    )
    assert res is not None and res["audio_duration_ms"] == 169920
    assert len(scheduled_hangups) == 1
    delay, _ = scheduled_hangups[0]
    assert delay == pytest.approx(177.92, abs=0.05)
    assert delay > 170.0 and delay != 75.0
    orb_pg = next(p for p in stored["pages"] if p["id"] == DEFAULT_ORB_PAGE_ID)
    assert orb_pg["idleSec"] >= 300

    # Even longer duration (e.g. 420s) dynamically bumps PhoneBox idleSec beyond 300
    device_wake_bridge._ensure_phonebox_idle_for_duration(420.0)
    orb_pg_long = next(p for p in stored["pages"] if p["id"] == DEFAULT_ORB_PAGE_ID)
    assert orb_pg_long["idleSec"] >= 450


def test_unmute_settle_invoked_before_play_tts_on_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """Path B official_intercept verifies/settles unmute with UNMUTE_SETTLE_SECONDS strictly BEFORE play_tts_on_device."""
    events: list[tuple[str, Any]] = []

    class TrackingMuteGuard:
        def __init__(self) -> None:
            self._active = False

        def acquire(self, *, reason: str = "") -> lx04_audio_mute.MuteAcquireResult:
            return self.acquire_fast(reason=reason)

        def acquire_fast(self, *, reason: str = "") -> lx04_audio_mute.MuteAcquireResult:
            self._active = True
            events.append(("acquire_fast", reason))
            return lx04_audio_mute.MuteAcquireResult(
                ok=True,
                backend_used="master_mute",
                muted_by_us=True,
                was_already_muted=False,
                snapshot=lx04_audio_mute.AudioMuteSnapshot(master_mute=False, raw_ok=True),
            )

        def ensure_unmuted(
            self,
            *,
            reason: str = "before_our_tts_audible",
            settle_seconds: float = 0.18,
            **kw: Any,
        ) -> bool:
            self._active = False
            events.append(("ensure_unmuted", (reason, settle_seconds)))
            return True

        def release(self, *, reason: str = "", force: bool = False) -> bool:
            self._active = False
            events.append(("release", reason))
            return True

    guard = TrackingMuteGuard()
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: guard)
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: _cp())
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda *a, **kw: True)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_ensure_phonebox_idle_for_duration", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_suppress_competing_playback", lambda: events.append(("suppress", "")))
    monkeypatch.setattr(device_wake_bridge, "_device_local_mute", lambda reason="": events.append(("local_mute", reason)))
    monkeypatch.setattr(device_wake_bridge, "_device_local_restore", lambda reason="": events.append(("local_restore", reason)))
    monkeypatch.setattr(device_wake_bridge, "set_orb", lambda *a, **kw: {"orb_state": a[0] if a else "idle"})
    monkeypatch.setattr(
        device_wake_bridge,
        "play_tts_on_device",
        lambda audio_url, **kw: events.append(("play_tts_on_device", audio_url)) or True,
    )
    monkeypatch.setattr(device_wake_bridge, "UNMUTE_SETTLE_SECONDS", 0.21)
    monkeypatch.setattr(
        device_wake_bridge,
        "api_json",
        lambda path, payload=None, **kw: {
            "handled": True,
            "reply_text": "你好",
            "audio_url": "/api/audio/reply.wav",
            "audio_duration_ms": 5000,
        },
    )

    device_wake_bridge.clear_official_alarm_state()
    device_wake_bridge._device_speech_active = False
    device_wake_bridge._last_text = ""
    device_wake_bridge._last_at = 0.0
    device_wake_bridge._query_in_flight_text = ""

    res = device_wake_bridge.handle_query(
        "测试播报前解除静音",
        use_adb=True,
        schedule_hangup=False,
        api_base="http://127.0.0.1:8875",
        bypass_dedup=True,
        asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
        mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
        ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
    )
    assert res is not None and res["handled"] is True
    assert guard._active is False  # Must NOT keep mute active through TTS

    names = [e[0] for e in events]
    assert "local_restore" in names
    assert "ensure_unmuted" in names
    assert "play_tts_on_device" in names
    idx_restore = names.index("local_restore")
    idx_ensure = names.index("ensure_unmuted")
    idx_play = names.index("play_tts_on_device")
    assert idx_restore < idx_ensure < idx_play
    assert events[idx_ensure][1] == ("before_our_tts_audible", pytest.approx(0.21))


def test_audio_mute_guard_ensure_unmuted_retries_until_verified_and_settles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AudioServiceMuteGuard.ensure_unmuted releases, retries if isMasterMute stays True, and sleeps settle_seconds."""
    master_checks = [True, False]
    set_calls: list[int] = []
    sleeps: list[float] = []

    def fake_adb(*args: str) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)
        if "service call audio 6" in cmd:
            muted = master_checks.pop(0) if master_checks else False
            val = "00000001" if muted else "00000000"
            return _cp(stdout=f"Result: Parcel(00000000 {val} '........')")
        if "service call audio 7 i32 0" in cmd:
            set_calls.append(0)
            return _cp(stdout="Result: Parcel(00000000 '....')")
        return _cp(stdout="Result: Parcel(00000000 '....')")

    monkeypatch.setattr(lx04_audio_mute.time, "sleep", lambda sec: sleeps.append(sec))
    guard = lx04_audio_mute.AudioServiceMuteGuard(
        adb_runner=fake_adb,
        backend="master_mute",
        verify_with_dumpsys=False,
        log_fn=lambda _: None,
    )
    guard._active = True
    guard._active_backend = "master_mute"

    verified = guard.ensure_unmuted(
        reason="before_our_tts_audible",
        max_attempts=3,
        retry_delay_seconds=0.05,
        settle_seconds=0.18,
    )
    assert verified is True
    assert len(set_calls) >= 2  # initial release + retry after first isMasterMute==True
    assert sleeps == [pytest.approx(0.05), pytest.approx(0.18)]


def test_long_wait_thinking_heartbeat_and_timeout_soft_wait_no_mid_unmute_under_mute_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Long /api/chat fires thinking/PhoneBox/mute heartbeats; timeout under mute_hold enters soft_wait without mid-unmute."""
    mute_events: list[str] = []
    local_mutes: list[str] = []
    local_restores: list[str] = []
    allow_mico: list[str] = []
    orb_states: list[tuple[str, dict[str, Any]]] = []
    pb_pushes: list[dict[str, Any]] = []
    pb_gotos: list[str] = []
    idle_ensures: list[float] = []
    scheduled_hangups: list[tuple[float, dict[str, Any]]] = []

    class StubGuard:
        def __init__(self) -> None:
            self._active = False

        def acquire(self, *, reason: str = "") -> lx04_audio_mute.MuteAcquireResult:
            return self.acquire_fast(reason=reason)

        def acquire_fast(self, *, reason: str = "") -> lx04_audio_mute.MuteAcquireResult:
            self._active = True
            mute_events.append(f"acquire_fast:{reason}")
            return lx04_audio_mute.MuteAcquireResult(
                ok=True,
                backend_used="master_mute",
                muted_by_us=True,
                was_already_muted=False,
                snapshot=lx04_audio_mute.AudioMuteSnapshot(master_mute=False, raw_ok=True),
            )

        def bump_watchdog(self, *, reason: str = "") -> None:
            mute_events.append(f"bump:{reason}")

        def release(self, *, reason: str = "", force: bool = False) -> bool:
            self._active = False
            mute_events.append(f"release:{reason}")
            return True

    guard = StubGuard()
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: guard)
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: _cp())
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_suppress_competing_playback", lambda: None)
    monkeypatch.setattr(
        device_wake_bridge,
        "_ensure_phonebox_idle_for_duration",
        lambda dur, **kw: idle_ensures.append(float(dur)),
    )
    monkeypatch.setattr(device_wake_bridge, "_try_phonebox_goto", lambda page, **kw: pb_gotos.append(page) or True)
    monkeypatch.setattr(
        device_wake_bridge,
        "_try_phonebox_push_orb",
        lambda state, subtitle, user_text="", **kw: pb_pushes.append({"state": state, **kw}),
    )
    monkeypatch.setattr(
        device_wake_bridge,
        "_try_phonebox_push_orb_snapshot",
        lambda snap, **kw: pb_pushes.append({"snap": snap, **kw}),
    )
    monkeypatch.setattr(device_wake_bridge, "_device_local_mute", lambda reason="": local_mutes.append(reason))
    monkeypatch.setattr(device_wake_bridge, "_device_local_restore", lambda reason="": local_restores.append(reason))
    monkeypatch.setattr(device_wake_bridge, "_allow_mico_play_audio", lambda reason="": allow_mico.append(reason) or True)
    monkeypatch.setattr(device_wake_bridge, "_ignore_mico_play_audio", lambda reason="": True)
    monkeypatch.setattr(
        device_wake_bridge,
        "set_orb",
        lambda state, subtitle, **kw: (
            orb_states.append((state, kw))
            or {
                "orb_state": state,
                "subtitle": subtitle,
                "thinking_stage": kw.get("thinking_stage", ""),
                "keep_orb": kw.get("keep_orb", False),
            }
        ),
    )
    monkeypatch.setattr(
        device_wake_bridge,
        "_schedule_hangup",
        lambda delay, **kw: scheduled_hangups.append((delay, kw)),
    )
    monkeypatch.setattr(device_wake_bridge, "CHAT_THINKING_HEARTBEAT_SECONDS", 0.04)
    monkeypatch.setattr(device_wake_bridge, "CHAT_PHONEBOX_KEEPALIVE_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(device_wake_bridge, "CHAT_DEVICE_MUTE_BUMP_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(device_wake_bridge, "CHAT_WAIT_TIMEOUT_SECONDS", 0.16)
    monkeypatch.setattr(device_wake_bridge, "CHAT_FAILURE_SOFT_WAIT_SECONDS", 25.0)

    def _slow_timeout_chat(path: str, payload: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
        time.sleep(0.35)
        return {"handled": True, "reply_text": "late", "audio_url": ""}

    monkeypatch.setattr(device_wake_bridge, "api_json", _slow_timeout_chat)

    device_wake_bridge.clear_official_alarm_state()
    device_wake_bridge._set_phonebox_current_page(None)
    device_wake_bridge._in_call = True
    device_wake_bridge._device_speech_active = False
    device_wake_bridge._last_text = ""
    device_wake_bridge._last_at = 0.0
    device_wake_bridge._query_in_flight_text = ""

    res = device_wake_bridge.handle_query(
        "写一篇长文章",
        use_adb=True,
        schedule_hangup=True,
        api_base="http://127.0.0.1:8875",
        bypass_dedup=True,
        asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
        mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
        ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
    )
    assert res is not None
    assert res["handled"] is False
    assert res.get("soft_wait") is True

    # 1. During wait: heartbeat pushed thinking + PhoneBox idle renewal + mute watchdog bump,
    #    WITHOUT redundant keepalive goto while already on laoai-orb (no ~24s reload flash!)
    assert any(ev == "bump:chat_wait_keepalive" for ev in mute_events)
    assert any(r == "chat_wait_keepalive" for r in local_mutes)
    assert len(idle_ensures) >= 1
    assert pb_gotos == [device_wake_bridge.PHONEBOX_ORB_PAGE]  # initial entry only; zero keepalive gotos
    assert any(p.get("keep_orb") is True for p in pb_pushes)

    # 2. On timeout under mute_hold: MUST NOT mid-unmute or flash error!
    assert guard._active is True
    assert not any(ev.startswith("release:") for ev in mute_events)
    assert local_restores == []
    assert allow_mico == []
    assert any(ev == "bump:chat_soft_wait" for ev in mute_events)
    assert any(r == "chat_soft_wait" for r in local_mutes)
    assert orb_states[-1][0] == "thinking"
    assert orb_states[-1][1].get("thinking_stage") == "soft_wait"
    assert orb_states[-1][1].get("keep_orb") is True
    assert not any(st == "error" for st, _ in orb_states)

    # 3. Deliberate soft-wait hangup scheduled for CHAT_FAILURE_SOFT_WAIT_SECONDS (25s), not 12s
    assert len(scheduled_hangups) == 1
    assert scheduled_hangups[0][0] == pytest.approx(25.0)
    assert scheduled_hangups[0][1].get("keep_mute_for_phonebox") is True


def test_wake_enters_orb_immediately_and_wait_keepalive_never_reloads_orb_unless_confirmed_off_orb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wake immediately goes to laoai-orb locally; wait keepalive never re-gotos on orb/unknown, only if confirmed off orb."""
    from concurrent.futures import Future

    pb_gotos: list[str] = []
    idle_ensures: list[float] = []
    pb_pushes: list[dict[str, Any]] = []

    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: _cp())
    monkeypatch.setattr(device_wake_bridge, "_assert_takeover_ops_async", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_suppress_competing_playback", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_device_local_mute", lambda reason="": None)
    monkeypatch.setattr(device_wake_bridge, "_device_local_restore", lambda reason="": None)
    monkeypatch.setattr(device_wake_bridge, "_ignore_mico_play_audio", lambda reason="": True)
    monkeypatch.setattr(device_wake_bridge, "_allow_mico_play_audio", lambda reason="": True)
    monkeypatch.setattr(device_wake_bridge, "_schedule_hangup", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "set_orb", lambda state, subtitle="", **kw: {"orb_state": state, "subtitle": subtitle})
    monkeypatch.setattr(
        device_wake_bridge,
        "_ensure_phonebox_idle_for_duration",
        lambda dur, **kw: idle_ensures.append(float(dur)),
    )
    monkeypatch.setattr(
        device_wake_bridge,
        "_try_phonebox_goto",
        lambda page, **kw: pb_gotos.append(page) or True,
    )
    monkeypatch.setattr(
        device_wake_bridge,
        "_try_phonebox_push_orb",
        lambda state, subtitle, user_text="", **kw: pb_pushes.append({"state": state, **kw}),
    )
    monkeypatch.setattr(
        device_wake_bridge,
        "_try_phonebox_push_orb_snapshot",
        lambda snap, **kw: pb_pushes.append({"snap": snap, **kw}),
    )
    monkeypatch.setattr(device_wake_bridge, "WAKE_ACK_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(device_wake_bridge, "WAKE_NO_ASR_TIMEOUT_SECONDS", 0.0)
    monkeypatch.setattr(device_wake_bridge, "CHAT_THINKING_HEARTBEAT_SECONDS", 0.03)
    monkeypatch.setattr(device_wake_bridge, "CHAT_PHONEBOX_KEEPALIVE_INTERVAL_SECONDS", 0.03)
    monkeypatch.setattr(device_wake_bridge, "CHAT_DEVICE_MUTE_BUMP_INTERVAL_SECONDS", 0.03)
    monkeypatch.setattr(device_wake_bridge, "CHAT_WAIT_TIMEOUT_SECONDS", 0.5)

    device_wake_bridge.clear_official_alarm_state()
    device_wake_bridge._set_phonebox_current_page(None)
    device_wake_bridge._last_won = 0.0
    device_wake_bridge._in_call = False
    device_wake_bridge._device_speech_active = False

    try:
        # 1. Wake immediately enters laoai-orb locally without waiting for agent
        assert device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base="http://127.0.0.1:8875",
            use_adb=False,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        ) is True
        assert pb_gotos == [device_wake_bridge.PHONEBOX_ORB_PAGE]
        assert device_wake_bridge._get_phonebox_current_page() == device_wake_bridge.PHONEBOX_ORB_PAGE

        # 2. Wait keepalive while ALREADY on laoai-orb: renews idleSec & pushes heartbeat, NEVER calls goto again
        fut_on_orb: Future[dict[str, Any]] = Future()

        def _finish_soon(target_fut: Future[dict[str, Any]]) -> None:
            time.sleep(0.16)
            target_fut.set_result({"handled": True, "reply_text": "完成", "audio_url": ""})

        t1 = threading.Thread(target=_finish_soon, args=(fut_on_orb,), daemon=True)
        t1.start()
        res1 = device_wake_bridge._wait_for_chat_result(
            fut_on_orb,
            text="查天气",
            turn_epoch=device_wake_bridge._wake_epoch,
            wait_started_ms=int(time.time() * 1000),
            t_final=time.perf_counter(),
            eff_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            eff_ui=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            use_adb=False,
            mute_active=False,
            think_snap={"orb_state": "thinking"},
        )
        t1.join(timeout=1.0)
        assert res1["handled"] is True
        assert len(idle_ensures) >= 2
        assert len(pb_pushes) >= 2
        assert pb_gotos == [device_wake_bridge.PHONEBOX_ORB_PAGE]  # ZERO keepalive gotos!

        # 3. Unknown current page -> conservative default: NEVER calls goto (idleSec renewal only)
        pb_gotos.clear()
        idle_ensures.clear()
        device_wake_bridge._set_phonebox_current_page(None)
        fut_unknown: Future[dict[str, Any]] = Future()
        t2 = threading.Thread(target=_finish_soon, args=(fut_unknown,), daemon=True)
        t2.start()
        device_wake_bridge._wait_for_chat_result(
            fut_unknown,
            text="未知页面测试",
            turn_epoch=device_wake_bridge._wake_epoch,
            wait_started_ms=int(time.time() * 1000),
            t_final=time.perf_counter(),
            eff_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            eff_ui=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            use_adb=False,
            mute_active=False,
            think_snap={"orb_state": "thinking"},
        )
        t2.join(timeout=1.0)
        assert len(idle_ensures) >= 2
        assert pb_gotos == []

        # 4. Confirmed off orb (e.g. returned to 'home') -> recovers back to laoai-orb ONCE, then stops re-gotoing
        pb_gotos.clear()
        idle_ensures.clear()
        device_wake_bridge._set_phonebox_current_page(device_wake_bridge.PHONEBOX_HOME_PAGE)
        fut_off_orb: Future[dict[str, Any]] = Future()
        t3 = threading.Thread(target=_finish_soon, args=(fut_off_orb,), daemon=True)
        t3.start()
        device_wake_bridge._wait_for_chat_result(
            fut_off_orb,
            text="离开恢复测试",
            turn_epoch=device_wake_bridge._wake_epoch,
            wait_started_ms=int(time.time() * 1000),
            t_final=time.perf_counter(),
            eff_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            eff_ui=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            use_adb=False,
            mute_active=False,
            think_snap={"orb_state": "thinking"},
        )
        t3.join(timeout=1.0)
        assert len(idle_ensures) >= 2
        assert pb_gotos == [device_wake_bridge.PHONEBOX_ORB_PAGE]  # Recovered once, never flashed again
        assert device_wake_bridge._get_phonebox_current_page() == device_wake_bridge.PHONEBOX_ORB_PAGE
    finally:
        device_wake_bridge._cancel_wake_ack_mute_timer()
        device_wake_bridge._cancel_no_asr_timer()
        device_wake_bridge._cancel_hangup_timer()
        device_wake_bridge._set_phonebox_current_page(None)

