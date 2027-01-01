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
    build_dsh_pet_page_config,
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
        "保存并写入音箱桌面",
        "只保留一个页面「老爱桌宠」",
        'id="pbDesktopFace"',
        'value="aora-bot"',
        'value="dsh-pet"',
        'value="jiangnianxue"',
        'id="pbOrbStylePanel"',
        'id="pbDshPetPanel"',
        'id="pbAoraCharacter"',
        'id="pbAoraStyle"',
        'id="pbAoraVariant"',
        'id="pbAoraColor"',
        'id="pbAoraFace"',
        'id="pbWriteDesktopBtn"',
        'target: target || "desktop"',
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
            [node, "-"],
            input=harness,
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


def test_wizard_step3_backend_types_step5_card_names_dsh_preview_and_bg_ui() -> None:
    """Verify Requirements 1, 2, 3, and 6 in phonebox-settings.html."""
    html = (STATIC_DIR / "phonebox-settings.html").read_text(encoding="utf-8")

    # 1) Step 3: user-facing backend type selector first; no raw WS jargon as primary option
    assert 'id="backendTypeSelect"' in html
    for opt in ('value="astrbot"', 'value="dsh"', 'value="grok_bot"', 'value="hermes"', 'value="local_echo"', 'value="offline_mock"'):
        assert opt in html
    for label in ("AstrBot", "DSH", "Grok Bot", "Hermes", "本机回声测试"):
        assert label in html
    assert 'id="backendRemotePanel"' in html
    assert 'id="obAccessToken"' in html
    assert "反向 WebSocket（连 AstrBot）" not in html

    # 2) Step 5: flat desktop-face dropdown (aora-bot / dsh-pet / 江念雪)
    face_m = re.search(r'id="pbDesktopFace"[^>]*>.*?</select>', html, re.S)
    assert face_m is not None
    face_html = face_m.group(0)
    assert 'value="aora-bot"' in face_html
    assert 'value="dsh-pet"' in face_html
    assert 'value="jiangnianxue"' in face_html
    assert "江念雪" in face_html
    assert 'id="petCardOrb"' not in html
    assert 'id="petCardDshPet"' not in html

    # 3) Step 5: dsh-pet live preview with state chips, poke button, and clean error fallback
    for token in (
        'id="pbDshPetPreviewStage"',
        'id="pbDshPetPreviewVideo"',
        'id="pbDshPetPreviewFallback"',
        'id="pbDshPetStateChips"',
        'id="pbDshPetPokeBtn"',
        'id="pbDshPetDoublePokeBtn"',
        "DSH_PET_STATE_POOLS",
        "悠闲哼歌.webm",
        "/api/dsh-pet/catalog",
        "对应全量桌宠片段",
        "DSH_PREVIEW_DOUBLE_TAP_MS",
        "doublePokeDshPetPreview",
        'data-dsh-state="idle"',
        'data-dsh-state="listening"',
        'data-dsh-state="thinking"',
        'data-dsh-state="speaking"',
        'data-dsh-state="error"',
        "setDshPreviewFallback(true)",
    ):
        assert token in html, f"Missing dsh-pet preview token: {token}"

    # 6) Step 5: configurable background UI shared by both desktops
    for token in (
        'id="pbBgPanel"',
        'id="pbBgType"',
        'id="pbBgColor"',
        'id="pbBgColorPicker"',
        'id="pbBgGradient"',
        'id="pbBgGradientPreset"',
        'id="pbBgImageUrl"',
        "applyBackgroundPreview()",
    ):
        assert token in html, f"Missing desktop background UI token: {token}"


def test_backend_type_and_desktop_background_persistence_and_validation(tmp_path: Path) -> None:
    """Verify Requirements 1 & 6: backend_type and desktop_bg_* persist safely and reach /api/orb + widgets."""
    from lx04_onebot.config import ConfigError
    from lx04_onebot.phonebox import build_custom_html_dsh_pet_widget_snippet, build_custom_html_caption_widget_snippet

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

        # Save user-facing backend_type="grok_bot" + token + gradient desktop background
        st, updated = _http_req(
            f"{base}/api/settings",
            method="POST",
            payload={
                "connection": {
                    "backend_type": "grok_bot",
                    "reverse_ws_url": "ws://192.168.1.50:6199/ws",
                    "access_token": "tok-local-only",
                },
                "phonebox": {
                    "desktop_bg_type": "gradient",
                    "desktop_bg_color": "#070b14",
                    "desktop_bg_gradient": "linear-gradient(135deg, #06131a 0%, #0d2b36 52%, #071418 100%)",
                    "desktop_bg_image_url": "",
                },
            },
        )
        assert st == 200
        assert updated["settings"]["connection"]["backend_type"] == "grok_bot"
        assert updated["settings"]["connection"]["mode"] == "reverse_ws"
        assert updated["settings"]["connection"]["has_access_token"] is True
        assert updated["phonebox"]["desktop_bg_type"] == "gradient"
        assert updated["phonebox"]["desktop_bg_color"] == "#070b14"

        # Secret never leaks into config.local.toml
        saved_toml = local_cfg.read_text(encoding="utf-8")
        assert 'backend_type = "grok_bot"' in saved_toml
        assert 'desktop_bg_type = "gradient"' in saved_toml
        assert "tok-local-only" not in saved_toml

        # /api/orb and push payload expose background fields
        st_orb, snap = _http_req(f"{base}/api/orb")
        assert st_orb == 200
        assert snap["onebot_backend_type"] == "grok_bot"
        assert snap["phonebox"]["desktop_bg_type"] == "gradient"
        assert "linear-gradient(135deg, #06131a" in snap["phonebox"]["desktop_bg_gradient"]
        push_payload = build_orb_push_payload(snap)
        assert push_payload["phonebox"]["desktop_bg_type"] == "gradient"

        # Custom HTML snippets for BOTH aora-bot and dsh-pet embed initial background config
        bg_cfg = snap["phonebox"]
        orb_snip = build_custom_html_orb_snippet(base, background_config=bg_cfg)
        pet_snip = build_custom_html_dsh_pet_widget_snippet(base, background_config=bg_cfg)
        cap_snip = build_custom_html_caption_widget_snippet(base, background_config=bg_cfg)
        assert "#06131a" in orb_snip
        assert "#06131a" in pet_snip
        assert "#06131a" in cap_snip

        # Unsafe background values are rejected cleanly
        with pytest.raises(ConfigError):
            runtime.update_phonebox_config({"desktop_bg_color": "red; background:url(x)"})
        with pytest.raises(ConfigError):
            runtime.update_phonebox_config({"desktop_bg_gradient": "url(javascript:alert(1))"})
        with pytest.raises(ConfigError):
            runtime.update_phonebox_config({"desktop_bg_image_url": "javascript:alert(1)"})

        # Legacy config without backend_type / desktop_bg_* loads with safe defaults
        legacy_toml = tmp_path / "legacy.toml"
        legacy_toml.write_text(
            '[device]\nexpected_model = "LX04"\n[onebot]\nmode = "local_echo_ws"\n[phonebox]\norb_page_id = "laoai-orb"\n',
            encoding="utf-8",
        )
        legacy_cfg = load_config(legacy_toml)
        assert legacy_cfg.onebot.backend_type == ""
        assert legacy_cfg.phonebox.desktop_bg_type == "solid"
        assert legacy_cfg.phonebox.desktop_bg_color == "#000000"
    finally:
        server.shutdown()
        server.server_close()
        runtime.close()


def test_desktop_session_shell_unified_click_stop_state_mapping_and_bg_in_node(tmp_path: Path) -> None:
    """Run the standalone desktop pages and the real PhoneBox installation HTML."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    shell_js = (STATIC_DIR / "desktop-session-shell.js").read_text(encoding="utf-8")
    # Android 8.1 WebView ES5 syntax check
    stripped = re.sub(r"/\*.*?\*/", "", shell_js, flags=re.S)
    stripped = re.sub(r"(^|[^:])//.*?$", r"\1", stripped, flags=re.M)
    stripped = re.sub(r'"(?:\\.|[^"\\])*"', '""', stripped)
    stripped = re.sub(r"'(?:\\.|[^'\\])*'", "''", stripped)
    assert "?." not in stripped
    assert "??" not in stripped
    assert "replaceAll(" not in stripped

    orb_html = (STATIC_DIR / "phonebox-orb.html").read_text(encoding="utf-8")
    pet_html = (STATIC_DIR / "phonebox-dsh-pet.html").read_text(encoding="utf-8")
    orb_script = re.search(r"<script>(.*)</script>", orb_html, re.S)
    pet_script = re.search(r"<script>(.*)</script>", pet_html, re.S)
    assert orb_script is not None and pet_script is not None

    widget_paths = []
    for character in ("jiangnianxue", "default"):
        page = build_dsh_pet_page_config("http://127.0.0.1:8875", character=character)
        path = tmp_path / f"{character}.html"
        path.write_text(page["widgets"][0]["options"]["html"], encoding="utf-8")
        widget_paths.append(str(path))

    node_test = r"""
const assert = require('node:assert/strict');
const fs = require('fs');
const vm = require('vm');
const args = process.argv.slice(process.argv[1] === '-' ? 2 : 1);
const shellCode = fs.readFileSync(args[0], 'utf8');
const orbCode = fs.readFileSync(args[1], 'utf8');
const petCode = fs.readFileSync(args[2], 'utf8');
const widgetCode = fs.readFileSync(args[3], 'utf8');
const defaultWidgetCode = fs.readFileSync(args[4], 'utf8');
const catalog = JSON.parse(fs.readFileSync(args[5], 'utf8'));

function extractInlineScript(html) {
  const m = html.match(/<script>([\s\S]*?)<\/script>/);
  if (!m) throw new Error('inline script not found');
  return m[1];
}

function makeSandbox({html = '', search = '', audio = 'unavailable'} = {}) {
  const els = {};
  const fetches = [];
  const gotoCalls = [];
  const notes = [];
  let audioUnlocks = 0;
  let inGesture = false;
  let now = 10000;
  function makeClassList(el) {
    const set = new Set();
    return {
      add(...cs) { cs.forEach((c) => set.add(c)); el.className = Array.from(set).join(' '); },
      remove(...cs) { cs.forEach((c) => set.delete(c)); el.className = Array.from(set).join(' '); },
      toggle(c, force) {
        const on = force === undefined ? !set.has(c) : !!force;
        if (on) set.add(c); else set.delete(c);
        el.className = Array.from(set).join(' ');
      },
      contains(c) { return set.has(c); }
    };
  }
  function makeEl(id) {
    const listeners = {};
    const el = {
      id, className: '', textContent: '', style: {}, attrs: {}, children: [],
      scrollTop: 0, scrollHeight: 80, clientHeight: 40, offsetWidth: 100,
      readyState: 4, paused: false, ended: false, muted: true, volume: 0,
      bounced: 0, bursted: 0, spun: 0,
      bounce() { this.bounced++; },
      burst() { this.bursted++; },
      spin() { this.spun++; },
      play() { return Promise.resolve(); },
      pause() {},
      setAttribute(k, v) { this.attrs[k] = String(v); },
      removeAttribute(k) { delete this.attrs[k]; },
      hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); },
      getAttribute(k) { return this.attrs[k]; },
      addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
      removeEventListener(ev, fn) { listeners[ev] = (listeners[ev] || []).filter((f) => f !== fn); },
      dispatch(ev, arg) {
        inGesture = ev === 'click' || ev === 'keydown';
        try { (listeners[ev] || []).forEach((fn) => fn(arg || {})); }
        finally { inGesture = false; }
      },
      querySelectorAll() { return this.children; }
    };
    el.classList = makeClassList(el);
    return el;
  }
  const ids = [
    'pbStage','pbStatusText','pbOrbShell','pbStopBtn','pbWave','pbWaveMirror',
    'pbMouth','pbUserLine','pbThinkLabel','pbThinkElapsed','pbThinkBar','pbThinkScroll',
    'pbThinkText','pbAiScroll','pbAiLine','pbHomeBtn','pbOrb','pbAoraEl',
    'petPage','petWrap','petStage','petActor','petVideo','petVideoB','petStatusText',
    'cstate','celapsed','cwave','cq','ctlabel','ctelapsed','ctbar','ctscroll',
    'cabox','ca','chome','cstop'
  ];
  ids.forEach((id) => { els[id] = makeEl(id); });
  if (html.includes('id="petBubble"')) {
    els.petBubble = makeEl('petBubble');
    els.petBubble.hidden = true;
  }
  for (let i = 0; i < 5; i++) {
    els.pbWave.children.push(makeEl('pl' + i));
    els.pbWaveMirror.children.push(makeEl('pr' + i));
    els.cwave.children.push(makeEl('cw' + i));
  }
  const timers = [];
  let timerSeq = 0;
  const sandbox = {
    console,
    Date: class extends Date { static now() { return now; } },
    Math, Number, String, Boolean, Array, Object, RegExp, JSON, Promise, encodeURIComponent, decodeURIComponent,
    setTimeout: (fn, ms) => {
      timerSeq += 1;
      timers.push({ id: timerSeq, fn, at: now + (Number(ms) || 0), cleared: false });
      return timerSeq;
    },
    clearTimeout: (id) => {
      for (let i = 0; i < timers.length; i++) {
        if (timers[i].id === id) timers[i].cleared = true;
      }
    },
    clearInterval: () => {},
    setInterval: () => 1,
    requestAnimationFrame: () => 1,
    fetch: (url, opts) => {
      fetches.push({ url, opts });
      if (String(url).includes('/api/orb/stop')) {
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ ok: true, orb: { orb_state: 'idle', state_seq: 99, tts_active: false, keep_orb: false } }) });
      }
      if (search.includes('jiangnianxue') && String(url).includes('/api/dsh-pet/catalog')) {
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ ok: true, catalog }) });
      }
      return Promise.resolve({ ok: false, json: () => Promise.resolve(null) });
    },
    document: {
      getElementById: (id) => els[id] || null,
      head: { appendChild: (s) => { if (s.onload) s.onload(); } },
      createElement: () => ({ noModule: true })
    },
    window: {
      innerHeight: 480,
      location: { search },
      addEventListener: () => {},
      phonebox: { goto: (p) => gotoCalls.push(p), on: () => {} },
      customElements: { define: () => {}, get: () => undefined, whenDefined: () => Promise.resolve() }
    },
    advanceNow(ms) {
      now += ms;
      const due = timers.filter((t) => !t.cleared && t.at <= now);
      due.forEach((t) => { t.cleared = true; try { t.fn(); } catch (e) { throw e; } });
    }
  };
  sandbox.globalThis = sandbox;
  sandbox.window.window = sandbox.window;
  if (audio !== 'unavailable') {
    sandbox.window.AudioContext = class {
      state = 'suspended';
      currentTime = 0;
      destination = {};
      resume() {
        assert.ok(inGesture, 'audio must be unlocked inside the input handler');
        audioUnlocks++;
        if (audio === 'blocked') return Promise.reject(new Error('Audio blocked by WebView'));
        this.state = 'running';
        return Promise.resolve();
      }
      createOscillator() {
        return { frequency: { value: 0 }, connect() {}, start: (at) => notes.push(at), stop() {} };
      }
      createGain() {
        return { gain: { setValueAtTime() {}, linearRampToValueAtTime() {}, exponentialRampToValueAtTime() {} }, connect() {} };
      }
    };
  }
  vm.createContext(sandbox);
  vm.runInContext(shellCode, sandbox);
  return { sandbox, els, fetches, gotoCalls, notes, get audioUnlocks() { return audioUnlocks; } };
}

// 1) Test aora-bot page with shared shell
const orbCtx = makeSandbox();
vm.runInContext(extractInlineScript(orbCode), orbCtx.sandbox);
const orbApi = orbCtx.sandbox.window.Lx04PhoneBoxOrb;
const shellOrb = orbCtx.sandbox.window.Lx04DesktopShell;
if (orbApi.pluginId !== 'aora-bot') throw new Error('expected aora-bot pluginId');

// Extensible state mapping + stage variants + unknown state degradation
if (shellOrb.resolvePluginState('aora-bot', 'thinking', 'synthesizing').value.st !== 'composing') {
  throw new Error('thinking:synthesizing should map to composing');
}
if (shellOrb.resolvePluginState('aora-bot', 'searching', '').value.st !== 'searching') {
  throw new Error('extended searching state should map');
}
const unkAora = shellOrb.resolvePluginState('aora-bot', 'totally_unknown', '');
if (!unkAora.degraded || unkAora.value.st !== 'idle') throw new Error('unknown state should degrade to idle');

// Single tap on idle aora-bot pokes (NEVER calls goHome!)
orbApi.applySnapshot({
  orb_state: 'idle',
  state_seq: 1,
  phonebox: { desktop_bg_type: 'gradient', desktop_bg_gradient: 'linear-gradient(135deg, #06131a 0%, #0d2b36 100%)' }
});
if (!orbCtx.els.pbStage.style.background.includes('#06131a')) throw new Error('aora background not applied');
orbCtx.els.pbOrb.dispatch('click');
if (orbApi.getStatus().pokeCount !== 1) throw new Error('single tap should poke aora-bot');
if (orbCtx.gotoCalls.length !== 0) throw new Error('single tap on orb MUST NOT call goHome');

// Standby button returns home
orbCtx.els.pbHomeBtn.dispatch('click');
if (orbCtx.gotoCalls.length !== 1) throw new Error('home button must call goHome');

// During thinking: Stop button visible; double-tap invokes POST /api/orb/stop
orbApi.applySnapshot({ orb_state: 'thinking', thinking_stage: 'synthesizing', state_seq: 2 });
if (orbCtx.els.pbAoraEl.attrs.state !== 'composing') throw new Error('synthesizing should set aora state=composing');
if (!orbCtx.els.pbStopBtn.classList.contains('is-visible')) throw new Error('stop btn should be visible in thinking');
orbCtx.els.pbOrb.dispatch('click');
orbCtx.sandbox.advanceNow(100);
orbCtx.els.pbOrb.dispatch('click');
if (!orbCtx.fetches.some((f) => f.url.includes('/api/orb/stop'))) throw new Error('double tap in thinking must POST /api/orb/stop');

// 2) Test dsh-pet page with shared shell
const petCtx = makeSandbox();
vm.runInContext(extractInlineScript(petCode), petCtx.sandbox);
const petApi = petCtx.sandbox.window.Lx04StandalonePet;
const shellPet = petCtx.sandbox.window.Lx04DesktopShell;
if (petApi.pluginId !== 'dsh-pet') throw new Error('expected dsh-pet pluginId');
if (shellPet.resolvePluginState('dsh-pet', 'searching', '').value.clip !== '工作状态-思考冒泡.webm') {
  throw new Error('dsh-pet should gracefully degrade searching to thinking clip');
}
const unkPet = shellPet.resolvePluginState('dsh-pet', 'totally_unknown', '');
if (!unkPet.degraded || unkPet.value.clip !== '待机呼吸休闲.webm') throw new Error('dsh-pet unknown should degrade to idle clip');

petApi.applySnap({
  orb_state: 'idle',
  state_seq: 1,
  phonebox: { desktop_bg_type: 'solid', desktop_bg_color: '#141022' }
});
if (petCtx.els.petPage.style.background !== '#141022') throw new Error('dsh-pet background not applied');
// Single tap is deferred so idle double-tap can be distinguished from two clicks.
petCtx.els.petStage.dispatch('click');
if (petApi.getStatus().pokeCount !== 0) throw new Error('dsh-pet single tap must wait for double-tap window');
petCtx.sandbox.advanceNow(330);
if (petApi.getStatus().pokeCount !== 1) throw new Error('single tap should poke dsh-pet after debounce');
if (petCtx.gotoCalls.length !== 0) throw new Error('single tap on dsh-pet must not call goHome');

// Idle double-tap uses onDoublePoke (distinct from single poke), never stop.
petCtx.els.petStage.dispatch('click');
petCtx.sandbox.advanceNow(100);
petCtx.els.petStage.dispatch('click');
if (petApi.getStatus().pokeCount !== 2) throw new Error('idle double-tap should invoke double poke once');
if (petCtx.fetches.some((f) => f.url.includes('/api/orb/stop'))) {
  throw new Error('idle double-tap must NOT POST /api/orb/stop');
}

// During speaking: stop button visible & click calls POST /api/orb/stop
petApi.applySnap({ orb_state: 'speaking', tts_active: true, state_seq: 3 });
if (!petCtx.els.cstop.classList.contains('is-visible')) throw new Error('dsh-pet stop btn must be visible while speaking');
petCtx.els.cstop.dispatch('click');
if (!petCtx.fetches.some((f) => f.url.includes('/api/orb/stop'))) throw new Error('dsh-pet stop btn must POST /api/orb/stop');

async function checkFeedback() {
  for (const [html, search] of [[widgetCode, ''], [petCode, '?character=jiangnianxue']]) {
    const ctx = makeSandbox({html, search, audio: 'available'});
    const { els, sandbox, notes, fetches } = ctx;
    for (const script of html.matchAll(/<script src="\/static\/([^"]+)"><\/script>/g)) {
      if (script[1] !== 'desktop-session-shell.js') {
        vm.runInContext(fs.readFileSync(require('path').join(require('path').dirname(args[2]), script[1]), 'utf8'), sandbox);
      }
    }
    vm.runInContext(extractInlineScript(html), sandbox);
    await new Promise(setImmediate); // Fetch and apply the standalone catalog.
    const { petBubble: bubble, petStage: stage } = els;
    assert.ok(bubble, 'PhoneBox installation HTML and standalone page both need a dialog bubble');
    assert.ok(bubble.hidden);
    sandbox.advanceNow(1200);
    const greetings = Object.keys(catalog.lines).filter((k) => k.startsWith('greeting_')).flatMap((k) => catalog.lines[k]);
    assert.ok(!bubble.hidden && greetings.includes(bubble.textContent));
    assert.equal(ctx.audioUnlocks, 0, 'greeting should not touch audio');

    stage.dispatch('click');
    assert.equal(ctx.audioUnlocks, 1, 'unlock during the first click, before debounce');
    assert.equal(notes.length, 0);
    sandbox.advanceNow(320);
    assert.equal(notes.length, 1);
    assert.ok(!bubble.hidden && catalog.lines.click.includes(bubble.textContent));
    assert.ok(els.petActor.classList.contains('is-squashing'));
    assert.ok([els.petVideo.src, els.petVideoB.src].some((src) => src && decodeURIComponent(src).includes('点击回应-')));
    const firstLine = bubble.textContent;

    sandbox.advanceNow(150);
    stage.dispatch('click');
    sandbox.advanceNow(320);
    assert.notEqual(bubble.textContent, firstLine, 'consecutive clicks should not repeat a line');
    assert.equal(notes.length, 2);

    stage.dispatch('click');
    sandbox.advanceNow(100);
    stage.dispatch('click');
    assert.ok(catalog.lines.double_click.includes(bubble.textContent));
    assert.ok([els.petVideo.src, els.petVideoB.src].some((src) => src && decodeURIComponent(src).includes('双击-抱书转圈')));
    sandbox.advanceNow(5000);
    assert.equal(notes.length, 4, 'double-click is one two-note effect, without a late single-click sound');
    assert.ok(bubble.hidden, 'bubble should clear after the display window');

    sandbox.advanceNow(13000); // Finish the one-shot, even when the fake video never emits ended.
    sandbox.advanceNow(46000);
    assert.ok(!bubble.hidden && catalog.lines.boredom.includes(bubble.textContent), 'idle timer shows a line');
    assert.equal(notes.length, 4, 'boredom must stay silent');

    const apply = search ? sandbox.window.Lx04StandalonePet.applySnap : sandbox.window.Lx04DshPetWidget.applyOrbSnap;
    apply({orb_state: 'speaking', tts_active: true, state_seq: 1});
    stage.dispatch('click');
    sandbox.advanceNow(320);
    assert.equal(notes.length, 4, 'single tap does not mix with TTS');
    stage.dispatch('click');
    apply({orb_state: 'idle', tts_active: false, state_seq: 2});
    sandbox.advanceNow(320);
    assert.equal(notes.length, 4, 'a tap made during TTS must not sound after TTS ends');
    apply({orb_state: 'speaking', tts_active: true, state_seq: 3});
    stage.dispatch('click');
    sandbox.advanceNow(100);
    stage.dispatch('click');
    assert.equal(notes.length, 4);
    assert.equal(fetches.filter((f) => f.url.includes('/api/orb/stop')).length, 1, 'busy double tap remains Stop');
    assert.ok(els.petVideo.muted && els.petVideoB.muted && !els.petVideo.volume && !els.petVideoB.volume);
  }

  for (const audio of ['unavailable', 'blocked']) {
    const ctx = makeSandbox({html: widgetCode, audio});
    vm.runInContext(extractInlineScript(widgetCode), ctx.sandbox);
    ctx.els.petStage.dispatch('keydown', {key: 'Enter', preventDefault() {}});
    await new Promise(setImmediate);
    assert.ok(!ctx.els.petBubble.hidden && catalog.lines.click.includes(ctx.els.petBubble.textContent));
    assert.equal(ctx.notes.length, 0);
    ctx.sandbox.advanceNow(1200);
    assert.ok(catalog.lines.click.includes(ctx.els.petBubble.textContent), 'late greeting must not replace a click');
  }

  const defaultCtx = makeSandbox({html: defaultWidgetCode, audio: 'available'});
  vm.runInContext(extractInlineScript(defaultWidgetCode), defaultCtx.sandbox);
  defaultCtx.els.petStage.dispatch('keydown', {key: ' ', preventDefault() {}});
  assert.ok(!defaultCtx.els.petBubble || defaultCtx.els.petBubble.hidden, 'default role has no lines');
  assert.equal(defaultCtx.notes.length, 1);
  console.log('UNIFIED_DESKTOP_SHELL_OK');
}
checkFeedback().catch((err) => { console.error(err); process.exitCode = 1; });
"""
    proc = subprocess.run(
        [
            node,
            "-",
            str(STATIC_DIR / "desktop-session-shell.js"),
            str(STATIC_DIR / "phonebox-orb.html"),
            str(STATIC_DIR / "phonebox-dsh-pet.html"),
            *widget_paths,
            str(STATIC_DIR / "jiangnianxue-pet-assets" / "animation-catalog.json"),
        ],
        input=node_test,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    assert "UNIFIED_DESKTOP_SHELL_OK" in proc.stdout

