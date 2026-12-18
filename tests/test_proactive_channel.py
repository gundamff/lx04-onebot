"""Tests for the backend-agnostic host proactive channel (:8875 /api/proactive/* + OneBot)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import threading
import urllib.error
import urllib.request
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import OneBotConfig, load_config, save_config_toml
from lx04_onebot.models import AgentReply
from lx04_onebot.onebot import OneBotReverseWSClient
from lx04_onebot.onebot.proactive_actions import (
    PROACTIVE_ANNOUNCE_ACTIONS,
    is_proactive_action,
    is_proactive_report_action,
)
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


def test_proactive_capabilities_are_backend_agnostic(runtime_with_speaker) -> None:
    base, _rt, _spk = runtime_with_speaker
    st, body = _http_req(f"{base}/api/proactive/capabilities")
    assert st == 200 and body["ok"] is True
    assert body["owner"] == "backend"
    assert body["scheduling"] == "external"
    assert "不拥有业务触发" in body["scheduling_note"]
    assert body["host"]["can"]["schedule"] is False
    assert body["host"]["can"]["onebot_proactive"] is True
    assert "lx04_proactive_announce" in body["host"]["onebot_actions"]
    assert "standup_reminder" not in body
    assert "examples" in body
    assert "speak_and_clip" in body["examples"]
    assert "task_report" in body["examples"]
    assert "atmosphere" in body["examples"]
    assert "dsh_cron" in body["backend_notes"]
    assert "realtime_note" in body


def test_announce_speak_and_clip(runtime_with_speaker) -> None:
    base, rt, spk = runtime_with_speaker
    st, body = _http_req(
        f"{base}/api/proactive/announce",
        method="POST",
        payload={
            "text": "该站起来活动一下了。",
            "clip": "超大伸懒腰",
            "keep_orb": True,
            "source": "backend",
        },
    )
    assert st == 200 and body["ok"] is True
    assert body["source"] == "backend"
    assert body["mode"] == "speech"
    assert body["anim"]["clip"] == "超大伸懒腰.webm"
    assert any(c["path"] == "/v1/speak" for c in spk.calls)
    assert rt.get_orb_snapshot()["pet_anim"]["clip"] == "超大伸懒腰.webm"


def test_report_endpoint(runtime_with_speaker) -> None:
    base, _rt, spk = runtime_with_speaker
    st, body = _http_req(
        f"{base}/api/proactive/report",
        method="POST",
        payload={"text": "任务做完了：报告已生成。", "source": "task_done"},
    )
    assert st == 200 and body["ok"] is True
    assert body["source"] == "task_done"
    assert any(c["path"] == "/v1/speak" for c in spk.calls)


def test_atmosphere_voice_clip_and_both(runtime_with_speaker) -> None:
    base, rt, spk = runtime_with_speaker
    st, body = _http_req(
        f"{base}/api/proactive/announce",
        method="POST",
        payload={"text": "来玩一会儿！", "source": "backend"},
    )
    assert st == 200 and body["mode"] == "speech"
    spk.calls.clear()
    st, body = _http_req(
        f"{base}/api/proactive/announce",
        method="POST",
        payload={"clip": "玩水枪", "goto": True, "source": "backend"},
    )
    assert st == 200 and body["mode"] == "visual"
    assert not any(c["path"] == "/v1/speak" for c in spk.calls)
    spk.calls.clear()
    st, body = _http_req(
        f"{base}/api/proactive/announce",
        method="POST",
        payload={"text": "来玩水枪！", "clip": "玩水枪", "keep_orb": True, "source": "backend"},
    )
    assert st == 200 and body["mode"] == "speech"
    assert rt.get_orb_snapshot()["pet_anim"]["clip"] == "玩水枪.webm"


def test_clip_only_does_not_enter_thinking_or_leave_prepare_caption(runtime_with_speaker) -> None:
    base, rt, spk = runtime_with_speaker
    st, body = _http_req(
        f"{base}/api/proactive/announce",
        method="POST",
        payload={"clip": "玩水枪", "goto": True, "source": "install_check"},
    )
    assert st == 200 and body["mode"] == "visual"
    show_calls = [c for c in spk.calls if c["path"] == "/v1/show-orb"]
    assert show_calls
    for call in show_calls:
        assert call["body"].get("state") == "idle"
        assert call["body"].get("subtitle", "") == ""
    snap = rt.get_orb_snapshot()
    assert snap["orb_state"] == "idle"
    assert snap["subtitle"] == ""
    assert "准备播报" not in (snap["subtitle"] or "")
    assert snap["caption_user"] != "install_check"


def test_stop_clears_stale_prepare_caption(runtime_with_speaker) -> None:
    base, rt, _spk = runtime_with_speaker
    rt.set_preview_orb_state(
        "idle",
        subtitle="准备播报…",
        user_text="install_check",
        turn_source="install_check",
        keep_orb=False,
    )
    st, body = _http_req(f"{base}/api/orb/stop", method="POST", payload={"reason": "user_stop"})
    assert st == 200 and body.get("ok") is not False
    snap = body.get("orb") or rt.get_orb_snapshot()
    if "orb_state" not in snap:
        snap = rt.get_orb_snapshot()
    assert snap["orb_state"] == "idle"
    assert snap["subtitle"] == ""
    assert snap["caption_user"] == ""


def test_announce_rejects_empty_payload(runtime_with_speaker) -> None:
    base, _rt, _spk = runtime_with_speaker
    st, body = _http_req(f"{base}/api/proactive/announce", method="POST", payload={})
    assert st == 400 and body["ok"] is False


def test_report_rejects_empty_text(runtime_with_speaker) -> None:
    base, _rt, _spk = runtime_with_speaker
    st, body = _http_req(f"{base}/api/proactive/report", method="POST", payload={})
    assert st == 400 and body["ok"] is False


def test_onebot_proactive_action_helpers() -> None:
    assert is_proactive_action("lx04_proactive_announce")
    assert is_proactive_report_action("lx04_proactive_report")
    assert "lx04_announce" in PROACTIVE_ANNOUNCE_ACTIONS


def test_runtime_handles_onebot_proactive_actions(tmp_path: Path) -> None:
    speaker = _MockSpeakerApk().start()
    try:
        rt = _make_runtime(tmp_path, speak_hint=speaker.base_url)
        res = rt.handle_onebot_proactive_action(
            "lx04_proactive_announce",
            {"text": "来自 OneBot", "clip": "超大伸懒腰", "source": "onebot_test"},
        )
        assert res["ok"] is True
        assert res["source"] == "onebot_test"
        assert any(c["path"] == "/v1/speak" for c in speaker.calls)
        report = rt.handle_onebot_proactive_action(
            "lx04_proactive_report",
            {"text": "任务完成", "source": "task_done"},
        )
        assert report["ok"] is True
        assert report["source"] == "task_done"
    finally:
        speaker.stop()


def test_reverse_ws_proactive_action_and_unsolicited(tmp_path: Path) -> None:
    from lx04_onebot.onebot.protocol import OneBotApiRequest

    speaker = _MockSpeakerApk().start()
    try:
        rt = _make_runtime(tmp_path, speak_hint=speaker.base_url)
        client = OneBotReverseWSClient(OneBotConfig())
        rt._wire_onebot_proactive_handlers(client)

        class FakeWS:
            def __init__(self) -> None:
                self.sent: list[dict[str, Any]] = []

            async def send(self, data: str) -> None:
                self.sent.append(json.loads(data))

            async def recv(self) -> str:
                await asyncio.sleep(3600)
                return "{}"

            async def close(self) -> None:
                return None

        fake = FakeWS()
        client._ws = fake  # type: ignore[assignment]
        client._running = True

        async def _run() -> None:
            await client._handle_api_request(
                OneBotApiRequest(
                    action="lx04_proactive_announce",
                    params={"text": "WS主动", "source": "ws"},
                    echo="e1",
                )
            )
            assert any(c["path"] == "/v1/speak" for c in speaker.calls)
            assert fake.sent and fake.sent[-1].get("status") == "ok"
            speaker.calls.clear()
            await rt.handle_onebot_unsolicited_reply(
                AgentReply(text="未请求播报", source="onebot_unsolicited")
            )
            assert any(c["path"] == "/v1/speak" for c in speaker.calls)

        asyncio.run(_run())
    finally:
        speaker.stop()


def test_cli_script_help_and_import() -> None:
    path = REPO_ROOT / "scripts" / "proactive_announce.py"
    assert path.is_file()
    assert not (REPO_ROOT / "scripts" / "standup_reminder.example.sh").exists()
    spec = importlib.util.spec_from_file_location("proactive_announce_cli", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with pytest.raises(SystemExit) as ei:
        mod.main(["--help"])
    assert ei.value.code == 0
