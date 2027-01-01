"""Unit and integration tests for self-hosted PhoneBox desktop-pet page (laoai-dsh-pet).

Covers:
- Default wake page remains laoai-orb; optional laoai-dsh-pet is self-hosted on :8875 without DSH/:3080.
- Full default-role .webm pack under /static/dsh-pet-assets/webm/ + LICENSE-ASSETS.md / TRIGGER-MATRIX.md.
- Cohesive /phonebox/dsh-pet page & Custom HTML widget: <video muted playsinline>, /api/orb polling,
  single/double tap + boredom + active pet_anim push (NO drag), CSS fallback, zero proxy/:3080 by default.
- Legacy proxy & upstream work-status sync are isolated and disabled by default.
- Non-destructive registration of laoai-orb and laoai-dsh-pet (preserves user pages/shortcuts).
- Selectable wake target via phonebox.orb_page_id / LX04_PHONEBOX_ORB_PAGE in runtime & wake bridge.
- Exportable example JSON (config/phonebox-dsh-pet-page.example.json) & public CC BY-NC-SA 4.0 attribution.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import sys
import threading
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
    DSH_PET_ASSETS_STATIC_PREFIX,
    DSH_PET_ASSETS_VERSION,
    DSH_PET_REPO_URL,
    PhoneBoxClient,
    SELF_HOSTED_STATE_CLIPS,
    build_dsh_pet_page_config,
    is_allowed_dsh_pet_proxy_path,
    list_self_hosted_asset_files,
    load_animation_catalog,
    map_orb_state_to_dsh_pet,
    normalize_pet_clip_name,
    sanitize_dsh_pet_payload,
    select_self_hosted_clip,
    self_hosted_boredom_clips,
    self_hosted_click_clips,
    self_hosted_double_click_clips,
    trim_work_status_task,
)
from lx04_onebot.web.runtime import PreviewRuntime
from lx04_onebot.web.server import create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
ASSETS_ROOT = REPO_ROOT / "src" / "lx04_onebot" / "web" / "static" / "dsh-pet-assets"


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


# ---------------------------------------------------------------------------
# 1. Self-hosted clip mapping, full asset pack, and legacy helper tests
# ---------------------------------------------------------------------------


def test_self_hosted_clip_mapping_and_asset_subset_integrity() -> None:
    from lx04_onebot.phonebox.dsh_pet import (
        preview_mapping_payload,
        self_hosted_expression_clips,
        self_hosted_state_clip_pools,
    )

    assert select_self_hosted_clip("idle") == "待机呼吸休闲.webm"
    assert select_self_hosted_clip("listening") == "工作状态-原地踱步张望.webm"
    assert select_self_hosted_clip("thinking") == "工作状态-思考冒泡.webm"
    assert select_self_hosted_clip("thinking", thinking_stage="synthesizing") == "工作状态-忙碌点按.webm"
    assert select_self_hosted_clip("speaking") == "工作状态-雀跃庆祝.webm"
    assert select_self_hosted_clip("error") == "工作状态-垂头叹气冒汗.webm"
    assert select_self_hosted_clip("unknown_state") == "待机呼吸休闲.webm"

    asset_files = list_self_hosted_asset_files()
    click_clips = self_hosted_click_clips()
    double_clips = self_hosted_double_click_clips()
    boredom_clips = self_hosted_boredom_clips()
    pools = self_hosted_state_clip_pools()
    expr_map = self_hosted_expression_clips()
    preview = preview_mapping_payload()
    assert len(asset_files) == 115
    assert set(SELF_HOSTED_STATE_CLIPS.values()) <= set(asset_files)
    assert len(pools["idle"]) >= 8
    assert "悠闲哼歌.webm" in pools["idle"]
    assert "东张西望.webm" in pools["idle"]
    assert len(pools["listening"]) >= 3
    assert len(pools["thinking"]) >= 4
    assert len(pools["speaking"]) >= 3
    assert len(pools["error"]) >= 3
    assert len(expr_map) >= 40
    assert len(set(expr_map.values())) >= 35  # no mass collapse onto 12 clips
    assert expr_map["sleeping"] == "睡觉-循环.webm"
    assert expr_map["drowsy"] == "哈欠连天.webm"
    assert expr_map["humming"] == "悠闲哼歌.webm"
    assert preview["click"] == list(click_clips)
    assert len(click_clips) >= 7
    assert len(double_clips) == 27
    assert len(boredom_clips) >= 12
    assert "玩水枪.webm" in double_clips
    assert "吃白饭.webm" in boredom_clips
    assert normalize_pet_clip_name("玩水枪") == "玩水枪.webm"
    assert normalize_pet_clip_name("no-such-clip") is None
    catalog = load_animation_catalog()
    assert any(c.get("id") == "玩耍" for c in catalog.get("categories", []))
    assert any(c.get("id") == "吃什么" for c in catalog.get("categories", []))
    assert (ASSETS_ROOT / "TRIGGER-MATRIX.md").is_file()
    assert (ASSETS_ROOT / "animation-catalog.json").is_file()

    webm_dir = ASSETS_ROOT / "webm"
    assert webm_dir.is_dir()
    actual_webms = sorted(p.name for p in webm_dir.glob("*.webm"))
    assert actual_webms == sorted(asset_files)

    total_bytes = sum((webm_dir / name).stat().st_size for name in asset_files)
    assert 45_000_000 < total_bytes < 70_000_000  # full default-role pack (~56MB)

    # Zero dsh-pet JS/runtime files copied into assets dir or third_party/dsh-pet
    assert list(ASSETS_ROOT.rglob("*.js")) == []
    assert list(ASSETS_ROOT.rglob("*.mjs")) == []
    assert not (REPO_ROOT / "third_party" / "dsh-pet").exists()

    lic = ASSETS_ROOT / "LICENSE-ASSETS.md"
    assert lic.is_file()
    lic_text = lic.read_text(encoding="utf-8")
    assert "CC BY-NC-SA 4.0" in lic_text
    assert DSH_PET_REPO_URL in lic_text
    assert DSH_PET_ASSETS_VERSION in lic_text


def test_map_orb_state_to_dsh_pet_helper_still_covers_all_states() -> None:
    m_idle = map_orb_state_to_dsh_pet("idle", subtitle="不应该传任务")
    assert m_idle.action == "clear_work_status"
    assert m_idle.work_status is None

    m_listen = map_orb_state_to_dsh_pet("listening", subtitle="我在")
    assert m_listen.work_status == "waiting"
    assert m_listen.wake_pet is True

    m_think = map_orb_state_to_dsh_pet("thinking", thinking_detail="**深度思考中**，请稍候")
    assert m_think.work_status == "thinking"
    assert "**" not in (m_think.task or "")

    m_synth = map_orb_state_to_dsh_pet("thinking", thinking_stage="synthesizing")
    assert m_synth.work_status == "working"

    long_reply = "这是一段非常非常长的 AI 播报正文，超过四十个码点用于验证截断规则是否严格满足契约要求。"
    m_speak = map_orb_state_to_dsh_pet("speaking", subtitle=long_reply)
    assert m_speak.work_status == "success"
    assert m_speak.task is not None and len(m_speak.task) <= 40 and m_speak.task.endswith("…")

    m_err = map_orb_state_to_dsh_pet("error", subtitle="没听清")
    assert m_err.work_status == "error"
    assert trim_work_status_task("   ") is None


# ---------------------------------------------------------------------------
# 2. PhoneBox page registration: non-destructive coexistence of orb + self-hosted pet
# ---------------------------------------------------------------------------


def test_phonebox_register_orb_and_self_hosted_pet_preserves_existing_pages(tmp_path: Path) -> None:
    pb = _MockPhoneBoxAgent().start()
    sync_mod = _load_script_module("phonebox_sync_dsh_pet_test", SCRIPTS_DIR / "phonebox_sync.py")
    try:
        # Default wake page in config remains laoai-orb
        default_pb = PhoneBoxConfig()
        assert default_pb.orb_page_id == DEFAULT_ORB_PAGE_ID == "laoai-orb"
        assert default_pb.dsh_pet_page_id == DEFAULT_DSH_PET_PAGE_ID == "laoai-dsh-pet"
        assert default_pb.dsh_pet_bridge_enabled is False
        assert default_pb.dsh_pet_upstream_url == ""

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

        # 2) Install ONLY self-hosted pet page -> retires laoai-orb companion page,
        #    but preserves unrelated user pages / shortcuts.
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
        assert {
            "home",
            "user-quota",
            DEFAULT_DSH_PET_PAGE_ID,
            DEFAULT_ADMIN_SETTINGS_PAGE_ID,
        } <= set(pages_by_id.keys())
        assert DEFAULT_ORB_PAGE_ID not in pages_by_id
        assert any(s["id"] == "user-sc" for s in pb.settings["shortcuts"])

        # laoai-dsh-pet uses self-hosted static webm assets (NO proxy / NO :3080 / NO drag)
        pet_page = pages_by_id[DEFAULT_DSH_PET_PAGE_ID]
        assert pet_page["enabled"] is True
        assert pet_page["idleSec"] >= 300
        # Default layout: one full-height 12x6 widget (caption dock overlaid) so the PhoneBox
        # 6px grid gap between pet (h=5) and caption (h=1) widgets no longer shows as a white line.
        assert len(pet_page["widgets"]) == 1
        (w_pet,) = pet_page["widgets"]
        assert w_pet["type"] == "html" and (w_pet["x"], w_pet["y"], w_pet["w"], w_pet["h"]) == (0, 0, 12, 6)
        assert w_pet["options"]["transparent"] is False
        assert w_pet["options"]["url"] == ""
        pet_html = w_pet["options"]["html"]
        assert DSH_PET_ASSETS_STATIC_PREFIX in pet_html
        assert pet_html.count("<video ") == 2
        assert 'id="petVideo"' in pet_html and 'id="petVideoB"' in pet_html
        assert "muted" in pet_html and "playsinline" in pet_html
        assert "pet-shield" in pet_html
        assert "is-ready" in pet_html
        assert "is-loading" in pet_html and "is-prev" in pet_html and "is-active" in pet_html
        assert "hasFirstFrame" in pet_html and "commitSwap" in pet_html
        assert "markVideoPending" not in pet_html
        assert 'actor.classList.remove("is-ready")' not in pet_html
        assert "controlslist" in pet_html
        assert "/api/orb" in pet_html
        assert "is-squashing" in pet_html
        assert "/api/dsh-pet/proxy" not in pet_html
        assert ":3080" not in pet_html
        assert "pointermove" not in pet_html
        assert "draggable" not in pet_html
        cap_html = pet_html  # caption dock is embedded in the single pet widget
        assert 'id="petActions"' in pet_html
        assert 'class="cap-wrap st-idle" id="cw"' in pet_html
        assert "cap-pill" in cap_html
        assert "display: none" in cap_html
        assert "align-items: center" in cap_html
        assert "text-align: center" in cap_html
        assert ".cap-a-box.is-scrollable" in cap_html
        assert "questionTimer" in cap_html
        assert "scrollPos" in cap_html

        # 3) --all-pages can still upsert both in one PUT (CLI power path; settings UI does not).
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

        # 4) Export bundle with --dsh-pet-only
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
# 3. End-to-end Web Server: self-hosted page + assets without any upstream dsh-pet
# ---------------------------------------------------------------------------


def test_web_server_self_hosted_pet_page_assets_and_proxy_disabled_by_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pb = _MockPhoneBoxAgent().start()

    # Guard: default path MUST NEVER attempt to connect to :3080 or any dsh-pet upstream!
    orig_urlopen = urllib.request.urlopen

    def _guarded_urlopen(req: Any, *args: Any, **kwargs: Any) -> Any:
        url = req.full_url if hasattr(req, "full_url") else str(req)
        assert ":3080" not in url, f"Unexpected :3080 call: {url}"
        if "/api/dsh-pet/proxy/" not in url:
            assert "/dsh-pet-7340" not in url, f"Unexpected upstream dsh-pet call: {url}"
        return orig_urlopen(req, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", _guarded_urlopen)

    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    assert cfg.phonebox.orb_page_id == DEFAULT_ORB_PAGE_ID
    assert cfg.phonebox.dsh_pet_bridge_enabled is False
    cfg = dataclasses.replace(
        cfg,
        phonebox=dataclasses.replace(
            cfg.phonebox,
            enabled=True,
            agent_url=pb.base_url,
            orb_page_id=DEFAULT_ORB_PAGE_ID,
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

        # 1) Standalone self-hosted pet page returns 200 HTML with dual <video> A/B buffers,
        # centered scrolling bottom captions, static webm assets, and no iframe/proxy/drag
        st, _, pet_page_html = _http_req(f"{base}/phonebox/dsh-pet")
        assert st == 200
        assert pet_page_html.count("<video ") == 2
        assert 'id="petVideo"' in pet_page_html and 'id="petVideoB"' in pet_page_html
        assert "muted" in pet_page_html and "playsinline" in pet_page_html
        assert "pet-shield" in pet_page_html
        assert "is-ready" in pet_page_html
        assert "is-loading" in pet_page_html and "is-prev" in pet_page_html and "is-active" in pet_page_html
        assert "hasFirstFrame" in pet_page_html and "commitSwap" in pet_page_html
        assert "markVideoPending" not in pet_page_html
        assert 'actorEl.classList.remove("is-ready")' not in pet_page_html
        assert "max-height: 64px" in pet_page_html
        assert ".cap-a-box.is-scrollable" in pet_page_html
        assert "questionTimer" in pet_page_html
        assert DSH_PET_ASSETS_STATIC_PREFIX in pet_page_html
        assert "待机呼吸休闲.webm" in pet_page_html
        assert "/api/orb" in pet_page_html
        assert "is-squashing" in pet_page_html
        assert "<iframe" not in pet_page_html.lower()
        assert "<form" not in pet_page_html.lower()
        assert "/api/dsh-pet/proxy" not in pet_page_html
        assert ":3080" not in pet_page_html
        assert "pointermove" not in pet_page_html
        assert "draggable" not in pet_page_html

        # Widget routes also return 200 without proxy or forms
        for route in ("/phonebox/dsh-pet-widget", "/phonebox/caption-widget"):
            st, _, html_doc = _http_req(f"{base}{route}")
            assert st == 200
            assert "<form" not in html_doc.lower()
            assert "/api/dsh-pet/proxy" not in html_doc

        # 2) Spot-check key clips + one from 玩耍/吃什么 are served as video/webm
        sample_clips = [
            "待机呼吸休闲.webm",
            "玩水枪.webm",
            "吃白饭.webm",
            "点击回应-开心跃动.webm",
        ]
        for clip_name in sample_clips:
            encoded = urllib.parse.quote(clip_name, safe="")
            st, hdrs, raw_bytes = _http_req(f"{base}{DSH_PET_ASSETS_STATIC_PREFIX}/{encoded}")
            assert st == 200, f"Failed to serve {clip_name}"
            assert "video/webm" in hdrs.get("content-type", "")
            assert "max-age=" in hdrs.get("cache-control", "")
            assert isinstance(raw_bytes, bytes) and raw_bytes.startswith(b"\x1a\x45\xdf\xa3")

        # 3) /api/dsh-pet/status reports self-hosted readiness without any upstream server
        st, _, dsh_status = _http_req(f"{base}/api/dsh-pet/status")
        assert st == 200
        assert dsh_status["mode"] == "self_hosted"
        assert dsh_status["bridge_enabled"] is False
        assert dsh_status["assets"]["assets_ready"] is True
        assert dsh_status["assets"]["assets_count"] == 115
        assert dsh_status["probe"]["reachable"] is True
        assert dsh_status["probe"]["mode"] == "self_hosted"

        # 3b) Catalog + active anim push can name a specific clip
        st, _, catalog = _http_req(f"{base}/api/dsh-pet/catalog")
        assert st == 200 and catalog["ok"] is True
        assert "玩耍" in {c["id"] for c in catalog["catalog"]["categories"]}
        assert "吃什么" in {c["id"] for c in catalog["catalog"]["categories"]}
        assert "preview" in catalog
        assert len(catalog["preview"]["state_pools"]["idle"]) >= 8
        assert len(catalog["preview"]["expression_clips"]) >= 40
        assert len(catalog["preview"]["click"]) >= 7
        assert len(catalog["preview"]["double_click"]) == 27
        st, _, anim = _http_req(
            f"{base}/api/dsh-pet/anim",
            method="POST",
            payload={"clip": "玩水枪", "hold_ms": 5000},
        )
        assert st == 200 and anim["ok"] is True
        assert anim["clip"] == "玩水枪.webm"
        assert anim["orb"]["pet_anim"]["clip"] == "玩水枪.webm"
        assert anim["orb"]["pet_anim"]["seq"] >= 1
        st, _, bad = _http_req(
            f"{base}/api/dsh-pet/anim",
            method="POST",
            payload={"clip": "不存在的片段"},
        )
        assert st == 400 and bad["ok"] is False

        # Page distinguishes single vs double poke and schedules boredom.
        assert "onDoublePoke" in pet_page_html
        assert "BOREDOM_MS" in pet_page_html or "boredom_ms" in pet_page_html
        assert "pet_anim" in pet_page_html
        assert "DOUBLE_CLICK_CLIPS" in pet_page_html
        assert "handleDoublePoke" in pet_page_html
        assert "STATE_CLIP_POOLS" in pet_page_html
        assert "悠闲哼歌.webm" in pet_page_html
        assert "睡觉-循环.webm" in pet_page_html
        assert "pickFromStatePool" in pet_page_html
        assert "expressionExplicit" in pet_page_html or "expression_explicit" in pet_page_html
        # Non-explicit auto expression must not block idle state-pool rotation.
        assert "Ignore automatic snapshot.expression" in pet_page_html
        assert "only explicit wins" in pet_page_html

        # 4) Legacy proxy and sync-state endpoints are OFF by default (never call :3080)
        for method, route, body in (
            ("GET", "/api/dsh-pet/proxy/health", None),
            ("GET", "/api/dsh-pet/proxy/dsh-pet-7340/state", None),
            ("POST", "/api/dsh-pet/proxy/dsh-pet-7340/anim", {"name": "待机呼吸休闲"}),
            ("DELETE", "/api/dsh-pet/proxy/dsh-pet-7340/work-status", None),
        ):
            code, _, resp_body = _http_req(f"{base}{route}", method=method, payload=body)
            assert code == 404
            assert resp_body.get("disabled") is True

        st, _, sync_res = _http_req(
            f"{base}/api/dsh-pet/sync-state",
            method="POST",
            payload={"state": "thinking"},
        )
        assert st == 200
        assert sync_res["ok"] is False and sync_res["disabled"] is True

        # 5) Settings-style install writes the active wake face only (single「老爱桌宠」page).
        st, _, inst_res = _http_req(
            f"{base}/api/phonebox/install",
            method="POST",
            payload={"target": "desktop", "public_base_url": base},
        )
        assert st == 200 and inst_res["ok"] is True
        assert inst_res["installed_page_ids"] == [DEFAULT_ORB_PAGE_ID]
        assert inst_res["desktop_page_title"] == "老爱桌宠"
        page_ids = [p["id"] for p in pb.settings["pages"]]
        assert DEFAULT_ORB_PAGE_ID in page_ids
        assert DEFAULT_DSH_PET_PAGE_ID not in page_ids
        orb_page = next(p for p in pb.settings["pages"] if p["id"] == DEFAULT_ORB_PAGE_ID)
        assert orb_page["title"] == "老爱桌宠"

        # Default wake page goes to laoai-orb
        st, _, apk_orb1 = _http_req(
            f"{base}/api/internal/apk/orb",
            method="POST",
            payload={"state": "listening", "subtitle": "我在", "goto_orb": True},
        )
        assert st == 200 and apk_orb1["phonebox_goto"] is True
        assert pb.goto_calls[-1]["page"] == DEFAULT_ORB_PAGE_ID

        # Switch wake page to laoai-dsh-pet via /api/settings
        st, _, updated_settings = _http_req(
            f"{base}/api/settings",
            method="POST",
            payload={"phonebox": {"agent_url": pb.base_url, "orb_page_id": DEFAULT_DSH_PET_PAGE_ID}},
        )
        assert st == 200
        assert updated_settings["phonebox"]["orb_page_id"] == DEFAULT_DSH_PET_PAGE_ID
        saved_toml = local_cfg.read_text(encoding="utf-8")
        assert f'orb_page_id = "{DEFAULT_DSH_PET_PAGE_ID}"' in saved_toml

        # Installing active desktop while wake is dsh-pet writes pet page and retires laoai-orb
        st, _, inst_desktop = _http_req(
            f"{base}/api/phonebox/install",
            method="POST",
            payload={"target": "desktop", "public_base_url": base},
        )
        assert st == 200 and inst_desktop["installed_page_ids"] == [DEFAULT_DSH_PET_PAGE_ID]
        page_ids_after = [p["id"] for p in pb.settings["pages"]]
        assert DEFAULT_DSH_PET_PAGE_ID in page_ids_after
        assert DEFAULT_ORB_PAGE_ID not in page_ids_after
        dsh_page_after = next(p for p in pb.settings["pages"] if p["id"] == DEFAULT_DSH_PET_PAGE_ID)
        assert len(dsh_page_after["widgets"]) == 1
        assert dsh_page_after["title"] == "老爱桌宠"

        # Wake now navigates to laoai-dsh-pet and updates /api/orb snapshot (zero upstream calls!)
        st, _, apk_orb2 = _http_req(
            f"{base}/api/internal/apk/orb",
            method="POST",
            payload={"state": "thinking", "thinking_detail": "思考中…", "goto_orb": True},
        )
        assert st == 200 and apk_orb2["phonebox_goto"] is True
        assert pb.goto_calls[-1]["page"] == DEFAULT_DSH_PET_PAGE_ID

        st, _, orb_snap = _http_req(f"{base}/api/orb")
        assert st == 200 and orb_snap["orb_state"] == "thinking"

        # 6) PhoneBox status, page-json, and host settings HTML checks
        st, _, pb_status = _http_req(f"{base}/api/phonebox/status")
        assert st == 200
        assert pb_status["dsh_pet_bridge_enabled"] is False
        assert pb_status["dsh_pet_proxy_url"] == ""
        option_ids = [o["id"] for o in pb_status["wake_page_options"]]
        assert DEFAULT_ORB_PAGE_ID in option_ids
        assert DEFAULT_DSH_PET_PAGE_ID in option_ids
        assert "user-quota" in option_ids

        st, _, dsh_bundle = _http_req(f"{base}/api/phonebox/page-json?page=dsh_pet")
        assert st == 200
        assert dsh_bundle["bundle"]["pages"][0]["id"] == DEFAULT_DSH_PET_PAGE_ID
        assert DSH_PET_ASSETS_STATIC_PREFIX in dsh_bundle["custom_html"]
        assert "/api/dsh-pet/proxy" not in dsh_bundle["custom_html"]

        st, _, all_bundle = _http_req(f"{base}/api/phonebox/page-json?page=all")
        assert st == 200
        assert [p["id"] for p in all_bundle["bundle"]["pages"]] == [DEFAULT_ORB_PAGE_ID, DEFAULT_DSH_PET_PAGE_ID]

        st, _, settings_html = _http_req(f"{base}/phonebox/settings")
        assert st == 200
        assert 'id="pbWakePageSelect"' in settings_html
        assert 'id="pbInstallDshPetBtn"' in settings_html
        assert 'id="pbInstallAllPagesBtn"' in settings_html
        assert DEFAULT_DSH_PET_PAGE_ID in settings_html
        assert DSH_PET_REPO_URL in settings_html
        assert "CC BY-NC-SA 4.0" in settings_html
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        pb.close()


# ---------------------------------------------------------------------------
# 4. device_wake_bridge: orb_page_id changes goto target (no hardcoded laoai-orb)
# ---------------------------------------------------------------------------


def test_wake_bridge_goto_target_follows_orb_page_id_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    bridge = _load_script_module("device_wake_bridge_dsh_pet_test", SCRIPTS_DIR / "device_wake_bridge.py")
    pb = _MockPhoneBoxAgent().start()
    try:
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

        # Case 1: Server snapshot reports phonebox.orb_page_id == "laoai-dsh-pet"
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

        # Case 2: Server switches back to laoai-orb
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

        # Case 3: Explicit override via PHONEBOX_ORB_PAGE / LX04_PHONEBOX_ORB_PAGE wins
        bridge.PHONEBOX_ORB_PAGE = "custom-pet-page"
        bridge._phonebox_orb_page_explicit = True
        bridge.show_orb(use_adb=False, ui_mode=bridge.UI_MODE_PHONEBOX_PAGE)
        assert pb.goto_calls[-1]["page"] == "custom-pet-page"
    finally:
        bridge._cancel_hangup_timer()
        pb.close()


# ---------------------------------------------------------------------------
# 5. Config validation, legacy allowlist helper, example JSON & public docs attribution
# ---------------------------------------------------------------------------


def test_config_validation_example_layout_and_docs_attribution() -> None:
    # 1) Empty dsh_pet_upstream_url is valid (default); invalid scheme rejected
    validate_config(AppConfig(phonebox=PhoneBoxConfig(dsh_pet_upstream_url="")))
    bad_cfg = AppConfig(phonebox=PhoneBoxConfig(dsh_pet_upstream_url="file:///etc/passwd"))
    with pytest.raises(ConfigError, match="dsh_pet_upstream_url"):
        validate_config(bad_cfg)

    # 2) Legacy opt-in proxy allowlist helper still enforces safety rules if ever enabled
    assert is_allowed_dsh_pet_proxy_path("GET", "/health")[0] is True
    assert is_allowed_dsh_pet_proxy_path("POST", "/shutdown")[0] is False
    assert is_allowed_dsh_pet_proxy_path("POST", "/dsh-pet-7340/voice/speak")[0] is False
    assert is_allowed_dsh_pet_proxy_path("GET", "/dsh-pet-7340/thumb/main/../secret.webm")[0] is False
    assert sanitize_dsh_pet_payload({"ok": True, "apiKey": "x", "nested": {"token": "y", "name": "ok"}}) == {
        "ok": True,
        "nested": {"name": "ok"},
    }

    # 3) Importable PhoneBox page layout example uses self-hosted static webm URLs (no proxy / no :3080 / no drag)
    example_path = REPO_ROOT / "config" / "phonebox-dsh-pet-page.example.json"
    assert example_path.is_file()
    raw_example = example_path.read_text(encoding="utf-8")
    data = json.loads(raw_example)
    assert data["phonebox"] == "pages"
    assert data["version"] == 1
    assert len(data["pages"]) == 1
    page = data["pages"][0]
    assert page["id"] == DEFAULT_DSH_PET_PAGE_ID
    assert len(page["widgets"]) == 1
    assert page == build_dsh_pet_page_config("http://192.168.1.100:8875", idle_return_seconds=300)
    pet_html = page["widgets"][0]["options"]["html"]
    assert DSH_PET_ASSETS_STATIC_PREFIX in pet_html
    assert "/api/dsh-pet/proxy" not in pet_html
    assert ":3080" not in pet_html
    assert "pointermove" not in pet_html

    # 4) Public docs attribute PC2005-cloud/dsh-pet default character assets under CC BY-NC-SA 4.0
    for doc_rel in (
        "README.md",
        "docs/phonebox-companion.md",
        "docs/references.md",
        "docs/roadmap.md",
        "src/lx04_onebot/web/static/dsh-pet-assets/LICENSE-ASSETS.md",
    ):
        doc_text = (REPO_ROOT / doc_rel).read_text(encoding="utf-8")
        assert DSH_PET_REPO_URL in doc_text, f"{doc_rel} must link {DSH_PET_REPO_URL}"
        assert "CC BY-NC-SA 4.0" in doc_text, f"{doc_rel} must mention CC BY-NC-SA 4.0"


def test_dsh_pet_seamless_dual_video_and_centered_caption_scroll() -> None:
    """Lock in no-flash dual-video clip swaps, orb-parity centered scrolling captions, and default orb page id."""
    assert DEFAULT_ORB_PAGE_ID == "laoai-orb"
    assert PhoneBoxConfig().orb_page_id == "laoai-orb"

    pet_html = (REPO_ROOT / "src" / "lx04_onebot" / "web" / "static" / "phonebox-dsh-pet.html").read_text(
        encoding="utf-8"
    )
    orb_html = (REPO_ROOT / "src" / "lx04_onebot" / "web" / "static" / "phonebox-orb.html").read_text(
        encoding="utf-8"
    )

    # 1) Dual <video> A/B seamless swap: cold-start shield only, never re-shown on subsequent clip changes
    assert pet_html.count("<video ") == 2
    assert 'id="petVideo" data-slot="a"' in pet_html
    assert 'id="petVideoB" data-slot="b"' in pet_html
    assert ".pet-video.is-loading" in pet_html
    assert ".pet-video.is-prev" in pet_html
    assert ".pet-video.is-active.is-ready" in pet_html
    assert "var hasFirstFrame = false;" in pet_html
    assert "if (!hasFirstFrame)" in pet_html
    assert 'actorEl.classList.add("is-ready")' in pet_html
    assert 'actorEl.classList.remove("is-ready")' not in pet_html
    assert "markVideoPending" not in pet_html
    assert "canReuseBuffered" in pet_html
    assert "if (pendingSwap) return;" in pet_html
    assert 'setFallback(true)' in pet_html

    # 2) Overlaid compact bottom caption dock + orb-parity centered scrolling UX
    assert ".cap-pane {" in pet_html
    assert "position: absolute;" in pet_html
    assert "max-height: 64px;" in pet_html
    assert "align-items: center;" in pet_html
    assert ".cap-think-head {" in pet_html
    assert "width: 72%;" in pet_html
    assert ".cap-tscroll.has-stream" in pet_html
    assert ".cap-a-box.is-scrollable { text-align: left; }" in pet_html
    assert ".pb-ai-scroll.is-scrollable { text-align: left; }" in orb_html
    assert "scrollStartAt = Date.now() + 1200;" in pet_html
    assert "updateScrollableClass()" in pet_html
    assert "questionTimer = setTimeout(" in pet_html
    assert "2200" in pet_html
    assert "ttsDurMs > 2500" in pet_html
    assert "scrollPos = Math.min(maxScroll, scrollPos + speed * dt);" in pet_html

    # 3) Exported PhoneBox example JSON stays synced with dual-video + centered caption widgets
    example_path = REPO_ROOT / "config" / "phonebox-dsh-pet-page.example.json"
    example_data = json.loads(example_path.read_text(encoding="utf-8"))
    example_widgets = example_data["pages"][0]["widgets"]
    assert len(example_widgets) == 1  # single 12x6 widget; caption dock overlaid (no grid-gap line)
    w_pet = example_widgets[0]
    w_cap = w_pet  # caption dock lives inside the same widget now
    assert w_pet["options"]["html"].count("<video ") == 2
    assert "markVideoPending" not in w_pet["options"]["html"]
    assert 'actor.classList.remove("is-ready")' not in w_pet["options"]["html"]
    assert ".cap-a-box.is-scrollable" in w_cap["options"]["html"]
    assert "align-items: center" in w_cap["options"]["html"]

    # 4) Unified desktop session shell, stop button, status badge, and background hooks across both pages
    assert 'src="/static/desktop-session-shell.js"' in orb_html
    assert 'src="/static/desktop-session-shell.js"' in pet_html
    assert 'data-desktop-plugin="aora-bot"' in orb_html
    assert 'data-desktop-plugin="dsh-pet"' in pet_html
    assert 'id="pbStopBtn"' in orb_html
    assert 'id="cstop"' in pet_html
    assert 'id="pbBadge"' in orb_html
    assert 'id="petBadge"' in pet_html
    assert "has-custom-bg" in orb_html
    assert "has-custom-bg" in pet_html
    assert 'id="cstop"' in w_cap["options"]["html"]
    assert "/api/orb/stop" in w_pet["options"]["html"]
    assert "/api/orb/stop" in w_cap["options"]["html"]

