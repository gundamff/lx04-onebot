"""Tests for user-facing settings wizard revamp, Step 5 desktop selector + Aora config, speaker Aora orb, and doc split."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import PhoneBoxConfig, load_config, save_config_toml
from lx04_onebot.phonebox import (
    DEFAULT_DSH_PET_PAGE_ID,
    DEFAULT_ORB_PAGE_ID,
    build_custom_html_orb_snippet,
    build_orb_page_config,
    build_orb_push_payload,
)
from lx04_onebot.web.runtime import PreviewRuntime
from lx04_onebot.web.server import create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = REPO_ROOT / "src" / "lx04_onebot" / "web" / "static"


def _http_req(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=8.0) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        ct = resp.headers.get("Content-Type", "")
        if "application/json" in ct:
            return resp.status, json.loads(raw)
        return resp.status, raw


def test_phonebox_settings_user_facing_copy_and_step5_controls() -> None:
    html = (STATIC_DIR / "phonebox-settings.html").read_text(encoding="utf-8")

    # Goal A: Engineering/delivery jargon removed
    for forbidden in (
        "已交付",
        "尚未交付",
        "Path B",
        "官方截流",
        "APK :8876",
        "只写入本机 secrets",
        "不进仓库",
        "有 MiMo Key 优先 MiMo",
        "PhoneBox 表情球",
        "config.local.toml",
    ):
        assert forbidden not in html, f"Unexpected engineering copy left in phonebox-settings.html: {forbidden!r}"

    # Goal A + B: User-facing labels & Step 5 Speaker Desktop Configuration
    for expected in (
        "原生小爱同学唤醒",
        "当前推荐组合",
        "自动选择",
        "保存在本机，不会上传",
        "即将推出",
        "音箱桌面配置",
        "写入音箱桌面",
        'id="petCardOrb"',
        'id="petCardDshPet"',
        'id="pbOrbStylePanel"',
        'id="pbDshPetPanel"',
        'id="pbAoraCharacter"',
        'id="pbAoraStyle"',
        'id="pbAoraVariant"',
        'id="pbAoraColor"',
        'id="pbAoraFace"',
        'id="pbWriteDesktopBtn"',
        "Powered by",
        "Aora Bot",
    ):
        assert expected in html, f"Missing expected UI token in phonebox-settings.html: {expected!r}"

    # Default page ID constant remains laoai-orb
    assert DEFAULT_ORB_PAGE_ID == "laoai-orb"
    assert PhoneBoxConfig().orb_page_id == "laoai-orb"


def test_settings_aora_display_persistence_feeds_orb_api_and_phonebox_snippet(tmp_path: Path) -> None:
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
        base = f"http://127.0.0.1:{server.server_address[1]}"

        # Save Aora detailed appearance via /api/settings (same path as Step 5)
        st, updated = _http_req(
            f"{base}/api/settings",
            method="POST",
            payload={
                "display": {
                    "aora_character": "mochi",
                    "aora_style": "pixel",
                    "aora_variant": "crisp",
                    "aora_color": "cyan",
                    "aora_face": "sparkle",
                },
                "phonebox": {
                    "orb_page_id": DEFAULT_ORB_PAGE_ID,
                },
            },
        )
        assert st == 200
        disp = updated["settings"]["display"]
        assert disp["aora_character"] == "mochi"
        assert disp["aora_style"] == "pixel"
        assert disp["aora_variant"] == "crisp"
        assert disp["aora_color"] == "cyan"
        assert disp["aora_face"] == "sparkle"

        # Persisted into [display] of config.local.toml
        saved_toml = local_cfg.read_text(encoding="utf-8")
        assert 'aora_character = "mochi"' in saved_toml
        assert 'aora_style = "pixel"' in saved_toml
        assert 'aora_variant = "crisp"' in saved_toml
        assert 'aora_color = "cyan"' in saved_toml
        assert 'aora_face = "sparkle"' in saved_toml

        # Reflected in /api/orb snapshot & push payload
        st, orb_snap = _http_req(f"{base}/api/orb")
        assert st == 200
        assert orb_snap["display"]["aora_character"] == "mochi"
        assert orb_snap["display"]["aora_style"] == "pixel"
        pushed = build_orb_push_payload(orb_snap)
        assert pushed["display"]["aora_character"] == "mochi"
        assert pushed["display"]["aora_variant"] == "crisp"

        # Pre-seeded into /api/phonebox/page-json custom HTML snippet
        st, bundle_res = _http_req(f"{base}/api/phonebox/page-json?page=orb")
        assert st == 200
        snippet = bundle_res["custom_html"]
        assert "<aora-bot" in snippet
        assert 'character="mochi"' in snippet
        assert 'style-id="pixel"' in snippet
        assert 'variant="crisp"' in snippet
        assert 'color="cyan"' in snippet
        assert 'face="sparkle"' in snippet
        assert "/static/vendor/aora-bot/aora-bot.js" in snippet

        # Switching to laoai-dsh-pet preserves saved display.aora_* untouched
        st, updated2 = _http_req(
            f"{base}/api/settings",
            method="POST",
            payload={"phonebox": {"orb_page_id": DEFAULT_DSH_PET_PAGE_ID}},
        )
        assert st == 200
        assert updated2["phonebox"]["orb_page_id"] == DEFAULT_DSH_PET_PAGE_ID
        assert updated2["settings"]["display"]["aora_character"] == "mochi"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        runtime.close()


def test_speaker_orb_aora_state_mapping_and_fallback_in_node() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    custom_html = build_custom_html_orb_snippet(
        "http://127.0.0.1:8875",
        home_page="home",
        idle_return_seconds=300,
        display_config={
            "aora_character": "beep",
            "aora_style": "vector",
            "aora_variant": "neon",
            "aora_color": "cyan",
            "aora_face": "screen",
        },
    )
    page_cfg = build_orb_page_config(
        "http://127.0.0.1:8875",
        display_config={"aora_character": "beep", "aora_style": "vector", "aora_variant": "neon"},
    )
    assert 'character="beep"' in page_cfg["widgets"][0]["options"]["html"]

    orb_html = (STATIC_DIR / "phonebox-orb.html").read_text(encoding="utf-8")

    # Verify both custom snippet and phonebox-orb.html dynamically drive <aora-bot> attributes
    for label, doc, aora_id, api_name, apply_fn in (
        ("custom_html", custom_html, "aoraEl", "Lx04CustomOrb", "applySnap"),
        ("phonebox_orb", orb_html, "pbAoraEl", "Lx04PhoneBoxOrb", "applySnapshot"),
    ):
        m = re.search(r"<script>(.*)</script>", doc, re.S)
        assert m is not None, f"missing <script> in {label}"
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
                id, className: '', textContent: '', style: {}, attrs: {},
                scrollTop: 0, scrollHeight: 80, clientHeight: 40, children: [],
                setAttribute(k, v) { this.attrs[k] = String(v); },
                removeAttribute(k) { delete this.attrs[k]; },
                hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); },
                getAttribute(k) { return this.attrs[k]; },
                addEventListener() {},
                querySelectorAll() { return this.children; },
              };
              el.classList = makeClassList(el);
              return el;
            }
            const ids = [
              'w','q','abox','a','wingL','wingR','mouth','orb','homeBtn',
              'tlabel','telapsed','tbar','tscroll','ttext','aoraEl',
              'pbStage','pbWave','pbWaveMirror','pbMouth','pbUserLine',
              'pbThinkLabel','pbThinkElapsed','pbThinkBar','pbThinkScroll','pbThinkText',
              'pbAiScroll','pbAiLine','pbHomeBtn','pbOrb','pbAoraEl'
            ];
            const els = {};
            for (const id of ids) els[id] = makeEl(id);
            for (let i = 0; i < 5; i++) {
              els.wingL.children.push(makeEl('l'+i));
              els.wingR.children.push(makeEl('r'+i));
              els.pbWave.children.push(makeEl('pl'+i));
              els.pbWaveMirror.children.push(makeEl('pr'+i));
            }
            let injectedScript = null;
            global.document = {
              getElementById: (id) => els[id] || null,
              head: { appendChild: (s) => { injectedScript = s; if (s.onload) s.onload(); } },
              createElement: () => ({ noModule: true }),
            };
            global.window = {
              innerHeight: 480,
              location: { search: '' },
              addEventListener: () => {},
              phonebox: { goto: () => {}, on: () => {} },
              customElements: {
                define: () => {},
                get: () => undefined,
                whenDefined: () => Promise.resolve(),
              },
            };
            global.fetch = () => Promise.resolve({ ok: false, json: () => Promise.resolve(null) });
            global.requestAnimationFrame = () => 1;
            global.setInterval = () => 1;
            global.setTimeout = () => 1;
            global.clearTimeout = () => {};
            """
            + script_body
            + f"""
            (async () => {{
              await Promise.resolve();
              await Promise.resolve();
              if (!injectedScript || injectedScript.type !== 'module' || !injectedScript.src.includes('/static/vendor/aora-bot/aora-bot.js')) {{
                throw new Error('aora-bot.js module not injected: ' + JSON.stringify(injectedScript));
              }}
              const api = global.window.{api_name};
              const aora = els.{aora_id};
              const pairs = [
                ['idle', 'idle'],
                ['listening', 'listening'],
                ['thinking', 'thinking'],
                ['speaking', 'dictating'],
                ['error', 'confused'],
              ];
              let seq = 1;
              for (const [orbSt, expectedAora] of pairs) {{
                api.{apply_fn}({{
                  orb_state: orbSt,
                  state_seq: seq++,
                  display: {{
                    aora_character: 'miso',
                    aora_style: 'vector',
                    aora_variant: 'sticker',
                    aora_color: 'orange',
                    aora_face: 'cute',
                  }},
                }});
                if (aora.attrs['state'] !== expectedAora) {{
                  throw new Error(orbSt + ' mapped to ' + aora.attrs['state'] + ', expected ' + expectedAora);
                }}
                if (aora.attrs['character'] !== 'miso' || aora.attrs['variant'] !== 'sticker' || aora.attrs['color'] !== 'orange' || aora.attrs['face'] !== 'cute') {{
                  throw new Error('display.aora_* not applied: ' + JSON.stringify(aora.attrs));
                }}
              }}
              const rootEl = '{label}' === 'custom_html' ? els.w : els.pbStage;
              if (!rootEl.className.includes('has-aora')) {{
                throw new Error('has-aora class lost after applySnapshot: ' + rootEl.className);
              }}
              console.log('AORA_SPEAKER_OK_' + '{label}');
            }})().catch((e) => {{ console.error(e); process.exit(1); }});
            """
        )
        proc = subprocess.run(
            [node, "-e", harness],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=10,
        )
        assert f"AORA_SPEAKER_OK_{label}" in proc.stdout

    # webview-compat.js loads aora-bot.js as ES module
    compat_js = (STATIC_DIR / "webview-compat.js").read_text(encoding="utf-8")
    assert "Compat.features.esModules" in compat_js
    assert 'loadScript("/static/vendor/aora-bot/aora-bot.js", { module: true })' in compat_js


def test_contributing_and_public_docs_layering() -> None:
    contrib = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "PhoneBox" in contrib
    assert "Nabu" in contrib
    assert "不反编译" in contrib
    assert "不 fork" in contrib
    assert "不 vendor" in contrib

    for rel in (
        "README.md",
        "docs/phonebox-companion.md",
        "docs/architecture.md",
        "docs/references.md",
        "docs/roadmap.md",
        "docs/modules.md",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "CONTRIBUTING.md" in text, f"{rel} should link CONTRIBUTING.md"
        for forbidden in ("不反编译", "不 fork", "不 vendor", "X08E", "Nabu", "跨机型", "家里 X1"):
            assert forbidden not in text, f"{rel} should not contain contributor/internal phrase {forbidden!r}"
