"""Settings wizard can pick 江念雪 and persist it onto the speaker desktop page.

Covers:
- phonebox.dsh_pet_character persists (default stays "default"; unknown falls back).
- Saving settings does not clobber an existing orb_page_id / character when omitted.
- Page URLs and custom-HTML / URL-widget builds carry ?character=jiangnianxue.
- phonebox-settings.html uses one flat desktop-face dropdown (aora-bot / dsh-pet / 江念雪).
"""

from __future__ import annotations

import json
import threading
from http.client import HTTPConnection
from pathlib import Path

from lx04_onebot.config import PhoneBoxConfig, load_config, save_config_toml
from lx04_onebot.phonebox.dsh_pet import (
    build_custom_html_dsh_pet_widget_snippet,
    build_dsh_pet_page_config,
    normalize_pet_character,
    with_pet_character_query,
)
from lx04_onebot.web.runtime import PreviewRuntime
from lx04_onebot.web.server import create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = REPO_ROOT / "src" / "lx04_onebot" / "web" / "static"


def _http_json(method: str, url: str, payload: dict | None = None) -> tuple[int, dict]:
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


def test_normalize_and_url_helper() -> None:
    assert normalize_pet_character("jiangnianxue") == "jiangnianxue"
    assert with_pet_character_query("/phonebox/dsh-pet?home=home", "default") == "/phonebox/dsh-pet?home=home"
    assert (
        with_pet_character_query("/phonebox/dsh-pet?home=home", "jiangnianxue")
        == "/phonebox/dsh-pet?home=home&character=jiangnianxue"
    )
    assert with_pet_character_query("/phonebox/dsh-pet", "jiangnianxue") == "/phonebox/dsh-pet?character=jiangnianxue"


def test_phonebox_config_default_character_and_roundtrip(tmp_path: Path) -> None:
    from dataclasses import replace

    assert PhoneBoxConfig().dsh_pet_character == "default"
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    assert cfg.phonebox.dsh_pet_character == "default"
    updated = replace(cfg, phonebox=replace(cfg.phonebox, dsh_pet_character="jiangnianxue"))
    out = save_config_toml(updated, tmp_path / "config.local.toml")
    reloaded = load_config(out)
    assert reloaded.phonebox.dsh_pet_character == "jiangnianxue"
    text = out.read_text(encoding="utf-8")
    assert 'dsh_pet_character = "jiangnianxue"' in text


def test_build_dsh_pet_page_embeds_jiangnianxue_assets() -> None:
    page = build_dsh_pet_page_config(
        "http://192.168.1.10:8875",
        character="jiangnianxue",
        use_url_widget=False,
    )
    html = page["widgets"][0]["options"]["html"]
    assert "/static/jiangnianxue-pet-assets/webm" in html
    assert "待机呼吸.webm" in html
    assert "抱书思考.webm" in html
    # Default character markers must not dominate when jiangnianxue is selected.
    assert "待机呼吸休闲.webm" not in html

    url_page = build_dsh_pet_page_config(
        "http://192.168.1.10:8875",
        character="jiangnianxue",
        use_url_widget=True,
    )
    url = url_page["widgets"][0]["options"]["url"]
    assert "character=jiangnianxue" in url
    assert "/phonebox/dsh-pet-widget" in url

    default_snip = build_custom_html_dsh_pet_widget_snippet("http://127.0.0.1:8875")
    assert "/static/dsh-pet-assets/webm" in default_snip
    assert "待机呼吸休闲.webm" in default_snip


def test_settings_html_has_flat_desktop_face_dropdown() -> None:
    html = (STATIC_DIR / "phonebox-settings.html").read_text(encoding="utf-8")
    assert 'id="pbDesktopFace"' in html
    assert 'value="aora-bot"' in html
    assert 'value="dsh-pet"' in html
    assert 'value="jiangnianxue"' in html
    assert "江念雪" in html
    assert "DESKTOP_FACE_OPTIONS" in html
    assert "dsh_pet_character" in html
    # No card chooser / nested secondary character dropdown.
    assert 'id="petCardOrb"' not in html
    assert 'id="petCardDshPet"' not in html
    assert 'id="pbDshPetCharacter"' not in html


def test_settings_persist_character_and_expose_urls(tmp_path: Path) -> None:
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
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
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"

        # Preserve existing desktop when character omitted from a partial update path:
        # first set dsh-pet + jiangnianxue, then update only background without character key
        # via update_phonebox_config (API that can omit fields).
        st, updated = _http_json(
            "POST",
            f"{base}/api/settings",
            {
                "phonebox": {
                    "orb_page_id": "laoai-dsh-pet",
                    "dsh_pet_character": "jiangnianxue",
                }
            },
        )
        assert st == 200
        assert updated["phonebox"]["orb_page_id"] == "laoai-dsh-pet"
        assert updated["phonebox"]["dsh_pet_character"] == "jiangnianxue"

        st, status = _http_json("GET", f"{base}/api/phonebox/status")
        assert st == 200
        assert "character=jiangnianxue" in status["dsh_pet_page_url"]
        assert "character=jiangnianxue" in status["dsh_pet_widget_url"]

        st, bundle = _http_json(
            "GET",
            f"{base}/api/phonebox/page-json?page=dsh_pet&use_url_widget=0&base_url=http://192.168.1.10:8875",
        )
        assert st == 200
        assert "/static/jiangnianxue-pet-assets/webm" in bundle["custom_html"]
        assert "character=jiangnianxue" in bundle["dsh_pet_page_url"]

        # Omitting dsh_pet_character must keep the saved value (never reset desktop/character).
        st, updated2 = _http_json(
            "POST",
            f"{base}/api/phonebox/config",
            {"desktop_bg_color": "#112233"},
        )
        assert st == 200
        pb2 = updated2["phonebox"]
        assert pb2["dsh_pet_character"] == "jiangnianxue"
        assert pb2["orb_page_id"] == "laoai-dsh-pet"
        assert pb2["desktop_bg_color"] == "#112233"

        # Unknown character falls back to default on save.
        st, updated3 = _http_json(
            "POST",
            f"{base}/api/settings",
            {"phonebox": {"dsh_pet_character": "nope"}},
        )
        assert st == 200
        assert updated3["phonebox"]["dsh_pet_character"] == "default"
        # orb_page_id must stay as previously saved dsh-pet
        assert updated3["phonebox"]["orb_page_id"] == "laoai-dsh-pet"
    finally:
        server.shutdown()
