"""Tests for the unified host proactive channel (:8875 /api/proactive/*)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import load_config, save_config_toml
from lx04_onebot.web.runtime import PreviewRuntime
from lx04_onebot.web.server import create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]


def _http_req(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            raw = resp.read()
            ct = resp.headers.get("content-type", "")
            if "application/json" in ct:
                return resp.status, json.loads(raw.decode("utf-8"))
            return resp.status, raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            body: Any = json.loads(raw.decode("utf-8"))
        except Exception:
            body = raw.decode("utf-8", errors="replace")
        return exc.code, body


class _MockSpeakerApk:
    """Minimal fake of Speaker APK :8876 public contract."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def start(self) -> "_MockSpeakerApk":
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _read_json(self) -> dict[str, Any]:
                n = int(self.headers.get("Content-Length") or "0")
                if n <= 0:
                    return {}
                return json.loads(self.rfile.read(n).decode("utf-8"))

            def _send(self, code: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path == "/v1/health":
                    self._send(200, {"ok": True, "speaking": False, "endpoints": ["/v1/speak"]})
                    return
                self._send(404, {"error": "not_found"})

            def do_POST(self) -> None:
                path = self.path.split("?", 1)[0]
                body = self._read_json()
                parent.calls.append({"path": path, "body": body})
                if path == "/v1/speak":
                    if not (body.get("text") or body.get("audio_url")):
                        self._send(400, {"ok": False, "detail": "text or audio_url required"})
                        return
                    self._send(200, {"ok": True, "speaking": True, "echo": body})
                    return
                if path == "/v1/show-orb":
                    self._send(200, {"ok": True, "orb_state": body.get("state") or "thinking", "echo": body})
                    return
                if path == "/v1/stop":
                    self._send(200, {"ok": True, "stopped": True})
                    return
                self._send(404, {"error": "not_found"})

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


def _make_runtime(tmp_path: Path, *, speak_hint: str) -> PreviewRuntime:
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    cfg = replace(
        cfg,
        phonebox=replace(
            cfg.phonebox,
            enabled=False,
            orb_page_id="laoai-dsh-pet",
            dsh_pet_page_id="laoai-dsh-pet",
        ),
        proactive=replace(cfg.proactive, mode="turn", speak_base_url_hint=speak_hint),
        tts=replace(cfg.tts, provider="wav_fallback", play_audio=False, output_dir=str(tmp_path / "audio")),
    )
    local_cfg = tmp_path / "config.local.toml"
    save_config_toml(cfg, local_cfg)
    return PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=local_cfg,
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )


@pytest.fixture()
def runtime_with_speaker(tmp_path: Path):
    speaker = _MockSpeakerApk().start()
    rt = _make_runtime(tmp_path, speak_hint=speaker.base_url)
    server = create_web_server(rt, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield base, rt, speaker
    finally:
        server.shutdown()
        speaker.stop()


def test_proactive_capabilities_lists_apk_and_host_gaps(runtime_with_speaker) -> None:
    base, _rt, _spk = runtime_with_speaker
    st, body = _http_req(f"{base}/api/proactive/capabilities")
    assert st == 200 and body["ok"] is True
    assert body["scheduling"] == "external"
    assert body["apk"]["can"]["speak_text"] is True
    assert body["apk"]["can"]["named_pet_clip"] is False
    assert body["host"]["can"]["named_pet_clip"] is True
    assert body["host"]["can"]["announce_combined"] is True
    assert body["host"]["can"]["task_report"] is True
    assert body["host"]["can"]["auto_hook_long_task"] is False
    assert "/api/proactive/announce" in body["announce"]["path"]
    assert any("proactive/report" in ep for ep in body["host"]["endpoints"])
    assert "standup_reminder" in body["scenarios"]
    assert "long_task_report" in body["scenarios"]
    assert body["scenarios"]["long_task_report"]["auto_hook"] is False
    assert "atmosphere" in body["scenarios"]
    assert "visual_only_note" in body
    assert "准备播报" in body["visual_only_note"]
    assert body["scenarios"]["standup_reminder"]["schedule_examples"]


def test_scenario_standup_reminder_speaks_and_plays_clip(runtime_with_speaker) -> None:
    base, rt, spk = runtime_with_speaker
    st, body = _http_req(
        f"{base}/api/proactive/announce",
        method="POST",
        payload={
            "text": "该站起来活动一下了。",
            "clip": "超大伸懒腰",
            "keep_orb": True,
            "source": "reminder",
        },
    )
    assert st == 200 and body["ok"] is True
    assert body["source"] == "reminder"
    assert body["mode"] == "speech"
    assert body["anim"]["clip"] == "超大伸懒腰.webm"
    assert body["orb"]["pet_anim"]["clip"] == "超大伸懒腰.webm"
    assert any(c["path"] == "/v1/speak" for c in spk.calls)
    speak_body = next(c["body"] for c in spk.calls if c["path"] == "/v1/speak")
    assert "站起来" in speak_body["text"]
    assert speak_body["source"] == "reminder"
    assert speak_body["keep_orb"] is True
    snap = rt.get_orb_snapshot()
    assert snap["pet_anim"]["clip"] == "超大伸懒腰.webm"
    assert snap["keep_orb"] is True


def test_scenario_long_task_report_endpoint(runtime_with_speaker) -> None:
    base, _rt, spk = runtime_with_speaker
    st, body = _http_req(
        f"{base}/api/proactive/report",
        method="POST",
        payload={
            "text": "任务做完了：报告已生成。",
            "keep_orb": True,
            "source": "task_done",
        },
    )
    assert st == 200 and body["ok"] is True
    assert body["source"] == "task_done"
    assert body["mode"] == "speech"
    assert body["anim"] is None
    assert any(c["path"] == "/v1/speak" for c in spk.calls)
    speak_body = next(c["body"] for c in spk.calls if c["path"] == "/v1/speak")
    assert speak_body["source"] == "task_done"
    assert "报告已生成" in speak_body["text"]


def test_scenario_atmosphere_voice_clip_and_both(runtime_with_speaker) -> None:
    base, rt, spk = runtime_with_speaker

    st, body = _http_req(
        f"{base}/api/proactive/announce",
        method="POST",
        payload={"text": "来玩一会儿！", "source": "atmosphere"},
    )
    assert st == 200 and body["ok"] is True
    assert body["mode"] == "speech"
    assert any(c["path"] == "/v1/speak" for c in spk.calls)

    spk.calls.clear()
    st, body = _http_req(
        f"{base}/api/proactive/announce",
        method="POST",
        payload={"clip": "玩水枪", "goto": True, "source": "atmosphere"},
    )
    assert st == 200 and body["ok"] is True
    assert body["mode"] == "visual"
    assert body["anim"]["clip"] == "玩水枪.webm"
    assert not any(c["path"] == "/v1/speak" for c in spk.calls)

    spk.calls.clear()
    st, body = _http_req(
        f"{base}/api/proactive/announce",
        method="POST",
        payload={"text": "来玩水枪！", "clip": "玩水枪", "keep_orb": True, "source": "atmosphere"},
    )
    assert st == 200 and body["ok"] is True
    assert body["mode"] == "speech"
    assert body["anim"]["clip"] == "玩水枪.webm"
    assert any(c["path"] == "/v1/speak" for c in spk.calls)
    assert rt.get_orb_snapshot()["pet_anim"]["clip"] == "玩水枪.webm"


def test_clip_only_does_not_enter_thinking_or_leave_prepare_caption(runtime_with_speaker) -> None:
    """Regression: install_check {"clip":"玩水枪"} used to show_orb(thinking) → APK「准备播报…」."""
    base, rt, spk = runtime_with_speaker
    st, body = _http_req(
        f"{base}/api/proactive/announce",
        method="POST",
        payload={"clip": "玩水枪", "goto": True, "source": "install_check"},
    )
    assert st == 200 and body["ok"] is True
    assert body["mode"] == "visual"
    assert body["anim"]["clip"] == "玩水枪.webm"

    show_calls = [c for c in spk.calls if c["path"] == "/v1/show-orb"]
    assert show_calls, "visual-only should still wake device via show-orb(idle)"
    for call in show_calls:
        assert call["body"].get("state") == "idle"
        assert call["body"].get("subtitle", "") == ""
        assert call["body"].get("user_text", "") == ""
        assert call["body"].get("thinking_detail", "") in ("", None)
    assert not any(c["path"] == "/v1/speak" for c in spk.calls)

    snap = rt.get_orb_snapshot()
    assert snap["orb_state"] == "idle"
    assert snap["subtitle"] == ""
    assert snap["caption_user"] == ""
    assert snap["caption_ai"] == ""
    assert snap["thinking_stage"] in ("", None)
    assert snap["thinking_detail"] in ("", None)
    assert "准备播报" not in (snap["subtitle"] or "")
    assert "准备播报" not in (snap.get("thinking_detail") or "")
    assert snap["caption_user"] != "install_check"
    assert snap.get("last_turn_source", "") in ("", None)
    assert snap["pet_anim"]["clip"] == "玩水枪.webm"


def test_stop_clears_stale_prepare_caption(runtime_with_speaker) -> None:
    base, rt, _spk = runtime_with_speaker
    # Simulate the stuck state Zhang Peng saw after stop (idle but leftover captions).
    rt.set_preview_orb_state(
        "idle",
        subtitle="准备播报…",
        user_text="install_check",
        turn_source="install_check",
        keep_orb=False,
    )
    dirty = rt.get_orb_snapshot()
    assert "准备播报" in dirty["subtitle"]
    assert dirty["caption_user"] == "install_check"

    st, body = _http_req(f"{base}/api/orb/stop", method="POST", payload={"reason": "user_stop"})
    assert st == 200 and body.get("ok") is not False
    snap = body.get("orb") or rt.get_orb_snapshot()
    if "orb_state" not in snap:
        snap = rt.get_orb_snapshot()
    assert snap["orb_state"] == "idle"
    assert snap["subtitle"] == ""
    assert snap["caption_user"] == ""
    assert snap["caption_ai"] == ""
    assert "准备播报" not in (snap["subtitle"] or "")


def test_announce_rejects_empty_payload(runtime_with_speaker) -> None:
    base, _rt, _spk = runtime_with_speaker
    st, body = _http_req(f"{base}/api/proactive/announce", method="POST", payload={})
    assert st == 400 and body["ok"] is False


def test_report_rejects_empty_text(runtime_with_speaker) -> None:
    base, _rt, _spk = runtime_with_speaker
    st, body = _http_req(f"{base}/api/proactive/report", method="POST", payload={})
    assert st == 400 and body["ok"] is False


def test_announce_without_speaker_hint_still_queues_clip(tmp_path: Path) -> None:
    rt = _make_runtime(tmp_path, speak_hint="http://<speaker-lan-ip>:8876")
    server = create_web_server(rt, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        st, body = _http_req(
            f"{base}/api/proactive/announce",
            method="POST",
            payload={"text": "仅宿主侧", "clip": "吃白饭", "source": "test"},
        )
        assert st == 200 and body["ok"] is True
        assert body.get("speaker_error")
        assert body["anim"]["clip"] == "吃白饭.webm"
        assert "speak_base_url_hint" in body["speaker_error"]
    finally:
        server.shutdown()


def test_cli_script_help_and_import() -> None:
    """Smoke: CLI module parses and documents the three scenarios."""
    import importlib.util

    path = REPO_ROOT / "scripts" / "proactive_announce.py"
    assert path.is_file()
    spec = importlib.util.spec_from_file_location("proactive_announce_cli", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert callable(mod.main)
    with pytest.raises(SystemExit) as ei:
        mod.main(["--help"])
    assert ei.value.code == 0
