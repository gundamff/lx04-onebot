"""Overnight acceptance tests (2026-12-05) for lx04-onebot Path B.

Covers docs/overnight-goal-2026-12-05.md checklists:
- A.1 (Issue #3 #7): Long-text scrolling, safe insets, collapsing question caption, no ghost caption layer.
- A.2 (Issue #3 #8): Post-TTS auto-return to PhoneBox standby, alive orb (no dead pause face), poll updates.
- A.3 (Issue #3 #9): Round 2 wake recovery after stuck/orb state (no NameError crash, dedup reset on ARB_WON,
  mute re-assertion when externally cleared, forced safety hangup, AudioFocus abandon, no MIC steal).
- A.4 (Issue #3 #10): Real 5-band PCM WAV spectrum (silence strictly 0, real audio dynamic, HTTP endpoint).
- B.1-B.7: PhoneBox Pages/Custom HTML/public API integration (mock PhoneBox HTTP server), PC admin settings
  with two orthogonal dropdowns (Dialogue Mode x Wake Source + matrix guardrail), no config on 4-inch screen,
  port separation (:8875 default, never stealing PhoneBox :8765), CORS, service-layer TTS via KioskKeepAliveService.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import math
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import (
    DEFAULT_WEB_PORT,
    PHONEBOX_RESERVED_PORT,
    AppConfig,
    ConfigError,
    load_config,
    normalize_conversation_mode,
    save_config_toml,
    validate_config,
)
from lx04_onebot.phonebox import (
    DEFAULT_ADMIN_SETTINGS_PAGE_ID,
    DEFAULT_ORB_PAGE_ID,
    PhoneBoxClient,
    build_exportable_pages_bundle,
    build_orb_page_config,
)
from lx04_onebot.tts.spectrum import extract_wav_spectrum_from_bytes
from lx04_onebot.web.runtime import PreviewRuntime
from lx04_onebot.web.server import create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
STATIC_DIR = REPO_ROOT / "src" / "lx04_onebot" / "web" / "static"
ANDROID_SRC = (
    REPO_ROOT
    / "device"
    / "android-webview-kiosk"
    / "app"
    / "src"
    / "main"
    / "java"
    / "io"
    / "github"
    / "gundamff"
    / "lx04onebot"
)
ANDROID_RES = REPO_ROOT / "device" / "android-webview-kiosk" / "app" / "src" / "main" / "res"


def _load_script_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_pcm_wav_bytes(
    segments: list[tuple[float, list[tuple[float, float]]]],
    *,
    sample_rate: int = 16000,
) -> bytes:
    """Build a 16-bit mono PCM WAV from [(duration_sec, [(freq_hz, amp), ...]), ...]."""
    samples: list[int] = []
    for dur_sec, tones in segments:
        count = int(sample_rate * dur_sec)
        for i in range(count):
            t = i / sample_rate
            v = 0.0
            for freq, amp in tones:
                v += amp * math.sin(2.0 * math.pi * freq * t)
            v = max(-0.98, min(0.98, v))
            samples.append(int(v * 32767.0))
    buf = BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, str], Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                body = raw
            return resp.status, hdrs, body
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        hdrs = {k.lower(): v for k, v in exc.headers.items()}
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = raw
        return exc.code, hdrs, body


class _MockPhoneBoxServer:
    """In-process mock of official PhoneBox PC Agent (:8765 public HTTP API)."""

    def __init__(self) -> None:
        self.settings: dict[str, Any] = {
            "theme": "dark",
            "pages": [
                {"id": "1", "title": "首页时钟", "icon": "🕒", "enabled": True, "idleSec": 0, "widgets": []}
            ],
            "shortcuts": [{"id": "existing-sc", "label": "已有快捷", "cmd": "http://127.0.0.1:9000"}],
        }
        self.goto_calls: list[dict[str, Any]] = []
        self.push_calls: list[dict[str, Any]] = []
        self.put_count: int = 0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def start(self) -> "_MockPhoneBoxServer":
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
                return

            def _send(self, code: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if self.path.split("?", 1)[0] == "/api/settings":
                    self._send(200, parent.settings)
                    return
                self._send(404, {"error": "not_found"})

            def do_PUT(self) -> None:
                if self.path.split("?", 1)[0] == "/api/settings":
                    n = int(self.headers.get("Content-Length") or "0")
                    body = json.loads(self.rfile.read(n).decode("utf-8"))
                    parent.settings = body
                    parent.put_count += 1
                    self._send(200, {"ok": True})
                    return
                self._send(404, {"error": "not_found"})

            def do_POST(self) -> None:
                path_only, _, qs = self.path.partition("?")
                n = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(n).decode("utf-8") if n > 0 else "{}"
                body = json.loads(raw) if raw.strip() else {}
                if path_only.startswith("/api/goto/"):
                    page = path_only[len("/api/goto/") :]
                    parent.goto_calls.append({"page": page, "query": qs, "body": body})
                    self._send(200, {"ok": True, "page": page})
                    return
                if path_only.startswith("/api/push/"):
                    key = path_only[len("/api/push/") :]
                    parent.push_calls.append({"key": key, "query": qs, "body": body})
                    self._send(200, {"ok": True, "key": key})
                    return
                self._send(404, {"error": "not_found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


# ---------------------------------------------------------------------------
# B.4 & B.5: Port separation, two orthogonal dropdowns, matrix guardrail
# ---------------------------------------------------------------------------


def test_port_default_8875_and_two_orthogonal_dropdowns_matrix(tmp_path: Path) -> None:
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    assert DEFAULT_WEB_PORT == 8875
    assert PHONEBOX_RESERVED_PORT == 8765
    assert cfg.web.port == 8875
    assert cfg.web.port != PHONEBOX_RESERVED_PORT
    assert cfg.phonebox.agent_url == "http://127.0.0.1:8765"
    assert cfg.phonebox.orb_page_id == DEFAULT_ORB_PAGE_ID
    assert cfg.pipeline.wake_source == "native_xiaoai"

    # Dimension A alias: turn_based -> onebot
    assert normalize_conversation_mode("turn_based") == "onebot"
    assert normalize_conversation_mode("onebot") == "onebot"
    assert normalize_conversation_mode("stock_xiaoai") == "stock_xiaoai"
    assert normalize_conversation_mode("realtime_voice") == "realtime_voice"

    # Matrix guardrail: stock_xiaoai + custom_kws is forbidden
    bad_cfg = dataclasses.replace(
        AppConfig(),
        conversation=dataclasses.replace(AppConfig().conversation, mode="stock_xiaoai"),
        pipeline=dataclasses.replace(AppConfig().pipeline, wake_source="custom_kws"),
    )
    with pytest.raises(ConfigError, match="native_xiaoai"):
        validate_config(bad_cfg)

    # Valid matrix combinations persist cleanly via save_config_toml
    cfg = dataclasses.replace(
        cfg,
        conversation=dataclasses.replace(cfg.conversation, mode="onebot"),
        pipeline=dataclasses.replace(cfg.pipeline, wake_source="custom_kws"),
    )
    local_path = tmp_path / "config.local.toml"
    save_config_toml(cfg, local_path)
    reloaded = load_config(local_path)
    assert reloaded.pipeline.wake_source == "custom_kws"
    assert reloaded.web.port == 8875
    assert reloaded.phonebox.orb_page_id == DEFAULT_ORB_PAGE_ID


# ---------------------------------------------------------------------------
# A.4 (Issue #3 #10): Real 5-band PCM WAV spectrum — silence vs speech
# ---------------------------------------------------------------------------


def test_real_wav_spectrum_silence_is_zero_and_voiced_audio_is_dynamic() -> None:
    # 1) Pure silence WAV -> strictly all zeros
    silent_wav = _make_pcm_wav_bytes([(0.6, [])])
    s_spec = extract_wav_spectrum_from_bytes(silent_wav, frame_ms=50)
    assert len(s_spec["frames"]) >= 10
    assert s_spec["active_frame_ratio"] == 0.0
    for frame in s_spec["frames"]:
        assert frame == [0.0, 0.0, 0.0, 0.0, 0.0]

    # 2) Tiny noise floor below SILENCE_RMS_GATE -> strictly all zeros
    whisper_noise = _make_pcm_wav_bytes([(0.4, [(520.0, 0.001)])])
    n_spec = extract_wav_spectrum_from_bytes(whisper_noise, frame_ms=50)
    assert n_spec["active_frame_ratio"] == 0.0
    assert all(f == [0.0, 0.0, 0.0, 0.0, 0.0] for f in n_spec["frames"])

    # 3) Voiced speech-like audio (low -> mid -> silence -> high) -> real per-band response
    speech_wav = _make_pcm_wav_bytes(
        [
            (0.25, [(220.0, 0.65)]),        # band 0 dominant
            (0.25, [(1050.0, 0.65)]),       # band 2 dominant
            (0.25, []),                     # silent pause -> strictly zero!
            (0.25, [(3600.0, 0.65)]),       # band 4 dominant
        ]
    )
    sp = extract_wav_spectrum_from_bytes(speech_wav, frame_ms=50)
    frames = sp["frames"]
    assert len(frames) == 20
    assert sp["active_frame_ratio"] > 0.5

    # Low segment frame (around idx 2) -> band 0 highest
    assert frames[2][0] > 0.4 and frames[2][0] > frames[2][4]
    # Mid segment frame (around idx 7) -> band 2 highest
    assert frames[7][2] > 0.4 and frames[7][2] > frames[7][0]
    # Silent pause frame (around idx 12) -> strictly all zero
    assert frames[12] == [0.0, 0.0, 0.0, 0.0, 0.0]
    # High segment frame (around idx 17) -> band 4 highest
    assert frames[17][4] > 0.4 and frames[17][4] > frames[17][0]


# ---------------------------------------------------------------------------
# B.1-B.6 + A.2 + A.4: Web server PhoneBox routes, CORS, spectrum API, tts-done
# ---------------------------------------------------------------------------


def test_web_server_phonebox_pages_install_goto_cors_spectrum_and_two_dropdowns(tmp_path: Path) -> None:
    pb = _MockPhoneBoxServer().start()
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    cfg = dataclasses.replace(
        cfg,
        phonebox=dataclasses.replace(cfg.phonebox, agent_url=pb.base_url, enabled=True),
        tts=dataclasses.replace(cfg.tts, provider="auto", output_dir=str(tmp_path / "audio")),
    )
    local_cfg = tmp_path / "config.local.toml"
    save_config_toml(cfg, local_cfg)
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=local_cfg,
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    server = create_web_server(runtime, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"

        # 1) /phonebox/orb has orb/wave/scroll/home but ZERO settings form inputs
        st, hdrs, orb_html = _http_json(f"{base}/phonebox/orb")
        assert st == 200
        assert hdrs.get("access-control-allow-origin") == "*"
        assert 'id="pbOrb"' in orb_html
        assert 'id="pbWave"' in orb_html
        assert 'id="pbAiScroll"' in orb_html
        assert "<form" not in orb_html.lower()
        assert "pbConvMode" not in orb_html

        # 2) /phonebox/settings is a progressive wizard with user-facing copy and speaker desktop config
        st, _, set_html = _http_json(f"{base}/phonebox/settings")
        assert st == 200
        assert 'id="axWake"' in set_html
        assert 'id="axDialogue"' in set_html
        assert 'id="axBackend"' in set_html
        assert 'id="axProactive"' in set_html
        assert "即将推出" in set_html
        assert "音箱桌面配置" in set_html
        assert "尚未交付" not in set_html
        assert "已交付" not in set_html
        assert "Path B" not in set_html
        assert "native_xiaoai" in set_html and "custom_kws" in set_html
        assert 'value="turn"' in set_html and 'value="realtime"' in set_html
        assert 'value="onebot"' in set_html and 'value="stock"' in set_html and 'value="realtime_adapter"' in set_html
        assert "8765" in set_html
        # Multi-step wizard chrome: one step at a time, progress + prev/next
        assert 'data-wizard="true"' in set_html
        assert 'id="wizardStepCounter"' in set_html
        assert 'id="wizardPrevBtn"' in set_html
        assert 'id="wizardNextBtn"' in set_html
        assert "上一步" in set_html and "下一步" in set_html
        assert 'data-step="axes"' in set_html
        assert 'data-step="phonebox"' in set_html

        # 3) GET /api/phonebox/page-json returns valid official PhoneBox export bundle
        #    Default is custom-html-only (options.url == "", options.html populated) with safe idleSec >= 300.
        st, _, payload = _http_json(f"{base}/api/phonebox/page-json")
        assert st == 200
        bundle = payload["bundle"]
        assert bundle["phonebox"] == "pages"
        assert bundle["version"] == 1
        assert len(bundle["pages"]) == 1
        orb_page = bundle["pages"][0]
        assert orb_page["id"] == DEFAULT_ORB_PAGE_ID
        assert orb_page["enabled"] is True
        assert orb_page["idleSec"] >= 300
        assert orb_page["widgets"][0]["type"] == "html"
        assert orb_page["widgets"][0]["w"] == 12 and orb_page["widgets"][0]["h"] == 6
        assert orb_page["widgets"][0]["options"]["url"] == ""
        assert 'id="thinkUi"' in orb_page["widgets"][0]["options"]["html"]

        # Optional URL widget mode remains available when explicitly requested
        st_url, _, payload_url = _http_json(f"{base}/api/phonebox/page-json?use_url_widget=1")
        assert st_url == 200
        assert "/phonebox/orb" in payload_url["bundle"]["pages"][0]["widgets"][0]["options"]["url"]

        # 4) POST /api/phonebox/install writes orb page + hidden admin page + shortcut via PUT /api/settings
        #    while preserving existing PhoneBox user pages and shortcuts!
        st, _, res = _http_json(f"{base}/api/phonebox/install", method="POST", payload={"lx04_base_url": base})
        assert st == 200 and res["ok"] is True
        assert pb.put_count == 1
        page_ids = [p["id"] for p in pb.settings["pages"]]
        assert "1" in page_ids  # preserved existing page
        assert DEFAULT_ORB_PAGE_ID in page_ids
        assert DEFAULT_ADMIN_SETTINGS_PAGE_ID in page_ids
        admin_page = next(p for p in pb.settings["pages"] if p["id"] == DEFAULT_ADMIN_SETTINGS_PAGE_ID)
        assert admin_page["enabled"] is False  # hidden on 4-inch speaker carousel!
        sc_ids = [s["id"] for s in pb.settings["shortcuts"]]
        assert "existing-sc" in sc_ids
        assert "laoai-settings" in sc_ids

        # 5) POST /api/phonebox/goto proxies to PhoneBox POST /api/goto/<page>?countdown=0
        st, _, g_res = _http_json(
            f"{base}/api/phonebox/goto",
            method="POST",
            payload={"page": DEFAULT_ORB_PAGE_ID, "countdown": 0},
        )
        assert st == 200 and g_res["ok"] is True
        assert pb.goto_calls[-1]["page"] == DEFAULT_ORB_PAGE_ID
        assert "countdown=0" in pb.goto_calls[-1]["query"]

        # 6) POST /api/settings updates both orthogonal dropdowns and rejects stock_xiaoai + custom_kws
        st, _, err_body = _http_json(
            f"{base}/api/settings",
            method="POST",
            payload={"conversation": {"mode": "stock_xiaoai"}, "wake": {"wake_source": "custom_kws"}},
        )
        assert st == 400
        assert "native_xiaoai" in json.dumps(err_body, ensure_ascii=False)

        st, _, ok_body = _http_json(
            f"{base}/api/settings",
            method="POST",
            payload={"conversation": {"mode": "turn_based"}, "wake": {"wake_source": "custom_kws"}},
        )
        assert st == 200
        assert ok_body["settings"]["conversation"]["mode"] == "onebot"
        assert ok_body["settings"]["wake"]["wake_source"] == "custom_kws"

        # 7) Serve a real synthesized WAV in runtime tts output_dir -> GET /api/audio/<name>/spectrum
        wav_bytes = _make_pcm_wav_bytes([(0.2, [(520.0, 0.7)]), (0.2, [])])
        audio_dir = Path(runtime.config.tts.output_dir)
        audio_dir.mkdir(parents=True, exist_ok=True)
        wav_path = audio_dir / "test-tone.wav"
        wav_path.write_bytes(wav_bytes)

        st, hdrs, spec_data = _http_json(f"{base}/api/audio/test-tone.wav/spectrum")
        assert st == 200
        assert hdrs.get("access-control-allow-origin") == "*"
        assert len(spec_data["frames"]) == 8
        assert max(spec_data["frames"][1]) > 0.3
        assert spec_data["frames"][-1] == [0.0, 0.0, 0.0, 0.0, 0.0]

        # 8) POST /api/orb/state with audio_url populates spectrum url, then POST /api/orb/tts-done returns idle
        st, _, orb_speaking = _http_json(
            f"{base}/api/orb/state",
            method="POST",
            payload={
                "state": "speaking",
                "subtitle": "这是一个很长的笑话正文，用来测试播报状态与频谱下发。",
                "user_text": "讲个笑话",
                "audio_url": "/api/audio/test-tone.wav",
                "tts_duration_ms": 400,
            },
        )
        assert st == 200
        assert orb_speaking["orb_state"] == "speaking"
        assert orb_speaking["tts_active"] is True
        assert orb_speaking["audio_spectrum_url"] == "/api/audio/test-tone.wav/spectrum"

        st, _, orb_done = _http_json(f"{base}/api/orb/tts-done", method="POST", payload={"reason": "test_done"})
        assert st == 200
        assert orb_done["orb_state"] == "idle"
        assert orb_done["tts_active"] is False
    finally:
        server.shutdown()
        server.server_close()
        pb.close()


# ---------------------------------------------------------------------------
# A.2 & A.3 (Issue #3 #8 & #9): Wake bridge Round 2 recovery, no NameError,
# mute re-assertion, PhoneBox goto, service TTS without flashing MainActivity
# ---------------------------------------------------------------------------


def test_audio_mute_guard_reasserts_when_external_unmute_happens() -> None:
    mute_mod = _load_script_module("lx04_audio_mute_overnight", SCRIPTS_DIR / "lx04_audio_mute.py")

    master_muted = {"value": False}
    set_calls: list[bool] = []

    def fake_adb(*args: str, timeout: float = 5.0) -> subprocess.CompletedProcess[str]:
        tokens = " ".join(args).split()
        if "service" in tokens and "call" in tokens and "audio" in tokens:
            tx = int(tokens[tokens.index("audio") + 1])
            # isMasterMute (tx 6) returns Parcel(00000000 00000001) when True else 00000000 00000000
            if tx == mute_mod.DEFAULT_TX_IS_MASTER_MUTE:
                val = 1 if master_muted["value"] else 0
                return subprocess.CompletedProcess(
                    args, 0, f"Result: Parcel(00000000 0000000{val}   '........')", ""
                )
            if tx == mute_mod.DEFAULT_TX_SET_MASTER_MUTE:
                flag = int(tokens[tokens.index("i32") + 1]) != 0
                master_muted["value"] = flag
                set_calls.append(flag)
                return subprocess.CompletedProcess(args, 0, "Result: Parcel(00000000    '....')", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    guard = mute_mod.AudioServiceMuteGuard(
        adb_runner=fake_adb,
        backend="master_mute",
        watchdog_seconds=30.0,
        verify_with_dumpsys=False,
    )
    try:
        r1 = guard.acquire_fast(reason="round1")
        assert r1.ok is True
        assert master_muted["value"] is True
        assert set_calls == [True]

        # Simulate Mico / Android externally clearing master mute while guard._active is still True!
        master_muted["value"] = False
        r2 = guard.acquire_fast(reason="round2_wake")
        assert r2.ok is True
        assert master_muted["value"] is True
        assert set_calls == [True, True]  # MUST re-assert setMasterMute(true)!
    finally:
        guard.release(reason="cleanup")


def test_wake_bridge_no_nameerror_and_round2_same_utterance_produces_our_tts(monkeypatch: pytest.MonkeyPatch) -> None:
    bridge = _load_script_module("device_wake_bridge_overnight", SCRIPTS_DIR / "device_wake_bridge.py")
    pb = _MockPhoneBoxServer().start()
    try:
        # Reset bridge globals cleanly
        bridge._in_call = False
        bridge._last_won = 0.0
        bridge._last_text = ""
        bridge._last_at = 0.0
        bridge._device_speech_active = False
        bridge._last_scroll_suppress_at = 0.0
        bridge._last_tts_play_at = 0.0
        bridge._last_tts_play_url = ""
        bridge._wake_epoch = 0
        bridge.PHONEBOX_API = pb.base_url
        bridge.PHONEBOX_ORB_PAGE = DEFAULT_ORB_PAGE_ID
        bridge.PHONEBOX_HOME_PAGE = "1"
        bridge._active_asr_mode = bridge.ASR_MODE_OFFICIAL_INTERCEPT
        bridge._active_ui_mode = bridge.UI_MODE_PHONEBOX_PAGE

        adb_calls: list[tuple[str, ...]] = []
        orb_calls: list[dict[str, Any]] = []
        chat_calls: list[str] = []
        tts_done_calls: list[str] = []
        mute_events: list[str] = []

        class _Res:
            def __init__(self, ok: bool = True) -> None:
                self.ok = ok
                self.backend_used = "master_mute"
                self.detail = "stub_ok"

        class StubGuard:
            def __init__(self) -> None:
                self._active = False

            def acquire(self, *, reason: str = "") -> _Res:
                self._active = True
                mute_events.append(f"acquire:{reason}")
                return _Res(True)

            def acquire_fast(self, *, reason: str = "") -> _Res:
                self._active = True
                mute_events.append(f"acquire_fast:{reason}")
                return _Res(True)

            def bump_watchdog(self, *, reason: str = "") -> bool:
                mute_events.append(f"bump:{reason}")
                return True

            def release(self, *, reason: str = "") -> _Res:
                self._active = False
                mute_events.append(f"release:{reason}")
                return _Res(True)

        stub_guard = StubGuard()
        monkeypatch.setattr(bridge, "get_mute_guard", lambda: stub_guard)
        monkeypatch.setattr(
            bridge,
            "adb",
            lambda *args: (adb_calls.append(tuple(args)), subprocess.CompletedProcess(args, 0, "", ""))[1],
        )
        monkeypatch.setattr(
            bridge,
            "set_orb",
            lambda state, caption="", **kw: orb_calls.append({"state": state, "caption": caption, **kw}),
        )

        def fake_api_json(path: str, payload: dict[str, Any] | None = None, *, api_base: str | None = None) -> dict[str, Any]:
            if path == "/api/chat":
                chat_calls.append((payload or {})["text"])
                n = len(chat_calls)
                return {
                    "reply_text": f"第{n}轮我们的回答：讲一个足够长的新笑话。",
                    "audio_url": f"/api/audio/reply-{n}.wav",
                    "audio_duration_ms": 4200,
                }
            if path == "/api/orb/tts-done":
                tts_done_calls.append(str((payload or {}).get("reason", "")))
                return {"ok": True}
            return {"ok": True}

        monkeypatch.setattr(bridge, "api_json", fake_api_json)

        # ---- Round 1: ARB_WON -> switches PhoneBox to laoai-orb -> ScrollText/Speak MUST NOT crash! ----
        arb_line = "04-17 21:46:29.500 I MICO.speech: from(1)=MDSPPECH WAKEUP_NORMAL"
        assert bridge.process_logcat_line(
            arb_line,
            asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        ) is None
        assert pb.goto_calls[-1]["page"] == DEFAULT_ORB_PAGE_ID

        # Native ScrollTextActivity & SpeechSynthesizer.Speak previously threw NameError (_last_scroll_suppress_at)!
        scroll_line = "04-17 21:46:33.100 I ActivityManager: START u0 {cmp=com.xiaomi.mico/.ScrollTextActivity}"
        speak_line = "04-17 21:46:33.200 I MICO.speech: SpeechSynthesizer.Speak start"
        res_scroll = bridge.process_logcat_line(
            scroll_line,
            asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert res_scroll != "error"
        res_speak = bridge.process_logcat_line(
            speak_line,
            asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert res_speak != "error"
        # Must NEVER inject KEYCODE_BACK (which previously dismissed our own UI!)
        assert not any("KEYCODE_BACK" in call for call in adb_calls)

        # Round 1 official ASR arrives -> triggers OUR /api/chat and KioskKeepAliveService ACTION_PLAY_TTS
        asr_line = '12-05 21:46:33.400 1234 5678 I MICO.speech: MSG_ASR_FINAL_RESULT {"text":"讲个笑话"}'
        res_asr1 = bridge.process_logcat_line(
            asr_line,
            asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert res_asr1 == "asr_dispatched"
        assert chat_calls == ["讲个笑话"]
        # In phonebox_page mode, TTS goes to KioskKeepAliveService without launching lx04onebot/.MainActivity over PhoneBox!
        assert any("KioskKeepAliveService" in " ".join(c) and "ACTION_PLAY_TTS" in " ".join(c) for c in adb_calls)
        assert not any("lx04onebot/.MainActivity" in " ".join(c) for c in adb_calls)

        # Round 1 duplicate ASR echo within same wake turn -> deduped
        res_dup = bridge.process_logcat_line(
            asr_line,
            asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert res_dup == "asr_dispatched"
        assert len(chat_calls) == 1  # deduped inside same turn

        # ---- Round 1 TTS completes -> calls /api/orb/tts-done and schedules hangup ----
        tts_done_line = "04-17 21:46:40.000 I Lx04WakeSpeech: tts_play completed url=http://127.0.0.1:8875/api/audio/reply-1.wav"
        res_tts = bridge.process_logcat_line(
            tts_done_line,
            asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert res_tts == "completed_hangup"
        # Wait briefly if /api/orb/tts-done was dispatched on a daemon thread
        for _ in range(20):
            if tts_done_calls:
                break
            time.sleep(0.05)
        assert len(tts_done_calls) >= 1

        # Simulate hangup executing -> returns PhoneBox to home page "1" and orb to idle
        bridge.hangup_to_standby(use_adb=True, api_base="http://127.0.0.1:8875", force=True)
        assert pb.goto_calls[-1]["page"] == "1"
        assert orb_calls[-1]["state"] == "idle"

        # ---- Round 2: Wake AGAIN 10s later from stuck/orb state with the EXACT SAME utterance "讲个笑话" ----
        # Simulate stuck state (_device_speech_active=True, _in_call=True, _last_text="讲个笑话", within 45s dedup window)
        bridge._last_won = time.time() - 10.0
        bridge._device_speech_active = True
        bridge._in_call = True
        bridge._last_text = "讲个笑话"
        bridge._last_at = time.time() - 5.0

        # New ARB_WON MUST clear _last_text / _device_speech_active and re-acquire mute!
        bridge.process_logcat_line(
            arb_line,
            asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert bridge._last_text == ""
        assert bridge._device_speech_active is False
        assert pb.goto_calls[-1]["page"] == DEFAULT_ORB_PAGE_ID

        # Round 2 SAME utterance "讲个笑话" within 45s MUST produce OUR 2nd chat + 2nd TTS!
        bridge.process_logcat_line(
            asr_line,
            asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert len(chat_calls) == 2
        assert orb_calls[-1]["state"] == "speaking"
        assert "第2轮" in orb_calls[-1]["caption"]
        assert orb_calls[-1]["audio_url"] == "/api/audio/reply-2.wav"
    finally:
        bridge._cancel_hangup_timer()
        bridge._cancel_post_tts_unmute_timer()
        bridge._cancel_warm_timer()
        pb.close()


# ---------------------------------------------------------------------------
# A.1, A.2, A.3, A.4, B.3: Static UI & Android Shell Contract Guardrails
# ---------------------------------------------------------------------------


def test_web_ui_and_android_shell_overnight_contracts() -> None:
    app_css = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
    fallback_css = (STATIC_DIR / "aora-fallback.css").read_text(encoding="utf-8")
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    wizard_html = (STATIC_DIR / "phonebox-settings.html").read_text(encoding="utf-8")

    # A.1: Scroll box + rounded-corner safe margins + collapsing question + no ghost mono caption
    assert 'id="orbAiScrollBox"' in index_html
    assert ".orb-ai-scroll-box" in app_css
    assert "#orbStage.has-dialog-captions #orbMonoCaption" in app_css
    assert "is-question-collapsed" in app_js

    # A.2: Fixed IIFE poll bug (never checks undefined window.renderOrbView) + alive eyes/mouth
    assert "typeof window.renderOrbView" not in app_js
    assert "window.Lx04WebApp.setOrbState" in app_js
    assert "fallback-blink" in fallback_css
    assert ".fallback-mouth" in fallback_css

    # A.4: No fake listening-fallback animation, no height:100%!important breaking scaleY
    assert "listening-fallback" not in app_js
    assert "startSpectrumPlayback" in app_js
    assert "visibility: hidden" not in fallback_css

    # B.3 & B.4: Orthogonal axes live in PhoneBox wizard; legacy /settings tab removed from index
    assert 'id="axWake"' in wizard_html
    assert 'id="axDialogue"' in wizard_html
    assert 'data-tab="status"' not in index_html
    assert 'id="tab-settings"' not in index_html
    assert "body.device-shell #settingsForm" in app_css

    # Android Java/XML contracts
    gate_java = (ANDROID_SRC / "LocalAudioGate.java").read_text(encoding="utf-8")
    assert "queryMasterMute" in gate_java  # re-checks actual mute state on re-entry

    helper_java = (ANDROID_SRC / "WakeSpeechHelper.java").read_text(encoding="utf-8")
    assert "abandonAudioFocusLocked" in helper_java
    assert "startTtsSpectrumSync" in helper_java
    assert "postTtsDoneAsync" in helper_java
    assert "playExternalTtsService" in helper_java
    assert "scheduleAutoStandbyAfterTts" in helper_java

    keepalive_java = (ANDROID_SRC / "KioskKeepAliveService.java").read_text(encoding="utf-8")
    assert "ACTION_PLAY_TTS" in keepalive_java
    assert "playExternalTtsService" in keepalive_java

    main_java = (ANDROID_SRC / "MainActivity.java").read_text(encoding="utf-8")
    assert ":8875" in main_java
    assert "switchToOrbForTts" in main_java
    assert "scheduleAutoStandbyAfterTts" in main_java

    layout_xml = (ANDROID_RES / "layout" / "activity_main.xml").read_text(encoding="utf-8")
    assert 'android:visibility="gone"' in layout_xml  # no corner settings gear on 4-inch speaker


def test_phonebox_sync_cli_install_probe_goto_and_export_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pb = _MockPhoneBoxServer().start()
    sync_mod = _load_script_module("phonebox_sync_overnight", SCRIPTS_DIR / "phonebox_sync.py")
    try:
        out_json = tmp_path / "laoai-orb.json"
        rc = sync_mod.main(
            [
                "--phonebox-url",
                pb.base_url,
                "--lx04-url",
                "http://127.0.0.1:8875",
                "--export-json",
                str(out_json),
            ]
        )
        assert rc == 0
        exported = json.loads(out_json.read_text(encoding="utf-8"))
        assert exported["phonebox"] == "pages"
        assert exported["pages"][0]["id"] == DEFAULT_ORB_PAGE_ID

        rc = sync_mod.main(
            [
                "--phonebox-url",
                pb.base_url,
                "--lx04-url",
                "http://127.0.0.1:8875",
                "--install",
                "--goto",
                DEFAULT_ORB_PAGE_ID,
            ]
        )
        assert rc == 0
        assert pb.put_count == 1
        assert pb.goto_calls[-1]["page"] == DEFAULT_ORB_PAGE_ID

        capsys.readouterr()
        rc = sync_mod.main(["--phonebox-url", pb.base_url, "--probe"])
        assert rc == 0
        probe_out = json.loads(capsys.readouterr().out)
        assert probe_out["reachable"] is True
        assert probe_out["orb_page_installed"] is True
    finally:
        pb.close()
