"""PhoneBox keeps one desktop-face page titled「老爱桌宠」.

Settings chooses aora-bot / dsh-pet / 江念雪; writing to the speaker updates that
single page and retires the legacy companion page (老爱表情球 / laoai-orb) without
touching unrelated pages such as Home.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from lx04_onebot.config import load_config, save_config_toml
from lx04_onebot.phonebox import (
    COMPANION_DESKTOP_PAGE_IDS,
    DEFAULT_DESKTOP_PAGE_TITLE,
    DEFAULT_DSH_PET_PAGE_ID,
    DEFAULT_ORB_PAGE_ID,
    PhoneBoxClient,
)
from lx04_onebot.web.runtime import PreviewRuntime
from lx04_onebot.web.server import create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]


class _MockPhoneBoxAgent:
    def __init__(self) -> None:
        self.settings: dict[str, Any] = {
            "theme": "dark",
            "display": {"minDwellSec": 0, "switchCountdownSec": 0},
            "pages": [
                {"id": "home", "title": "Home", "icon": "🏠", "enabled": True, "idleSec": 0, "widgets": []},
                {"id": "Sessions", "title": "Sessions", "icon": "💬", "enabled": True, "idleSec": 0, "widgets": []},
                {
                    "id": DEFAULT_ORB_PAGE_ID,
                    "title": "老爱表情球",
                    "icon": "⚪",
                    "enabled": True,
                    "idleSec": 300,
                    "widgets": [
                        {
                            "id": "legacy-orb",
                            "type": "html",
                            "options": {"url": "", "html": "/static/dsh-pet-assets/webm"},
                        }
                    ],
                },
                {
                    "id": DEFAULT_DSH_PET_PAGE_ID,
                    "title": "老爱桌宠",
                    "icon": "🐾",
                    "enabled": True,
                    "idleSec": 300,
                    "widgets": [
                        {
                            "id": "legacy-pet",
                            "type": "html",
                            "options": {"url": "", "html": "/static/dsh-pet-assets/webm"},
                        }
                    ],
                },
            ],
            "shortcuts": [],
        }
        self.put_count = 0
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

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


def _http_json(method: str, url: str, payload: dict | None = None) -> tuple[int, dict]:
    from http.client import HTTPConnection
    from urllib.parse import urlparse

    parsed = urlparse(url)
    conn = HTTPConnection(parsed.hostname, parsed.port, timeout=8)
    body = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8")
    conn.close()
    data = json.loads(raw) if raw else {}
    return resp.status, data


def test_companion_constants() -> None:
    assert DEFAULT_DESKTOP_PAGE_TITLE == "老爱桌宠"
    assert COMPANION_DESKTOP_PAGE_IDS == frozenset({DEFAULT_ORB_PAGE_ID, DEFAULT_DSH_PET_PAGE_ID})


def test_client_retires_legacy_orb_when_writing_jiangnianxue() -> None:
    pb = _MockPhoneBoxAgent().start()
    try:
        client = PhoneBoxClient(pb.base_url, timeout=3.0)
        res = client.install_companion_pages(
            "http://192.168.1.10:8875",
            include_orb_page=False,
            include_dsh_pet_page=True,
            dsh_pet_page_id=DEFAULT_DSH_PET_PAGE_ID,
            dsh_pet_title=DEFAULT_DESKTOP_PAGE_TITLE,
            dsh_pet_character="jiangnianxue",
        )
        assert res.ok is True
        assert res.installed_page_ids == (DEFAULT_DSH_PET_PAGE_ID,)
        ids = [p["id"] for p in pb.settings["pages"]]
        assert ids.count(DEFAULT_DSH_PET_PAGE_ID) == 1
        assert DEFAULT_ORB_PAGE_ID not in ids
        assert "home" in ids and "Sessions" in ids
        pet = next(p for p in pb.settings["pages"] if p["id"] == DEFAULT_DSH_PET_PAGE_ID)
        assert pet["title"] == "老爱桌宠"
        html = pet["widgets"][0]["options"]["html"]
        assert "/static/jiangnianxue-pet-assets/webm" in html
        assert "待机呼吸.webm" in html
        assert "抱书思考.webm" in html
    finally:
        pb.close()


def test_settings_desktop_install_merges_to_single_pet_page(tmp_path: Path) -> None:
    pb = _MockPhoneBoxAgent().start()
    try:
        cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
        from dataclasses import replace

        cfg = replace(
            cfg,
            phonebox=replace(
                cfg.phonebox,
                enabled=True,
                agent_url=pb.base_url,
                orb_page_id=DEFAULT_DSH_PET_PAGE_ID,
                orb_page_title="老爱表情球",
                dsh_pet_page_id=DEFAULT_DSH_PET_PAGE_ID,
                dsh_pet_page_title="老爱桌宠",
                dsh_pet_character="jiangnianxue",
            ),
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
            st, res = _http_json(
                "POST",
                f"{base}/api/phonebox/install",
                {"target": "desktop", "public_base_url": base},
            )
            assert st == 200 and res["ok"] is True
            assert res["installed_page_ids"] == [DEFAULT_DSH_PET_PAGE_ID]
            assert res["desktop_page_title"] == "老爱桌宠"
            assert res["retired_other_companion_pages"] is True

            ids = [p["id"] for p in pb.settings["pages"]]
            assert DEFAULT_DSH_PET_PAGE_ID in ids
            assert DEFAULT_ORB_PAGE_ID not in ids
            assert "home" in ids and "Sessions" in ids
            pet = next(p for p in pb.settings["pages"] if p["id"] == DEFAULT_DSH_PET_PAGE_ID)
            assert pet["title"] == "老爱桌宠"
            assert "/static/jiangnianxue-pet-assets/webm" in pet["widgets"][0]["options"]["html"]

            # Switching to aora-bot retires the pet page and keeps unrelated pages.
            st, _ = _http_json(
                "POST",
                f"{base}/api/settings",
                {"phonebox": {"orb_page_id": DEFAULT_ORB_PAGE_ID, "dsh_pet_character": "default"}},
            )
            assert st == 200
            st, res2 = _http_json(
                "POST",
                f"{base}/api/phonebox/install",
                {"target": "desktop", "public_base_url": base},
            )
            assert st == 200 and res2["installed_page_ids"] == [DEFAULT_ORB_PAGE_ID]
            ids2 = [p["id"] for p in pb.settings["pages"]]
            assert DEFAULT_ORB_PAGE_ID in ids2
            assert DEFAULT_DSH_PET_PAGE_ID not in ids2
            assert "home" in ids2 and "Sessions" in ids2
            orb = next(p for p in pb.settings["pages"] if p["id"] == DEFAULT_ORB_PAGE_ID)
            assert orb["title"] == "老爱桌宠"
            assert "aora-bot" in orb["widgets"][0]["options"]["html"] or "pbAora" in orb["widgets"][0]["options"]["html"] or "orb" in orb["widgets"][0]["options"]["html"]
        finally:
            server.shutdown()
    finally:
        pb.close()
