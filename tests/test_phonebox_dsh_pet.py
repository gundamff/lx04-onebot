"""Unit and integration tests for swappable PhoneBox wake pages and dsh-pet adapter.

Covers:
- Non-destructive registration of both laoai-orb and laoai-dsh-pet (preserves user pages/shortcuts).
- Selectable wake target via phonebox.orb_page_id (updates POST /api/goto/<target> in runtime & wake bridge).
- State mapping (idle/listening/thinking/synthesizing/speaking/error -> dsh-pet /work-status + /wake, no TTS).
- Strict allowlisted LAN reverse proxy on :8875 (blocks shutdown/voice/chat/config-write/traversal, scrubs secrets).
- Official importable 12x6 layout example (config/phonebox-dsh-pet-page.example.json) & docs attribution.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import (
    AppConfig,
    ConfigError,
    PhoneBoxConfig,
    load_config,
    save_config_toml,
    validate_config,
)
from lx04_onebot.phonebox import (
    DEFAULT_ADMIN_SETTINGS_PAGE_ID,
    DEFAULT_DSH_PET_PAGE_ID,
    DEFAULT_ORB_PAGE_ID,
    DSH_PET_REPO_URL,
    PhoneBoxClient,
    build_dsh_pet_page_config,
    is_allowed_dsh_pet_proxy_path,
    map_orb_state_to_dsh_pet,
    sanitize_dsh_pet_payload,
    trim_work_status_task,
)
from lx04_onebot.web.runtime import PreviewRuntime
from lx04_onebot.web.server import create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def _load_script_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _http_req(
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
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            ct = hdrs.get("content-type", "")
            if "application/json" in ct:
                return resp.status, hdrs, json.loads(raw.decode("utf-8"))
            if ct.startswith("text/"):
                return resp.status, hdrs, raw.decode("utf-8", errors="replace")
            return resp.status, hdrs, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        hdrs = {k.lower(): v for k, v in exc.headers.items()}
        try:
            body: Any = json.loads(raw.decode("utf-8"))
        except Exception:
            body = raw.decode("utf-8", errors="replace")
        return exc.code, hdrs, body


class _MockPhoneBoxAgent:
    """Mock of official PhoneBox PC Agent (:8765 public HTTP API)."""

    def __init__(self) -> None:
        self.settings: dict[str, Any] = {
            "theme": "dark",
            "display": {"minDwellSec": 10, "switchCountdownSec": 3},
            "pages": [
                {"id": "home", "title": "首页时钟", "icon": "🕒", "enabled": True, "idleSec": 0, "widgets": []},
                {"id": "user-quota", "title": "我的额度卡", "icon": "📊", "enabled": True, "idleSec": 0, "widgets": []},
            ],
            "shortcuts": [{"id": "user-sc", "label": "已有快捷", "cmd": "http://127.0.0.1:9000"}],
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

    def start(self) -> "_MockPhoneBoxAgent":
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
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
                    parent.settings = json.loads(self.rfile.read(n).decode("utf-8"))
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
                    page = urllib.parse.unquote(path_only[len("/api/goto/") :])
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


class _MockDshPetServer:
    """In-process mock of local PC2005-cloud/dsh-pet standalone HTTP server."""

    def __init__(self) -> None:
        self.counter = 100
        self.work_status: dict[str, Any] = {"state": None, "task": None}
        self.requests: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def start(self) -> "_MockDshPetServer":
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _send_json(self, code: int, body: Any) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _record(self, method: str, path: str, body: Any = None) -> None:
                parent.requests.append({"method": method, "path": path, "body": body})

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                p = urllib.parse.unquote(parsed.path)
                self._record("GET", p)
                if p == "/health":
                    self._send_json(200, {"ok": True, "service": "dsh-pet-standalone", "version": "test"})
                    return
                if p == "/dsh-pet-7340/state":
                    self._send_json(
                        200,
                        {
                            "counter": parent.counter,
                            "sections": {
                                "workStatus": {"counter": parent.counter, "data": parent.work_status},
                            },
                            "pets": {
                                "main": {
                                    "anim": {"counter": 0, "data": None},
                                    "sleep": {"counter": 0, "data": {"sleeping": False}},
                                }
                            },
                        },
                    )
                    return
                if p == "/dsh-pet-7340/config":
                    # Deliberately include mock secret-like keys to verify proxy scrubbing!
                    self._send_json(
                        200,
                        {
                            "main": {
                                "apiKey": "SHOULD_BE_SCRUBBED_SECRET",
                                "nested": {"access_token": "SHOULD_NOT_LEAK", "safe": True},
                                "pets": [{"id": "main", "name": "小女仆"}],
                                "animations": {
                                    "idle": ["待机呼吸休闲"],
                                    "clicks": ["点击回应-开心跃动"],
                                    "events": {
                                        "workStatus": [
                                            "工作状态-思考冒泡",
                                            "工作状态-忙碌点按",
                                            "工作状态-清点归档",
                                            "工作状态-原地踱步张望",
                                            "工作状态-雀跃庆祝",
                                            "工作状态-垂头叹气冒汗",
                                        ]
                                    },
                                },
                            }
                        },
                    )
                    return
                if p.startswith("/dsh-pet-7340/thumb/main/") and p.endswith(".webm"):
                    payload = b"\x1a\x45\xdf\xa3MOCKWEBM"
                    self.send_response(200)
                    self.send_header("Content-Type", "video/webm")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self._send_json(404, {"ok": False, "reason": "not-found"})

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                p = urllib.parse.unquote(parsed.path)
                n = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(n).decode("utf-8") if n > 0 else ""
                body = json.loads(raw) if raw.strip() else {}
                self._record("POST", f"{p}?{parsed.query}" if parsed.query else p, body)
                if p == "/dsh-pet-7340/work-status":
                    parent.counter += 1
                    parent.work_status = {"state": body.get("state"), "task": body.get("task")}
                    self._send_json(200, parent.work_status)
                    return
                if p == "/dsh-pet-7340/wake":
                    parent.counter += 1
                    self._send_json(200, {"ok": True, "sleeping": False, "changed": False})
                    return
                if p == "/dsh-pet-7340/anim":
                    parent.counter += 1
                    self._send_json(200, {"ok": True, "playbackId": f"pb-{parent.counter}"})
                    return
                self._send_json(200, {"ok": True})

            def do_DELETE(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                p = urllib.parse.unquote(parsed.path)
                self._record("DELETE", p)
                if p == "/dsh-pet-7340/work-status":
                    parent.counter += 1
                    parent.work_status = {"state": None, "task": None}
                    self.send_response(204)
                    self.end_headers()
                    return
                self._send_json(404, {"ok": False})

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
# 1. State mapping unit tests
# ---------------------------------------------------------------------------


def test_map_orb_state_to_dsh_pet_covers_all_states_and_truncates_task() -> None:
    m_idle = map_orb_state_to_dsh_pet("idle", subtitle="不应该传任务")
    assert m_idle.action == "clear_work_status"
    assert m_idle.work_status is None
    assert m_idle.task is None
    assert m_idle.wake_pet is False

    m_listen = map_orb_state_to_dsh_pet("listening", subtitle="我在")
    assert m_listen.action == "set_work_status"
    assert m_listen.work_status == "waiting"
    assert m_listen.work_status_index == 3
    assert m_listen.wake_pet is True
    assert m_listen.task == "我在"

    m_think = map_orb_state_to_dsh_pet("thinking", thinking_detail="**深度思考中**，请稍候")
    assert m_think.work_status == "thinking"
    assert m_think.work_status_index == 0
    assert m_think.wake_pet is True
    assert "**" not in (m_think.task or "")

    m_synth = map_orb_state_to_dsh_pet(
        "thinking",
        thinking_stage="synthesizing",
        thinking_detail="正在合成自然语音…",
    )
    assert m_synth.work_status == "working"
    assert m_synth.work_status_index == 1

    long_reply = "这是一段非常非常长的 AI 播报正文，超过四十个码点用于验证截断规则是否严格满足 dsh-pet 契约要求。"
    m_speak = map_orb_state_to_dsh_pet("speaking", subtitle=long_reply)
    assert m_speak.work_status == "success"
    assert m_speak.work_status_index == 4
    assert m_speak.task is not None
    assert len(m_speak.task) <= 40
    assert m_speak.task.endswith("…")

    m_err = map_orb_state_to_dsh_pet("error", subtitle="没听清，请再说一次")
    assert m_err.work_status == "error"
    assert m_err.work_status_index == 5

    # Unknown state safely clears back to idle
    m_unk = map_orb_state_to_dsh_pet("unknown_state")
    assert m_unk.action == "clear_work_status"
    assert trim_work_status_task("   ") is None


# ---------------------------------------------------------------------------
# 2. PhoneBox page registration: non-destructive coexistence of orb + dsh-pet
# ---------------------------------------------------------------------------


def test_phonebox_register_orb_and_dsh_pet_pages_preserves_existing_pages(tmp_path: Path) -> None:
    pb = _MockPhoneBoxAgent().start()
    sync_mod = _load_script_module("phonebox_sync_dsh_pet_test", SCRIPTS_DIR / "phonebox_sync.py")
    try:
        # 1) Install default orb page first
        rc = sync_mod.main(
            [
                "--phonebox-url",
                pb.base_url,
                "--lx04-url",
                "http://192.168.1.100:8875",
                "--install",
                "--custom-html-only",
            ]
        )
        assert rc == 0
        ids_after_orb = [p["id"] for p in pb.settings["pages"]]
        assert {"home", "user-quota", DEFAULT_ORB_PAGE_ID, DEFAULT_ADMIN_SETTINGS_PAGE_ID} <= set(ids_after_orb)
        assert DEFAULT_DSH_PET_PAGE_ID not in ids_after_orb

        # 2) Install ONLY dsh-pet page -> MUST preserve laoai-orb AND user pages!
        rc = sync_mod.main(
            [
                "--phonebox-url",
                pb.base_url,
                "--lx04-url",
                "http://192.168.1.100:8875",
                "--install",
                "--custom-html-only",
                "--dsh-pet-only",
            ]
        )
        assert rc == 0
        pages_by_id = {p["id"]: p for p in pb.settings["pages"]}
        assert {"home", "user-quota", DEFAULT_ORB_PAGE_ID, DEFAULT_DSH_PET_PAGE_ID, DEFAULT_ADMIN_SETTINGS_PAGE_ID} <= set(
            pages_by_id.keys()
        )
        # Verify user shortcut was preserved
        assert any(s["id"] == "user-sc" for s in pb.settings["shortcuts"])

        # Verify laoai-orb still holds the Aora-style orb HTML (untouched!)
        orb_html = pages_by_id[DEFAULT_ORB_PAGE_ID]["widgets"][0]["options"]["html"]
        assert 'id="orb"' in orb_html
        assert pages_by_id[DEFAULT_ORB_PAGE_ID]["widgets"][0]["options"]["url"] == ""

        # Verify laoai-dsh-pet uses resizable 12x6 grid widgets (pet + caption, neither fullscreen 12x6)
        pet_page = pages_by_id[DEFAULT_DSH_PET_PAGE_ID]
        assert pet_page["enabled"] is True
        assert pet_page["idleSec"] >= 300
        assert len(pet_page["widgets"]) == 2
        w_pet, w_cap = pet_page["widgets"]
        assert w_pet["type"] == "html" and w_pet["x"] == 0 and w_pet["y"] == 0 and w_pet["w"] == 6 and w_pet["h"] == 6
        assert w_cap["type"] == "html" and w_cap["x"] == 6 and w_cap["y"] == 0 and w_cap["w"] == 6 and w_cap["h"] == 6
        assert w_pet["options"]["url"] == ""
        assert "/api/dsh-pet/proxy/dsh-pet-7340" in w_pet["options"]["html"]
        assert "muted" in w_pet["options"]["html"]

        # 3) --all-pages updates both cleanly in a single PUT without duplicating pages
        puts_before = pb.put_count
        rc = sync_mod.main(
            [
                "--phonebox-url",
                pb.base_url,
                "--lx04-url",
                "http://192.168.1.100:8875",
                "--install",
                "--custom-html-only",
                "--all-pages",
            ]
        )
        assert rc == 0
        assert pb.put_count == puts_before + 1
        all_ids = [p["id"] for p in pb.settings["pages"]]
        assert all_ids.count(DEFAULT_ORB_PAGE_ID) == 1
        assert all_ids.count(DEFAULT_DSH_PET_PAGE_ID) == 1
        assert "home" in all_ids and "user-quota" in all_ids

        # 4) Export bundle with --dsh-pet-only produces official {"phonebox":"pages","version":1,"pages":[...]}
        out_path = tmp_path / "dsh-pet-bundle.json"
        rc = sync_mod.main(
            [
                "--lx04-url",
                "http://192.168.1.100:8875",
                "--dsh-pet-only",
                "--custom-html-only",
                "--export-json",
                str(out_path),
            ]
        )
        assert rc == 0
        bundle = json.loads(out_path.read_text(encoding="utf-8"))
        assert bundle["phonebox"] == "pages"
        assert bundle["version"] == 1
        assert len(bundle["pages"]) == 1
        assert bundle["pages"][0]["id"] == DEFAULT_DSH_PET_PAGE_ID
    finally:
        pb.close()


# ---------------------------------------------------------------------------
# 3. End-to-end Web Server: orb_page_id goto target, state sync, LAN proxy & security
# ---------------------------------------------------------------------------


def test_web_server_dsh_pet_proxy_security_state_sync_and_orb_page_id_goto(tmp_path: Path) -> None:
    pb = _MockPhoneBoxAgent().start()
    pet = _MockDshPetServer().start()

    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    cfg = dataclasses.replace(
        cfg,
        phonebox=dataclasses.replace(
            cfg.phonebox,
            enabled=True,
            agent_url=pb.base_url,
            orb_page_id=DEFAULT_ORB_PAGE_ID,
            dsh_pet_upstream_url=pet.base_url,
            dsh_pet_pet_id="main",
            dsh_pet_sync_work_status=False,
        ),
        tts=dataclasses.replace(cfg.tts, provider="wav_fallback", play_audio=False, output_dir=str(tmp_path / "audio")),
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

        # 1) Install both pages via HTTP API; verify neither clobbers user pages
        st, _, inst_res = _http_req(
            f"{base}/api/phonebox/install",
            method="POST",
            payload={"target": "all", "public_base_url": base},
        )
        assert st == 200 and inst_res["ok"] is True
        assert set(inst_res["installed_page_ids"]) == {DEFAULT_ORB_PAGE_ID, DEFAULT_DSH_PET_PAGE_ID}
        assert {"home", "user-quota", DEFAULT_ORB_PAGE_ID, DEFAULT_DSH_PET_PAGE_ID} <= {
            p["id"] for p in pb.settings["pages"]
        }

        # 2) Default orb_page_id = laoai-orb -> assist_apk_orb goes to laoai-orb (and does NOT call dsh-pet)
        st, _, apk_orb1 = _http_req(
            f"{base}/api/internal/apk/orb",
            method="POST",
            payload={"state": "listening", "subtitle": "我在", "goto_orb": True},
        )
        assert st == 200 and apk_orb1["phonebox_goto"] is True
        assert pb.goto_calls[-1]["page"] == DEFAULT_ORB_PAGE_ID
        assert pet.requests == []  # dsh-pet sync inactive while orb_page_id == laoai-orb & sync flag False

        # 3) Switch wake target orb_page_id -> laoai-dsh-pet via /api/settings (no secrets written to TOML!)
        st, _, updated_settings = _http_req(
            f"{base}/api/settings",
            method="POST",
            payload={
                "phonebox": {
                    "agent_url": pb.base_url,
                    "orb_page_id": DEFAULT_DSH_PET_PAGE_ID,
                    "dsh_pet_upstream_url": pet.base_url,
                    "dsh_pet_pet_id": "main",
                }
            },
        )
        assert st == 200
        assert updated_settings["phonebox"]["orb_page_id"] == DEFAULT_DSH_PET_PAGE_ID
        saved_toml = local_cfg.read_text(encoding="utf-8")
        assert f'orb_page_id = "{DEFAULT_DSH_PET_PAGE_ID}"' in saved_toml
        assert "SHOULD_BE_SCRUBBED_SECRET" not in saved_toml

        # Installing target="orb" while orb_page_id=="laoai-dsh-pet" MUST NOT overwrite laoai-dsh-pet!
        st, _, inst_orb_only = _http_req(
            f"{base}/api/phonebox/install",
            method="POST",
            payload={"target": "orb", "public_base_url": base},
        )
        assert st == 200
        assert inst_orb_only["installed_page_ids"] == [DEFAULT_ORB_PAGE_ID]
        dsh_page_after = next(p for p in pb.settings["pages"] if p["id"] == DEFAULT_DSH_PET_PAGE_ID)
        assert len(dsh_page_after["widgets"]) == 2

        # 4) Now assist_apk_orb MUST goto laoai-dsh-pet AND sync work-status to local dsh-pet!
        st, _, apk_orb2 = _http_req(
            f"{base}/api/internal/apk/orb",
            method="POST",
            payload={"state": "listening", "subtitle": "请说话", "goto_orb": True},
        )
        assert st == 200 and apk_orb2["phonebox_goto"] is True
        assert pb.goto_calls[-1]["page"] == DEFAULT_DSH_PET_PAGE_ID

        # Wait briefly for async dsh-pet worker to flush listening -> wake + waiting
        deadline = time.time() + 3.0
        while time.time() < deadline and pet.work_status.get("state") != "waiting":
            time.sleep(0.05)
        assert pet.work_status["state"] == "waiting"
        assert any(r["method"] == "POST" and r["path"].startswith("/dsh-pet-7340/wake") for r in pet.requests)

        # Deterministic sync through /api/dsh-pet/sync-state for thinking / synthesizing / speaking / error / idle
        for orb_st, extra, exp_ws in (
            ("thinking", {"thinking_detail": "正在思考答案"}, "thinking"),
            ("thinking", {"thinking_stage": "synthesizing", "thinking_detail": "合成语音中"}, "working"),
            ("speaking", {"subtitle": "今天天气不错"}, "success"),
            ("error", {"subtitle": "网络超时"}, "error"),
            ("idle", {}, None),
        ):
            st, _, sync_res = _http_req(
                f"{base}/api/dsh-pet/sync-state",
                method="POST",
                payload={"state": orb_st, **extra},
            )
            assert st == 200 and sync_res["ok"] is True
            assert pet.work_status["state"] == exp_ws

        # Verify ZERO double-voice endpoints were ever called on dsh-pet!
        for r in pet.requests:
            assert "/voice/" not in r["path"]
            assert "/chat" not in r["path"]
            assert "/whisper" not in r["path"]

        # 5) LAN Reverse Proxy: allowlisted endpoints succeed, secrets scrubbed, dangerous endpoints blocked (403)
        st, _, health = _http_req(f"{base}/api/dsh-pet/proxy/health")
        assert st == 200 and health["ok"] is True

        st, _, state_body = _http_req(f"{base}/api/dsh-pet/proxy/dsh-pet-7340/state")
        assert st == 200 and "sections" in state_body

        st, _, cfg_body = _http_req(f"{base}/api/dsh-pet/proxy/dsh-pet-7340/config")
        assert st == 200
        assert "apiKey" not in cfg_body["main"]
        assert "access_token" not in cfg_body["main"]["nested"]
        assert cfg_body["main"]["nested"]["safe"] is True
        assert "SHOULD_BE_SCRUBBED_SECRET" not in json.dumps(cfg_body)

        thumb_name = urllib.parse.quote("工作状态-思考冒泡.webm", safe="")
        st, hdrs, thumb_bytes = _http_req(f"{base}/api/dsh-pet/proxy/dsh-pet-7340/thumb/main/{thumb_name}")
        assert st == 200
        assert "video/webm" in hdrs.get("content-type", "")
        assert "max-age=" in hdrs.get("cache-control", "")
        assert thumb_bytes.endswith(b"MOCKWEBM")

        st, _, anim_ok = _http_req(
            f"{base}/api/dsh-pet/proxy/dsh-pet-7340/anim?pet=main",
            method="POST",
            payload={"name": "东张西望"},
        )
        assert st == 200 and anim_ok["ok"] is True

        # External URL in /anim is rejected to prevent SSRF / arbitrary media fetch
        st, _, _ = _http_req(
            f"{base}/api/dsh-pet/proxy/dsh-pet-7340/anim?pet=main",
            method="POST",
            payload={"url": "https://evil.example/a.webm"},
        )
        assert st == 400

        # Blocked endpoints MUST return 403 and NEVER reach upstream dsh-pet
        req_count_before = len(pet.requests)
        for method, blocked_path, body in (
            ("POST", "/api/dsh-pet/proxy/shutdown", {}),
            ("POST", "/api/dsh-pet/proxy/dsh-pet-7340/quit", {}),
            ("POST", "/api/dsh-pet/proxy/dsh-pet-7340/config", {}),
            ("GET", "/api/dsh-pet/proxy/dsh-pet-7340/config/meta", None),
            ("POST", "/api/dsh-pet/proxy/dsh-pet-7340/voice/speak", {"text": "禁止双声"}),
            ("POST", "/api/dsh-pet/proxy/dsh-pet-7340/chat?pet=main", {"text": "hi"}),
            ("POST", "/api/dsh-pet/proxy/dsh-pet-7340/whisper?pet=main", {}),
            ("POST", "/api/dsh-pet/proxy/dsh-pet-7340/balance", {}),
            ("GET", "/api/dsh-pet/proxy/dsh-pet-7340/todos", None),
            ("GET", "/api/dsh-pet/proxy/dsh-pet-7340/models", None),
            ("GET", "/api/dsh-pet/proxy/dsh-pet-7340/thumb/main/..%2F..%2Fsecret.webm", None),
        ):
            code, _, _ = _http_req(f"{base}{blocked_path}", method=method, payload=body)
            assert code == 403, f"Expected 403 for {method} {blocked_path}, got {code}"
        assert len(pet.requests) == req_count_before

        # 6) Status, page-json (?page=dsh_pet / ?page=all), and HTML preview/widget routes
        st, _, dsh_status = _http_req(f"{base}/api/dsh-pet/status")
        assert st == 200 and dsh_status["probe"]["reachable"] is True
        assert dsh_status["config"]["active_for_wake"] is True

        st, _, pb_status = _http_req(f"{base}/api/phonebox/status")
        assert st == 200
        option_ids = [o["id"] for o in pb_status["wake_page_options"]]
        assert DEFAULT_ORB_PAGE_ID in option_ids
        assert DEFAULT_DSH_PET_PAGE_ID in option_ids
        assert "user-quota" in option_ids

        st, _, dsh_bundle = _http_req(f"{base}/api/phonebox/page-json?page=dsh_pet")
        assert st == 200
        assert dsh_bundle["bundle"]["pages"][0]["id"] == DEFAULT_DSH_PET_PAGE_ID
        assert len(dsh_bundle["bundle"]["pages"][0]["widgets"]) == 2

        st, _, all_bundle = _http_req(f"{base}/api/phonebox/page-json?page=all")
        assert st == 200
        assert [p["id"] for p in all_bundle["bundle"]["pages"]] == [DEFAULT_ORB_PAGE_ID, DEFAULT_DSH_PET_PAGE_ID]

        for route in ("/phonebox/dsh-pet", "/phonebox/dsh-pet-widget", "/phonebox/caption-widget"):
            st, _, html_doc = _http_req(f"{base}{route}")
            assert st == 200
            assert "<form" not in html_doc.lower()

        st, _, settings_html = _http_req(f"{base}/phonebox/settings")
        assert st == 200
        assert 'id="pbWakePageSelect"' in settings_html
        assert 'id="pbInstallDshPetBtn"' in settings_html
        assert 'id="pbInstallAllPagesBtn"' in settings_html
        assert DEFAULT_DSH_PET_PAGE_ID in settings_html
        assert DSH_PET_REPO_URL in settings_html
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        pb.close()
        pet.close()


# ---------------------------------------------------------------------------
# 4. device_wake_bridge: orb_page_id changes goto target (no hardcoded laoai-orb)
# ---------------------------------------------------------------------------


def test_wake_bridge_goto_target_follows_orb_page_id_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    bridge = _load_script_module("device_wake_bridge_dsh_pet_test", SCRIPTS_DIR / "device_wake_bridge.py")
    pb = _MockPhoneBoxAgent().start()
    try:
        # Install both laoai-orb and laoai-dsh-pet with low idleSec=15 to verify idleSec bumping too
        client = PhoneBoxClient(pb.base_url)
        client.install_companion_pages(
            "http://127.0.0.1:8875",
            include_orb_page=True,
            include_dsh_pet_page=True,
            idle_return_seconds=15,
        )

        bridge.PHONEBOX_API = pb.base_url
        bridge.PHONEBOX_ORB_PAGE = DEFAULT_ORB_PAGE_ID
        bridge.PHONEBOX_HOME_PAGE = "home"
        bridge._phonebox_orb_page_explicit = False
        bridge._phonebox_home_page_explicit = False
        bridge._runtime_phonebox_orb_page = None
        bridge._runtime_phonebox_home_page = None
        bridge._phonebox_instant_switch_ready = False
        bridge._phonebox_instant_switch_page = ""
        bridge._phonebox_orb_idle_sec_ensured = 0
        bridge._set_phonebox_current_page(None)
        bridge._active_asr_mode = bridge.ASR_MODE_OFFICIAL_INTERCEPT
        bridge._active_ui_mode = bridge.UI_MODE_PHONEBOX_PAGE

        # Case 1: Server snapshot reports phonebox.orb_page_id == "laoai-dsh-pet" -> bridge switches to laoai-dsh-pet!
        monkeypatch.setattr(
            bridge,
            "set_orb",
            lambda state, sub, **kw: {
                "orb_state": state,
                "subtitle": sub,
                "phonebox": {"orb_page_id": DEFAULT_DSH_PET_PAGE_ID, "home_page": "home"},
            },
        )
        bridge.show_orb(use_adb=False, ui_mode=bridge.UI_MODE_PHONEBOX_PAGE)
        assert pb.goto_calls[-1]["page"] == DEFAULT_DSH_PET_PAGE_ID
        assert bridge._get_phonebox_current_page() == DEFAULT_DSH_PET_PAGE_ID
        dsh_page = next(p for p in pb.settings["pages"] if p["id"] == DEFAULT_DSH_PET_PAGE_ID)
        assert dsh_page["idleSec"] >= bridge.PHONEBOX_ORB_MIN_IDLE_SEC

        # Case 2: Server switches back to laoai-orb -> bridge follows immediately without restart!
        monkeypatch.setattr(
            bridge,
            "set_orb",
            lambda state, sub, **kw: {
                "orb_state": state,
                "subtitle": sub,
                "phonebox": {"orb_page_id": DEFAULT_ORB_PAGE_ID, "home_page": "home"},
            },
        )
        bridge.show_orb(use_adb=False, ui_mode=bridge.UI_MODE_PHONEBOX_PAGE)
        assert pb.goto_calls[-1]["page"] == DEFAULT_ORB_PAGE_ID

        # Case 3: Explicit override via PHONEBOX_ORB_PAGE / LX04_PHONEBOX_ORB_PAGE always wins!
        bridge.PHONEBOX_ORB_PAGE = "custom-pet-page"
        bridge._phonebox_orb_page_explicit = True
        bridge.show_orb(use_adb=False, ui_mode=bridge.UI_MODE_PHONEBOX_PAGE)
        assert pb.goto_calls[-1]["page"] == "custom-pet-page"
    finally:
        bridge._cancel_hangup_timer()
        pb.close()


# ---------------------------------------------------------------------------
# 5. Config validation, proxy allowlist, importable example JSON & doc hygiene
# ---------------------------------------------------------------------------


def test_config_validation_proxy_allowlist_example_layout_and_docs_attribution() -> None:
    # 1) Invalid upstream URL rejected
    bad_cfg = AppConfig(phonebox=PhoneBoxConfig(dsh_pet_upstream_url="file:///etc/passwd"))
    with pytest.raises(ConfigError, match="dsh_pet_upstream_url"):
        validate_config(bad_cfg)

    # 2) Direct allowlist unit checks
    assert is_allowed_dsh_pet_proxy_path("GET", "/health")[0] is True
    assert is_allowed_dsh_pet_proxy_path("GET", "/dsh-pet-7340/state")[0] is True
    assert is_allowed_dsh_pet_proxy_path("GET", "/dsh-pet-7340/thumb/main/待机呼吸休闲.webm")[0] is True
    assert is_allowed_dsh_pet_proxy_path("POST", "/dsh-pet-7340/work-status")[0] is True
    assert is_allowed_dsh_pet_proxy_path("DELETE", "/dsh-pet-7340/work-status")[0] is True
    assert is_allowed_dsh_pet_proxy_path("POST", "/shutdown")[0] is False
    assert is_allowed_dsh_pet_proxy_path("PUT", "/dsh-pet-7340/config")[0] is False
    assert is_allowed_dsh_pet_proxy_path("POST", "/dsh-pet-7340/voice/speak")[0] is False
    assert is_allowed_dsh_pet_proxy_path("GET", "/dsh-pet-7340/thumb/main/../secret.webm")[0] is False
    assert sanitize_dsh_pet_payload({"ok": True, "apiKey": "x", "nested": {"token": "y", "name": "ok"}}) == {
        "ok": True,
        "nested": {"name": "ok"},
    }

    # 3) Importable PhoneBox page layout example in repo matches official format & uses resizable 12x6 widgets
    example_path = REPO_ROOT / "config" / "phonebox-dsh-pet-page.example.json"
    assert example_path.is_file()
    raw_example = example_path.read_text(encoding="utf-8")
    data = json.loads(raw_example)
    assert data["phonebox"] == "pages"
    assert data["version"] == 1
    assert len(data["pages"]) == 1
    page = data["pages"][0]
    assert page["id"] == DEFAULT_DSH_PET_PAGE_ID
    assert page["enabled"] is True
    assert len(page["widgets"]) == 2
    pet_w = page["widgets"][0]
    assert pet_w["type"] == "html"
    assert 0 < pet_w["w"] < 12  # Resizable grid widget, not forced full-screen!
    assert "apiKey" not in raw_example and "MIMO_API_KEY" not in raw_example

    # 4) Public docs attribute PC2005-cloud/dsh-pet (MIT code + CC BY-NC-SA 4.0 assets) & never vendor dsh-pet
    for doc_rel in ("README.md", "docs/phonebox-companion.md", "docs/roadmap.md", "docs/references.md"):
        doc_text = (REPO_ROOT / doc_rel).read_text(encoding="utf-8")
        assert DSH_PET_REPO_URL in doc_text, f"{doc_rel} must link {DSH_PET_REPO_URL}"
        assert "CC BY-NC-SA 4.0" in doc_text, f"{doc_rel} must mention CC BY-NC-SA 4.0 asset license"
    assert not (REPO_ROOT / "third_party" / "dsh-pet").exists()
