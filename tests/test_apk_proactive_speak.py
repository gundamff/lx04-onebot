"""Tests for Speaker APK proactive LAN HTTP API (:8876), host-assist callbacks, and bridge harmony.

Covers:
1. Host internal assist endpoints (/api/internal/apk/tts, /api/internal/apk/orb, /api/orb/tts-done)
   preserving default MiMo voice ('茉莉'), custom-html-only PhoneBox page, idleSec>=300,
   minDwellSec=0, switchCountdownSec=0, and keep_orb returnTimer guard.
2. Live JVM integration test compiling and running the ACTUAL APK pure-Java SpeakerHttpServer,
   ProactiveSpeakCoordinator, HostAssistClient, SpeakerApiContract, and MiniJson over real TCP
   against a live PreviewRuntime (:8875) + mock PhoneBox (:8765) driven by SpeakerApkClient.
3. device_wake_bridge proactive harmony (cancelling hangup/cooldown timers; never remuting or
   blocking official alarms/reminders after proactive speak, preserving aeed8ba).
4. APK packaging guardrails (empty Gradle dependencies, port 8876 != 8765/8875, preserved Intents,
   README contract documentation).
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.phonebox import (
    DEFAULT_ORB_PAGE_ID,
    build_custom_html_orb_snippet,
)
from lx04_onebot.speaker_client import (
    DEFAULT_SPEAKER_APK_PORT,
    SpeakerApkClient,
    normalize_speaker_base_url,
)
from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
APK_APP_DIR = REPO_ROOT / "device" / "android-webview-kiosk" / "app"
APK_JAVA_DIR = APK_APP_DIR / "src" / "main" / "java" / "io" / "github" / "gundamff" / "lx04onebot"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge  # noqa: E402
import lx04_audio_mute  # noqa: E402


def _http_raw(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, dict(resp.headers.items()), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read().decode("utf-8", errors="replace")


def _find_jdk_tools() -> tuple[str, str] | None:
    """Locate javac and java executables for compiling & running pure-Java APK server tests."""
    candidates: list[Path] = []
    env_home = os.environ.get("JAVA_HOME", "").strip()
    if env_home:
        candidates.append(Path(env_home) / "bin")
    for fixed in (
        Path(r"D:\Program Files\Java\bin"),
        Path(r"D:\.jdks\corretto-18.0.2\bin"),
    ):
        if fixed.is_dir():
            candidates.append(fixed)
    ext = ".exe" if os.name == "nt" else ""
    for bin_dir in candidates:
        javac = bin_dir / f"javac{ext}"
        java = bin_dir / f"java{ext}"
        if javac.is_file() and java.is_file():
            return str(javac), str(java)
    javac_path = shutil.which("javac")
    java_path = shutil.which("java")
    if javac_path and java_path:
        return javac_path, java_path
    return None


class _MockPhoneBoxServer:
    """Lightweight HTTP mock of official PhoneBox PC Agent (:8765) for end-to-end verification."""

    def __init__(self, *, initial_idle_sec: int = 15, min_dwell: int = 15, countdown: int = 3) -> None:
        self.settings: dict[str, Any] = {
            "display": {
                "minDwellSec": min_dwell,
                "switchCountdownSec": countdown,
            },
            "pages": [
                {"id": "home", "title": "首页", "idleSec": 0, "widgets": []},
                {
                    "id": DEFAULT_ORB_PAGE_ID,
                    "title": "老爱表情球",
                    "idleSec": initial_idle_sec,
                    "widgets": [
                        {
                            "id": "laoai-orb-widget",
                            "type": "html",
                            "options": {
                                "url": "",
                                "html": "<div>custom-html-only</div>",
                                "transparent": True,
                            },
                        }
                    ],
                },
            ],
        }
        self.put_calls: list[dict[str, Any]] = []
        self.goto_calls: list[dict[str, Any]] = []
        self.push_calls: list[dict[str, Any]] = []
        self.fail_requests: bool = False
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def _make_handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, code: int, obj: dict[str, Any]) -> None:
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _read_json(self) -> dict[str, Any]:
                n = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(n) if n > 0 else b""
                return json.loads(raw.decode("utf-8")) if raw else {}

            def do_GET(self) -> None:  # noqa: N802
                if parent.fail_requests:
                    self._send_json(503, {"error": "phonebox down"})
                    return
                if self.path.split("?", 1)[0] == "/api/settings":
                    self._send_json(200, parent.settings)
                    return
                self._send_json(404, {"error": "not found"})

            def do_PUT(self) -> None:  # noqa: N802
                if parent.fail_requests:
                    self._send_json(503, {"error": "phonebox down"})
                    return
                if self.path.split("?", 1)[0] == "/api/settings":
                    body = self._read_json()
                    parent.settings = body
                    parent.put_calls.append(body)
                    self._send_json(200, {"ok": True})
                    return
                self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                if parent.fail_requests:
                    self._send_json(503, {"error": "phonebox down"})
                    return
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query)
                body = self._read_json()
                if path.startswith("/api/goto/"):
                    page = urllib.parse.unquote(path[len("/api/goto/") :])
                    cd = int((qs.get("countdown") or ["0"])[0])
                    parent.goto_calls.append({"page": page, "countdown": cd})
                    self._send_json(200, {"ok": True, "page": page, "countdown": cd})
                    return
                if path.startswith("/api/push/"):
                    key = urllib.parse.unquote(path[len("/api/push/") :])
                    parent.push_calls.append({"key": key, "payload": body})
                    self._send_json(200, {"ok": True, "key": key})
                    return
                self._send_json(404, {"error": "not found"})

        return _Handler

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=3)


def _create_test_host_server(tmp_path: Path, phonebox_url: str) -> tuple[Any, PreviewRuntime, str, threading.Thread]:
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    runtime.config = replace(
        runtime.config,
        tts=replace(
            runtime.config.tts,
            provider="wav_fallback",
            output_dir=str(tmp_path / "audio_cache"),
            play_audio=False,
        ),
        phonebox=replace(
            runtime.config.phonebox,
            enabled=True,
            agent_url=phonebox_url,
            orb_page_id=DEFAULT_ORB_PAGE_ID,
            home_page="home",
            idle_return_seconds=120,
        ),
    )
    server = create_web_server(runtime, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, runtime, base, thread


# ---------------------------------------------------------------------------
# 1. Host internal assist endpoints + Custom HTML keep_orb guard
# ---------------------------------------------------------------------------


def test_host_internal_apk_assist_tts_and_orb_preserve_custom_html_and_default_voice(tmp_path: Path) -> None:
    """Host internal assist callbacks synthesize WAV without mutating default MiMo voice & drive PhoneBox safely."""
    pb = _MockPhoneBoxServer(initial_idle_sec=15, min_dwell=15, countdown=3)
    server, runtime, host_base, thread = _create_test_host_server(tmp_path, pb.base_url)
    try:
        # Default MiMo voice guardrail untouched
        assert runtime.config.tts.mimo_voice == "茉莉"
        assert runtime.config.tts.mimo_model == "mimo-v2.5-tts"

        # 1. POST /api/internal/apk/orb enforces minDwell=0, switchCountdown=0, idleSec>=300, custom-html-only
        code, _, raw = _http_raw(
            f"{host_base}/api/internal/apk/orb",
            method="POST",
            body=json.dumps(
                {
                    "state": "thinking",
                    "subtitle": "准备播报提醒…",
                    "user_text": "AstrBot 提醒",
                    "keep_orb": True,
                    "goto_orb": True,
                    "thinking_stage": "synthesizing",
                    "thinking_detail": "正在合成语音…",
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        assert code == 200
        orb_resp = json.loads(raw)
        assert orb_resp["ok"] is True
        assert orb_resp["internal_assist"] is True
        assert orb_resp["phonebox_goto"] is True
        assert orb_resp["phonebox_push"] is True
        assert orb_resp["orb"]["keep_orb"] is True
        assert orb_resp["orb"]["orb_state"] == "thinking"

        assert len(pb.put_calls) == 1
        assert pb.settings["display"]["minDwellSec"] == 0
        assert pb.settings["display"]["switchCountdownSec"] == 0
        orb_page = next(p for p in pb.settings["pages"] if p["id"] == DEFAULT_ORB_PAGE_ID)
        assert orb_page["idleSec"] >= 300
        assert orb_page["widgets"][0]["options"]["url"] == ""
        assert orb_page["widgets"][0]["options"]["html"] == "<div>custom-html-only</div>"
        assert pb.goto_calls[-1] == {"page": DEFAULT_ORB_PAGE_ID, "countdown": 0}
        assert pb.push_calls[-1]["key"] == "laoai"
        assert pb.push_calls[-1]["payload"]["keep_orb"] is True

        # 2. POST /api/internal/apk/tts produces playable WAV + cached spectrum with play_audio=False
        code, _, raw = _http_raw(
            f"{host_base}/api/internal/apk/tts",
            method="POST",
            body=json.dumps({"text": "下午三点了，记得喝水。"}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        assert code == 200
        tts_resp = json.loads(raw)
        assert tts_resp["ok"] is True
        assert tts_resp["internal_assist"] is True
        assert tts_resp["audio_url"].startswith("/api/audio/")
        assert tts_resp["audio_duration_ms"] > 0

        # Audio file and spectrum endpoint are immediately servable for LX04 MediaPlayer & Custom HTML
        a_code, _, _ = _http_raw(f"{host_base}{tts_resp['audio_url']}")
        assert a_code == 200
        s_code, _, s_raw = _http_raw(f"{host_base}{tts_resp['audio_spectrum_url']}")
        assert s_code == 200
        spec = json.loads(s_raw)
        assert len(spec.get("frames") or []) > 0

        # 3. Empty text rejected with 400
        bad_code, _, _ = _http_raw(
            f"{host_base}/api/internal/apk/tts",
            method="POST",
            body=b'{"text":"   "}',
            headers={"Content-Type": "application/json"},
        )
        assert bad_code == 400

        # 4. POST /api/orb/tts-done with push_phonebox=True clears keep_orb & pushes idle to PhoneBox
        pb.push_calls.clear()
        code, _, raw = _http_raw(
            f"{host_base}/api/orb/tts-done",
            method="POST",
            body=json.dumps({"audio_url": tts_resp["audio_url"], "reason": "proactive_tts_completed", "push_phonebox": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert code == 200
        done_snap = json.loads(raw)
        assert done_snap["keep_orb"] is False
        assert done_snap["tts_active"] is False
        assert len(pb.push_calls) == 1
        assert pb.push_calls[-1]["payload"]["keep_orb"] is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        pb.close()


def test_host_internal_apk_tts_uses_mimo_default_moli_voice_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When configured for mimo_tts, /api/internal/apk/tts preserves default model & voice ('茉莉')."""
    import base64
    import io
    import wave

    from lx04_onebot.tts import mimo_tts

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x10" * 1600)
    fake_wav = buf.getvalue()

    captured_payloads: list[dict[str, Any]] = []

    class _FakeResp:
        status = 200

        def read(self) -> bytes:
            return json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "audio": {
                                    "data": base64.b64encode(fake_wav).decode("ascii"),
                                }
                            }
                        }
                    ]
                }
            ).encode("utf-8")

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    def _fake_urlopen(req: urllib.request.Request, timeout: float = 60.0) -> _FakeResp:
        captured_payloads.append(json.loads(req.data.decode("utf-8")))
        return _FakeResp()

    monkeypatch.setenv("MIMO_API_KEY", "unit-test-mimo-key-never-committed")
    monkeypatch.setattr(mimo_tts.urllib.request, "urlopen", _fake_urlopen)

    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    runtime.config = replace(
        runtime.config,
        tts=replace(
            runtime.config.tts,
            provider="mimo_tts",
            output_dir=str(tmp_path / "audio_cache"),
            play_audio=True,  # synthesize_tts_for_apk must force play_audio=False for host
        ),
    )
    res = runtime.synthesize_tts_for_apk("三点钟啦，喝口水吧。")
    assert res["ok"] is True
    assert res["tts_provider"] == "mimo_tts"
    assert res["audio_url"].startswith("/api/audio/tts_mimo_")
    assert res["audio_duration_ms"] > 0
    assert len(captured_payloads) == 1
    sent = captured_payloads[0]
    assert sent["model"] == "mimo-v2.5-tts"
    assert sent["audio"]["voice"] == "茉莉"
    assert sent["messages"][1]["content"] == "三点钟啦，喝口水吧。"


def test_custom_html_and_phonebox_orb_guard_keep_orb_against_premature_home_return() -> None:
    """Both PhoneBox Custom HTML snippet and phonebox-orb.html cancel returnTimer when keep_orb is true."""
    snippet = build_custom_html_orb_snippet("http://192.168.31.161:8875", home_page="home", idle_return_seconds=120)
    assert "keepOrbActive = !!s.keep_orb" in snippet
    assert "ttsActive || keepOrbActive" in snippet
    assert "!ttsActive && !keepOrbActive" in snippet

    orb_html = (REPO_ROOT / "src" / "lx04_onebot" / "web" / "static" / "phonebox-orb.html").read_text(encoding="utf-8")
    assert "state.keepOrb = !!snap.keep_orb" in orb_html
    assert "state.ttsActive || state.keepOrb" in orb_html
    assert "!state.ttsActive && !state.keepOrb" in orb_html


# ---------------------------------------------------------------------------
# 2. Live compiled Java SpeakerHttpServer + HostAssistClient end-to-end tests
# ---------------------------------------------------------------------------

_JVM_HARNESS_JAVA = r"""
package io.github.gundamff.lx04onebot;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

public final class SpeakerHttpServerTestHarness {
    public static void main(String[] args) throws Exception {
        String persistedUiUrl = args.length > 0 ? args[0] : "http://127.0.0.1:8875/orb";

        // 1. Assert port guardrails right inside JVM
        if (SpeakerApiContract.sanitizePort(8765) != 8876) throw new AssertionError("must reject 8765");
        if (SpeakerApiContract.sanitizePort(8875) != 8876) throw new AssertionError("must reject 8875");
        if (SpeakerApiContract.sanitizePort(8876) != 8876) throw new AssertionError("must accept 8876");
        if (SpeakerApiContract.sanitizePort(9001) != 9001) throw new AssertionError("must accept 9001");
        if (SpeakerApiContract.sanitizePort(80) != 8876) throw new AssertionError("must reject <1024");

        // 1b. Assert host-origin derivation derives caller LAN IP :8875 when persisted ui_url is loopback
        List<String> derived = SpeakerApiContract.resolveHostOriginCandidates(
                null, "http://127.0.0.1:8875/orb", "192.168.31.161"
        );
        if (derived.size() != 2
                || !"http://127.0.0.1:8875".equals(derived.get(0))
                || !"http://192.168.31.161:8875".equals(derived.get(1))) {
            throw new AssertionError("unexpected derived candidates: " + derived);
        }

        final List<String> events = Collections.synchronizedList(new ArrayList<String>());
        final boolean[] audioMuted = new boolean[]{true};
        final boolean[] playbackActive = new boolean[]{false};
        final Runnable[] pendingFinish = new Runnable[]{null};
        final int[] boundPort = new int[]{0};

        ProactiveSpeakCoordinator.DeviceBridge spy = new ProactiveSpeakCoordinator.DeviceBridge() {
            @Override public String getAppName() { return "\u8001\u7231\u684c\u9762"; }
            @Override public String getPackageName() { return "io.github.gundamff.lx04onebot"; }
            @Override public String getVersionName() { return "0.1.0-test"; }
            @Override public String getPersistedUiUrl() { return persistedUiUrl; }
            @Override public int getHttpPort() { return boundPort[0]; }
            @Override public boolean isPhoneBoxInstalled() { return true; }
            @Override public boolean isAudioMuted() { return audioMuted[0]; }
            @Override public boolean isTtsPlaybackActive() { return playbackActive[0]; }

            @Override
            public void restoreAudioGate(String reason) {
                audioMuted[0] = false;
                events.add("restoreAudioGate:" + reason);
            }

            @Override
            public void wakeScreenBestEffort() {
                events.add("wakeScreen");
            }

            @Override
            public void bringPhoneBoxToFrontBestEffort() {
                events.add("bringPhoneBoxToFront");
            }

            @Override
            public void showLegacyOrbFallback(String state, String subtitle, String userText, String audioUrl) {
                events.add("fallback:" + state + ":" + (audioUrl == null ? "" : audioUrl));
            }

            @Override
            public boolean playStreamAlarmTts(String hostOrigin, String audioUrl, Runnable onFinished) {
                playbackActive[0] = true;
                pendingFinish[0] = onFinished;
                events.add("playStreamAlarm:" + audioUrl);
                return true;
            }

            @Override
            public void stopPlayback() {
                playbackActive[0] = false;
                pendingFinish[0] = null;
                events.add("stopPlayback");
            }

            @Override public void logInfo(String message) { events.add("log:" + message); }
            @Override public void logWarn(String message) { events.add("warn:" + message); }
        };

        ProactiveSpeakCoordinator coordinator = new ProactiveSpeakCoordinator(spy, new HostAssistClient());
        SpeakerHttpServer server = new SpeakerHttpServer("127.0.0.1", 0, coordinator, null);
        server.start();
        boundPort[0] = server.getPort();
        System.out.println("READY " + boundPort[0]);
        System.out.flush();

        BufferedReader br = new BufferedReader(new InputStreamReader(System.in, "UTF-8"));
        String line;
        while ((line = br.readLine()) != null) {
            line = line.trim();
            if ("EVENTS".equals(line)) {
                List<String> snap;
                synchronized (events) {
                    snap = new ArrayList<String>(events);
                }
                System.out.println("EVENTS_JSON " + MiniJson.stringify(snap));
                System.out.flush();
            } else if ("CLEAR".equals(line)) {
                events.clear();
                System.out.println("CLEARED");
                System.out.flush();
            } else if ("MUTE".equals(line)) {
                audioMuted[0] = true;
                System.out.println("MUTED");
                System.out.flush();
            } else if ("FINISH_TTS".equals(line)) {
                Runnable r = pendingFinish[0];
                pendingFinish[0] = null;
                playbackActive[0] = false;
                if (r != null) {
                    r.run();
                }
                System.out.println("FINISHED_TTS");
                System.out.flush();
            } else if ("QUIT".equals(line)) {
                break;
            }
        }
        server.stop();
    }
}
"""


def test_compiled_java_apk_http_server_end_to_end(tmp_path: Path) -> None:
    """Compile and run the REAL APK Java SpeakerHttpServer over TCP against live host assist & mock PhoneBox."""
    jdk = _find_jdk_tools()
    if jdk is None:
        pytest.skip("JDK (javac/java) not available on PATH or JAVA_HOME")
    javac_bin, java_bin = jdk

    classes_dir = tmp_path / "jvm_classes"
    harness_src_dir = tmp_path / "harness_src" / "io" / "github" / "gundamff" / "lx04onebot"
    classes_dir.mkdir(parents=True, exist_ok=True)
    harness_src_dir.mkdir(parents=True, exist_ok=True)
    harness_file = harness_src_dir / "SpeakerHttpServerTestHarness.java"
    harness_file.write_text(_JVM_HARNESS_JAVA, encoding="utf-8")

    java_sources = [
        str(APK_JAVA_DIR / "MiniJson.java"),
        str(APK_JAVA_DIR / "SpeakerApiContract.java"),
        str(APK_JAVA_DIR / "NativeXiaoaiHandoff.java"),
        str(APK_JAVA_DIR / "HostAssistClient.java"),
        str(APK_JAVA_DIR / "ProactiveSpeakCoordinator.java"),
        str(APK_JAVA_DIR / "SpeakerHttpServer.java"),
        str(harness_file),
    ]
    compile_res = subprocess.run(
        [javac_bin, "-encoding", "UTF-8", "-d", str(classes_dir), *java_sources],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert compile_res.returncode == 0, f"javac failed:\n{compile_res.stdout}\n{compile_res.stderr}"

    pb = _MockPhoneBoxServer(initial_idle_sec=15, min_dwell=15, countdown=3)
    host_srv, runtime, host_base, host_thread = _create_test_host_server(tmp_path, pb.base_url)
    proc = subprocess.Popen(
        [
            java_bin,
            "-Dfile.encoding=UTF-8",
            "-cp",
            str(classes_dir),
            "io.github.gundamff.lx04onebot.SpeakerHttpServerTestHarness",
            f"{host_base}/orb",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    assert proc.stdin is not None and proc.stdout is not None

    def _cmd(cmd: str) -> str:
        proc.stdin.write(cmd + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        assert line, f"JVM harness exited unexpectedly: {proc.stderr.read() if proc.stderr else ''}"
        return line.strip()

    def _events() -> list[str]:
        out = _cmd("EVENTS")
        assert out.startswith("EVENTS_JSON "), out
        return json.loads(out[len("EVENTS_JSON ") :])

    try:
        ready = proc.stdout.readline().strip()
        assert ready.startswith("READY "), f"Harness failed to start: {ready} / {proc.stderr.read() if proc.stderr else ''}"
        apk_port = int(ready.split(" ", 1)[1])
        apk_base = f"http://127.0.0.1:{apk_port}"
        client = SpeakerApkClient(apk_base, timeout=15.0)

        # 1. GET /v1/health
        health = client.health()
        assert health["ok"] is True
        assert health["app"] == "老爱桌面"
        assert health["package"] == "io.github.gundamff.lx04onebot"
        assert health["port"] == apk_port
        assert health["host_origin"] == host_base
        assert health["speaking"] is False
        assert health["audio_muted"] is True
        assert "POST /v1/speak" in health["endpoints"]

        # 2. POST /v1/show-orb immediately pulls up PhoneBox laoai-orb and fixes PhoneBox display/idleSec
        show_res = client.show_orb(
            state="thinking",
            subtitle="正在准备提醒…",
            user_text="AstrBot 提醒",
            keep_orb=True,
        )
        assert show_res["ok"] is True
        assert show_res["orb_state"] == "thinking"
        assert show_res["keep_orb"] is True
        assert show_res["phonebox_goto"] is True
        assert show_res["phonebox_push"] is True
        assert show_res["fallback_activity"] is False
        assert pb.settings["display"]["minDwellSec"] == 0
        assert pb.settings["display"]["switchCountdownSec"] == 0
        orb_pg = next(p for p in pb.settings["pages"] if p["id"] == DEFAULT_ORB_PAGE_ID)
        assert orb_pg["idleSec"] >= 300
        assert orb_pg["widgets"][0]["options"]["url"] == ""
        assert pb.goto_calls[-1] == {"page": DEFAULT_ORB_PAGE_ID, "countdown": 0}
        ev = _events()
        assert "wakeScreen" in ev
        assert "bringPhoneBoxToFront" in ev
        assert not any(e.startswith("fallback:") for e in ev)

        # 3. POST /v1/speak with text ONLY -> orb thinking(synthesizing) -> host TTS -> unmute -> orb speaking -> STREAM_ALARM
        _cmd("CLEAR")
        _cmd("MUTE")
        pb.goto_calls.clear()
        pb.push_calls.clear()

        speak_res = client.speak(
            "下午三点了，记得起身喝口水。",
            user_text="AstrBot 提醒",
            reply_text="下午三点了，记得起身喝口水。",
            keep_orb=True,
            source="astrbot",
        )
        assert speak_res["ok"] is True
        assert speak_res["tts_synthesized"] is True
        assert speak_res["stream"] == "STREAM_ALARM"
        assert speak_res["playback_started"] is True
        assert speak_res["phonebox_goto"] is True
        assert speak_res["phonebox_push"] is True
        assert speak_res["fallback_activity"] is False
        assert speak_res["audio_url"].startswith(f"{host_base}/api/audio/")
        assert speak_res["audio_duration_ms"] > 0

        # Confirm the synthesized audio URL is actually a valid RIFF WAV
        with urllib.request.urlopen(speak_res["audio_url"], timeout=5) as wav_resp:
            assert wav_resp.status == 200
            wav_bytes = wav_resp.read()
            assert wav_bytes[:4] == b"RIFF"

        # Confirm orb transitioned thinking(synthesizing) -> speaking (never premature idle)
        push_states = [p["payload"]["orb_state"] for p in pb.push_calls if p["key"] == "laoai"]
        assert push_states[0] == "thinking"
        assert push_states[-1] == "speaking"
        assert pb.push_calls[-1]["payload"]["caption_ai"] == "下午三点了，记得起身喝口水。"
        assert pb.push_calls[-1]["payload"]["caption_user"] == "AstrBot 提醒"
        assert pb.push_calls[-1]["payload"]["keep_orb"] is True

        # Confirm unmute happened strictly BEFORE STREAM_ALARM playback started!
        ev = _events()
        unmute_idx = ev.index("restoreAudioGate:proactive_speak_unmute")
        play_idx = next(i for i, e in enumerate(ev) if e.startswith("playStreamAlarm:"))
        assert unmute_idx < play_idx

        # Health now reflects unmuted & speaking
        h2 = client.health()
        assert h2["speaking"] is True
        assert h2["audio_muted"] is False
        assert h2["orb_state"] == "speaking"

        # Simulate MediaPlayer completion -> restores audio gate & notifies host tts-done + PhoneBox idle
        pb.push_calls.clear()
        assert _cmd("FINISH_TTS") == "FINISHED_TTS"
        ev_done = _events()
        assert "restoreAudioGate:proactive_speak_done" in ev_done
        assert len(pb.push_calls) == 1
        assert pb.push_calls[-1]["payload"]["orb_state"] == "idle"
        assert pb.push_calls[-1]["payload"]["keep_orb"] is False
        assert pb.push_calls[-1]["payload"]["tts_active"] is False

        # 4. POST /v1/speak with pre-synthesized audio_url (DSH Tavern style) skips host TTS synthesis
        _cmd("CLEAR")
        pb.goto_calls.clear()
        pb.push_calls.clear()
        direct_audio = speak_res["audio_url"]
        dsh_res = client.speak(
            audio_url=direct_audio,
            reply_text="欢迎回到酒馆！",
            user_text="DSH 酒馆",
            keep_orb=True,
            state="speaking",
            source="dsh",
        )
        assert dsh_res["ok"] is True
        assert dsh_res["tts_synthesized"] is False
        assert dsh_res["audio_url"] == direct_audio
        assert dsh_res["playback_started"] is True
        assert dsh_res["phonebox_goto"] is True

        # 5. POST /v1/stop interrupts playback and clears keep_orb
        stop_res = client.stop()
        assert stop_res["ok"] is True
        assert stop_res["speaking"] is False
        assert stop_res["orb_state"] == "idle"
        assert "stopPlayback" in _events()
        assert "restoreAudioGate:proactive_stop" in _events()

        # 6. POST /v1/speak with keep_orb=False plays audio without switching PhoneBox page
        _cmd("CLEAR")
        pb.goto_calls.clear()
        bg_res = client.speak(
            audio_url=direct_audio,
            keep_orb=False,
            source="background_alert",
        )
        assert bg_res["ok"] is True
        assert bg_res["keep_orb"] is False
        assert bg_res["phonebox_goto"] is False
        assert pb.goto_calls == []
        assert any(e.startswith("playStreamAlarm:") for e in _events())

        # 7. PhoneBox unreachable fallback -> falls back cleanly to MainActivity orb & still unmutes
        _cmd("CLEAR")
        pb.fail_requests = True
        fb_res = client.speak(
            audio_url=direct_audio,
            reply_text="离线降级播报",
            keep_orb=True,
        )
        assert fb_res["ok"] is True
        assert fb_res["phonebox_goto"] is False
        assert fb_res["fallback_activity"] is True
        ev_fb = _events()
        assert "restoreAudioGate:proactive_speak_unmute" in ev_fb
        assert any(e.startswith("fallback:speaking:") for e in ev_fb)
        pb.fail_requests = False

        # 8. HTTP error & CORS contract checks
        code, hdrs, _ = _http_raw(f"{apk_base}/v1/speak", method="OPTIONS")
        assert code == 204
        assert hdrs.get("Access-Control-Allow-Origin") == "*"

        code, _, raw = _http_raw(
            f"{apk_base}/v1/speak",
            method="POST",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        assert code == 400
        assert json.loads(raw)["ok"] is False

        code, _, _ = _http_raw(
            f"{apk_base}/v1/speak",
            method="POST",
            body=b'{"audio_url":"javascript:alert(1)"}',
            headers={"Content-Type": "application/json"},
        )
        assert code == 400

        code, _, _ = _http_raw(
            f"{apk_base}/v1/speak",
            method="POST",
            body=b"{not-valid-json",
            headers={"Content-Type": "application/json"},
        )
        assert code == 400

        code, _, _ = _http_raw(f"{apk_base}/v1/speak", method="GET")
        assert code == 405

        code, _, _ = _http_raw(f"{apk_base}/v1/does-not-exist", method="GET")
        assert code == 404
    finally:
        try:
            proc.stdin.write("QUIT\n")
            proc.stdin.flush()
        except Exception:
            pass
        proc.wait(timeout=5)
        host_srv.shutdown()
        host_srv.server_close()
        host_thread.join(timeout=3)
        pb.close()


# ---------------------------------------------------------------------------
# 3. device_wake_bridge proactive harmony & aeed8ba alarm policy preservation
# ---------------------------------------------------------------------------


def test_wake_bridge_proactive_speak_cancels_hangup_and_never_mutes_official_alarms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Proactive APK announcements share hangup guards and never trigger tts_done_remute or PLAY_AUDIO ignore."""
    adb_cmds: list[str] = []
    scheduled_hangups: list[dict[str, Any]] = []
    mute_events: list[str] = []

    class _StubGuard:
        def __init__(self) -> None:
            self._active = False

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

        def release(self, *, reason: str = "", force: bool = False) -> bool:
            self._active = False
            mute_events.append(f"release:{reason}")
            return True

    stub = _StubGuard()
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: adb_cmds.append(" ".join(args)) or subprocess.CompletedProcess(args=["adb"], returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(device_wake_bridge, "get_mute_guard", lambda: stub)
    monkeypatch.setattr(device_wake_bridge, "_notify_server_tts_done", lambda **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_active_asr_mode", device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT)
    monkeypatch.setattr(
        device_wake_bridge,
        "_schedule_hangup",
        lambda delay_seconds=12.0, **kw: scheduled_hangups.append({"delay": delay_seconds, **kw}),
    )

    device_wake_bridge._cancel_hangup_timer()
    device_wake_bridge._cancel_post_tts_unmute_timer()
    device_wake_bridge.clear_official_alarm_state()
    device_wake_bridge._in_call = False
    device_wake_bridge._device_speech_active = False

    try:
        # 1. Proactive orb show cancels any active post-TTS cooldown and marks speech active
        device_wake_bridge._schedule_post_tts_unmute(5.0)
        assert device_wake_bridge._post_tts_unmute_timer is not None
        res1 = device_wake_bridge.handle_wake_speech_event(
            "proactive_orb show seq=1 state=thinking keep_orb=true",
            use_adb=True,
        )
        assert res1 == "active"
        assert device_wake_bridge._device_speech_active is True
        assert device_wake_bridge._post_tts_unmute_timer is None

        # 2. Proactive TTS completes with _in_call=False -> NO tts_done_remute, hangup uses keep_mute_for_phonebox=False
        res2 = device_wake_bridge.handle_wake_speech_event(
            "tts_play completed url=http://192.168.31.161:8875/api/audio/proactive.wav",
            use_adb=True,
        )
        assert res2 == "completed_hangup"
        assert mute_events == []
        assert not any("ACTION_AUDIO_MUTE" in c for c in adb_cmds)
        assert not any("micolauncher PLAY_AUDIO ignore" in c for c in adb_cmds)
        assert len(scheduled_hangups) == 1
        assert scheduled_hangups[0]["keep_mute_for_phonebox"] is False
    finally:
        device_wake_bridge._cancel_hangup_timer()
        device_wake_bridge._cancel_post_tts_unmute_timer()
        device_wake_bridge._in_call = False
        device_wake_bridge._device_speech_active = False


# ---------------------------------------------------------------------------
# 4. Packaging, client helper, and documentation guardrails
# ---------------------------------------------------------------------------


def test_speaker_client_url_normalization_and_apk_packaging_invariants() -> None:
    assert DEFAULT_SPEAKER_APK_PORT == 8876
    assert normalize_speaker_base_url("192.168.31.80") == "http://192.168.31.80:8876"
    assert normalize_speaker_base_url("http://192.168.31.80:8876/") == "http://192.168.31.80:8876"
    assert normalize_speaker_base_url("http://192.168.31.80:9001/v1/health") == "http://192.168.31.80:9001"
    with pytest.raises(ValueError):
        normalize_speaker_base_url("")

    # app/build.gradle keeps empty dependencies and port 8876
    build_gradle = (APK_APP_DIR / "build.gradle").read_text(encoding="utf-8")
    assert 'DEFAULT_API_HTTP_PORT", "8876"' in build_gradle
    deps_block = build_gradle.split("dependencies {", 1)[1].split("}", 1)[0]
    assert "implementation" not in deps_block
    assert "nanohttpd" not in build_gradle.lower()

    # KioskKeepAliveService wires SpeakerHttpServer while preserving ACTION_PLAY_TTS & ACTION_RETURN_TO_ORB
    keepalive_src = (APK_JAVA_DIR / "KioskKeepAliveService.java").read_text(encoding="utf-8")
    assert "SpeakerHttpServer" in keepalive_src
    assert "ProactiveSpeakCoordinator" in keepalive_src
    assert "ACTION_PLAY_TTS" in keepalive_src
    assert "ACTION_RETURN_TO_ORB" in keepalive_src
    assert "ACTION_CONFIGURE_API" in keepalive_src

    # README documents public APK contract on :8876, curl examples for AstrBot/DSH, and host-assist boundary
    readme = (REPO_ROOT / "device" / "android-webview-kiosk" / "README.md").read_text(encoding="utf-8")
    for token in (
        "8876",
        "/v1/health",
        "/v1/show-orb",
        "/v1/speak",
        "/v1/stop",
        "AstrBot",
        "DSH",
        "/api/internal/apk/tts",
        "/api/internal/apk/orb",
        "不是对外主契约",
    ):
        assert token in readme, f"Missing '{token}' in kiosk README.md"
