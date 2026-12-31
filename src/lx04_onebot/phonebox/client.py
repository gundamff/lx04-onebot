"""Public HTTP API client and page/widget builders for official PhoneBox (ersinkoc/phonebox).

Design invariants:
- Strictly uses documented public PhoneBox endpoints on PC (default http://127.0.0.1:8765):
    GET  /api/settings
    PUT  /api/settings
    POST /api/goto/<page>?countdown=0
    POST /api/push/<key>
- Never decompiles, forks, or vendors PhoneBox APK.
- Never steals PhoneBox's default port 8765 (lx04-onebot serves on :8875 by default).
- Wake intercept, device-side mute, TTS playback, and keepalive remain in lx04-onebot
  host bridge / Android service; Custom HTML / PhoneBox orb page ONLY renders UI & tap.
"""

from __future__ import annotations

import html
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from lx04_onebot.text import markdown_to_speaker_plain

DEFAULT_PHONEBOX_AGENT_URL = "http://127.0.0.1:8765"
DEFAULT_ORB_PAGE_ID = "laoai-orb"
DEFAULT_ADMIN_SETTINGS_PAGE_ID = "laoai-settings"
DEFAULT_ADMIN_SHORTCUT_ID = "laoai-settings"
DEFAULT_ORB_IDLE_RETURN_SECONDS = 300
# User-facing PhoneBox desktop page title. Settings chooses aora-bot / dsh-pet /
# 江念雪; PhoneBox only keeps this one companion page (not a second chooser).
DEFAULT_DESKTOP_PAGE_TITLE = "老爱桌宠"
# Known companion desktop page IDs that must not coexist after a desktop sync.
# Unrelated PhoneBox pages (Home / Sessions / …) are never in this set.
COMPANION_DESKTOP_PAGE_IDS = frozenset({DEFAULT_ORB_PAGE_ID, "laoai-dsh-pet"})

_MD_TO_PLAIN_JS = r"""  function mdToPlain(raw) {
    var s = String(raw == null ? "" : raw).replace(/\r\n?/g, "\n");
    if (!s) return "";
    s = s.replace(/^[ \t]*(?:```[^`\n]*|~~~[^~\n]*)\n?/gm, "");
    s = s.replace(/!\[([^\]]*)\]\([^)\n]+\)/g, "$1");
    s = s.replace(/\[([^\]]+)\]\([^)\n]+\)/g, "$1");
    s = s.replace(/`+([^`\n]+?)`+/g, "$1");
    s = s.replace(/^[ \t]*\|?(?:[ \t]*:?-{3,}:?[ \t]*\|)+[ \t]*:?-{3,}:?[ \t]*\|?[ \t]*$/gm, "");
    s = s.replace(/^[ \t]*\|(.+)\|[ \t]*$/gm, function (_, row) {
      return row.trim().replace(/[ \t]*\|[ \t]*/g, " · ");
    });
    s = s.replace(/^[ \t]*(?:>[ \t]?)+/gm, "");
    s = s.replace(/^[ \t]*(?:[-*_][ \t]*){3,}$/gm, "");
    s = s.replace(/^[ \t]*#{1,6}[ \t]+(.*?)(?:[ \t]+#+[ \t]*)?$/gm, "$1");
    s = s.replace(/^[ \t]*(?:[-*+][ \t]+(?:\[[ xX]\][ \t]+)?|\d+[.)][ \t]+)/gm, "");
    s = s.replace(/~~([^\n~]+?)~~/g, "$1");
    s = s.replace(/\*\*\*([^\s*\n](?:[^*\n]*?[^\s*\n])?)\*\*\*/g, "$1");
    s = s.replace(/(^|[^A-Za-z0-9_])___([^\s_\n](?:[^_\n]*?[^\s_\n])?)___(?![A-Za-z0-9_])/g, "$1$2");
    s = s.replace(/\*\*([^\s*\n](?:(?:[^*\n]|\*(?!\*))*?[^\s*\n])?)\*\*/g, "$1");
    s = s.replace(/(^|[^A-Za-z0-9_])__([^\s_\n](?:(?:[^_\n]|_(?!_))*?[^\s_\n])?)__(?![A-Za-z0-9_])/g, "$1$2");
    s = s.replace(/\*([^\s*\n](?:[^*\n]*?[^\s*\n])?)\*/g, "$1");
    s = s.replace(/(^|[^A-Za-z0-9_])_([^\s_\n](?:[^_\n]*?[^\s_\n])?)_(?![A-Za-z0-9_])/g, "$1$2");
    s = s.replace(/\\([\\`*_{}\[\]()#+\-.!~|])/g, "$1");
    return s.replace(/[ \t]+$/gm, "").replace(/\n{3,}/g, "\n\n").trim();
  }"""


_SUBTITLE_STYLE_JS = r"""
  function parseSubtitleHexColor(raw) {
    var s = String(raw == null ? "" : raw).trim();
    if (/^#[0-9a-fA-F]{3}$/.test(s)) {
      s = "#" + s.charAt(1) + s.charAt(1) + s.charAt(2) + s.charAt(2) + s.charAt(3) + s.charAt(3);
    }
    if (!/^#[0-9a-fA-F]{6}$/.test(s)) return "";
    return s.toLowerCase();
  }

  function subtitleHexLuminance(hex) {
    var r = parseInt(hex.substr(1, 2), 16);
    var g = parseInt(hex.substr(3, 2), 16);
    var b = parseInt(hex.substr(5, 2), 16);
    return 0.299 * r + 0.587 * g + 0.114 * b;
  }

  function subtitleBackgroundIsLight(pb) {
    if (!pb || typeof pb !== "object") return false;
    var t = String(pb.desktop_bg_type || "solid").toLowerCase();
    if (t === "gradient") {
      var grad = String(pb.desktop_bg_gradient || "");
      var re = /#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\b/g;
      var m, sum = 0, count = 0;
      while ((m = re.exec(grad))) {
        var gh = parseSubtitleHexColor("#" + m[1]);
        if (gh) { sum += subtitleHexLuminance(gh); count += 1; }
      }
      if (count > 0) return (sum / count) >= 150;
      return false;
    }
    if (t === "image") {
      var ic = parseSubtitleHexColor(pb.desktop_bg_color);
      return ic ? subtitleHexLuminance(ic) >= 150 : false;
    }
    var solid = parseSubtitleHexColor(pb.desktop_bg_color);
    return solid ? subtitleHexLuminance(solid) >= 150 : false;
  }

  function resolveSubtitleTextColor(display, pb) {
    var explicit = parseSubtitleHexColor(display && display.subtitle_text_color);
    if (explicit) return explicit;
    return subtitleBackgroundIsLight(pb) ? "#0f172a" : "#f8fafc";
  }

  function applySubtitleStyle(root, display, pb) {
    if (!root || !root.style) return;
    var d = (display && typeof display === "object") ? display : {};
    var font = typeof d.subtitle_font_family === "string" ? d.subtitle_font_family.trim() : "";
    var color = resolveSubtitleTextColor(d, pb);
    try {
      root.style.setProperty("--subtitle-text-color", color);
      if (font) root.style.setProperty("--subtitle-font-family", font);
      else root.style.removeProperty("--subtitle-font-family");
    } catch (_) {}
  }
"""


@dataclass(frozen=True)
class PhoneBoxInstallResult:
    ok: bool
    agent_url: str
    orb_page_id: str
    orb_widget_url: str
    settings_url: str
    pages_count: int = 0
    detail: str = ""
    installed_page_ids: tuple[str, ...] = ()


def _clean_base_url(raw: str, fallback: str) -> str:
    cleaned = (raw or "").strip().rstrip("/")
    return cleaned if cleaned else fallback.rstrip("/")


def _normalize_aora_display(display_config: dict[str, Any] | None) -> dict[str, str]:
    src = display_config if isinstance(display_config, dict) else {}
    return {
        "character": str(src.get("aora_character") or src.get("character") or "dot").strip() or "dot",
        "style_id": str(src.get("aora_style") or src.get("style_id") or "vector").strip() or "vector",
        "variant": str(src.get("aora_variant") or src.get("variant") or "solid").strip() or "solid",
        "color": str(src.get("aora_color") or src.get("color") or "").strip(),
        "face": str(src.get("aora_face") or src.get("face") or "").strip(),
    }


def _normalize_desktop_background(background_config: dict[str, Any] | None) -> dict[str, str]:
    src = background_config if isinstance(background_config, dict) else {}
    bg_type = str(src.get("desktop_bg_type") or src.get("type") or "solid").strip().lower()
    if bg_type not in {"solid", "gradient", "image"}:
        bg_type = "solid"
    bg_color = str(src.get("desktop_bg_color") or src.get("color") or "#000000").strip() or "#000000"
    bg_grad = (
        str(
            src.get("desktop_bg_gradient")
            or src.get("gradient")
            or "linear-gradient(135deg, #070b14 0%, #0f172a 55%, #111827 100%)"
        ).strip()
        or "linear-gradient(135deg, #070b14 0%, #0f172a 55%, #111827 100%)"
    )
    bg_img = str(src.get("desktop_bg_image_url") or src.get("image_url") or "").strip()
    return {
        "desktop_bg_type": bg_type,
        "desktop_bg_color": bg_color,
        "desktop_bg_gradient": bg_grad,
        "desktop_bg_image_url": bg_img,
    }


def build_custom_html_orb_snippet(
    lx04_base_url: str,
    *,
    home_page: str = "home",
    idle_return_seconds: int = DEFAULT_ORB_IDLE_RETURN_SECONDS,
    display_config: dict[str, Any] | None = None,
    background_config: dict[str, Any] | None = None,
) -> str:
    """Build a compact 4-inch landscape Custom HTML orb snippet for PhoneBox's `html` widget.

    Display & tap only — zero mute/ASR/TTS logic here.
    Features:
    - Prioritizes `<aora-bot>` loaded from host `:8875/static/vendor/aora-bot/aora-bot.js`
      driven by `display.aora_*` and `AORA_STATE_MAPPING` (`idle`/`listening`/`thinking`->
      `thinking`/`speaking`->`dictating`/`error`->`confused`), falling back seamlessly to
      the built-in CSS orb on legacy WebViews or if the host script cannot load.
    - Large centered living orb (~68-72% vertical space) with compact bottom dock (~26-30%)
      so long captions / waiting feedback never squeeze the orb small.
    - Symmetrical dual-side acoustic wave wings strictly bound to real 5-band PCM WAV
      spectrum frames (/api/audio/<name>/spectrum); strictly quiet when silent.
    - Explicit waiting/thinking feedback: orbiting thinking ring, stage label, elapsed
      seconds, progress rail, and live auto-scrolling thinking stream when backend supplies it.
    - Safe goHome() guard: cancels return timer on any active state and re-checks idle.
    """
    base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
    base_js = json.dumps(base)
    home_js = json.dumps((home_page or "home").strip() or "home")
    idle_ms = max(3000, int(idle_return_seconds) * 1000) if idle_return_seconds > 0 else DEFAULT_ORB_IDLE_RETURN_SECONDS * 1000
    aora_init = _normalize_aora_display(display_config)
    aora_init_js = json.dumps(aora_init, ensure_ascii=False)
    bg_init = _normalize_desktop_background(background_config)
    bg_init_js = json.dumps(bg_init, ensure_ascii=False)
    aora_attrs = (
        f'character="{html.escape(aora_init["character"], quote=True)}" '
        f'style-id="{html.escape(aora_init["style_id"], quote=True)}" '
        f'variant="{html.escape(aora_init["variant"], quote=True)}"'
    )
    if aora_init["color"]:
        aora_attrs += f' color="{html.escape(aora_init["color"], quote=True)}"'
    if aora_init["face"]:
        aora_attrs += f' face="{html.escape(aora_init["face"], quote=True)}"'
    return f"""<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: 100%; height: 100%; background: #000; color: #f4f6fb; overflow: hidden; font-family: "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", system-ui, sans-serif; -webkit-tap-highlight-color: transparent; user-select: none; }}
  .wrap {{ position: relative; width: 100%; height: 100%; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 0; background: #000; --subtitle-text-color: #f8fafc; --subtitle-font-family: "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", system-ui, sans-serif; transition: background .25s ease; }}
  .badge {{ position: absolute; left: 12px; top: 8px; z-index: 20; display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px; border-radius: 999px; font-size: 11px; line-height: 1.3; background: rgba(15,23,42,.72); border: 1px solid rgba(148,163,184,.24); color: #cbd5e1; pointer-events: none; }}
  .bdot {{ width: 6.5px; height: 6.5px; border-radius: 50%; background: #94a3b8; }}
  .wrap.st-listening .bdot {{ background: #34d399; }}
  .wrap.st-thinking .bdot {{ background: #a78bfa; }}
  .wrap.st-speaking .bdot {{ background: #38bdf8; }}
  .wrap.st-error .bdot {{ background: #fb7185; }}
  .actions {{ position: absolute; top: 8px; right: 14px; z-index: 20; display: inline-flex; align-items: center; gap: 6px; }}
  .stop-btn {{ display: none; border: 1px solid rgba(251,113,133,.56); background: rgba(136,19,55,.72); color: #ffe4e6; border-radius: 999px; padding: 2px 10px; font-size: 10.5px; line-height: 1.35; cursor: pointer; }}
  .stop-btn.is-visible {{ display: inline-flex; align-items: center; }}
  .orb-shell.is-squashing {{ animation: orbSquash .36s cubic-bezier(.22,1,.36,1); }}
  .stage {{ position: absolute; top: 0; right: 0; bottom: 0; left: 0; width: 100%; min-height: 0; display: flex; align-items: center; justify-content: center; }}
  .wing {{ display: flex; align-items: center; justify-content: center; height: 108px; opacity: 0; pointer-events: none; }}
  .wing.left {{ margin-right: 22px; }}
  .wing.right {{ margin-left: 22px; }}
  .wing.is-active {{ opacity: 1; }}
  .wbar {{ display: block; width: 5px; border-radius: 999px; margin: 0 4px; background: linear-gradient(180deg, #38bdf8 0%, #4ade80 50%, #38bdf8 100%); box-shadow: 0 0 10px rgba(56,189,248,.48); transform-origin: center center; transform: scaleY(0.16); opacity: 0; }}
  .wing.left .wbar:nth-child(1), .wing.right .wbar:nth-child(5) {{ height: 42px; }}
  .wing.left .wbar:nth-child(2), .wing.right .wbar:nth-child(4) {{ height: 68px; }}
  .wing.left .wbar:nth-child(3), .wing.right .wbar:nth-child(3) {{ height: 92px; }}
  .wing.left .wbar:nth-child(4), .wing.right .wbar:nth-child(2) {{ height: 76px; }}
  .wing.left .wbar:nth-child(5), .wing.right .wbar:nth-child(1) {{ height: 54px; }}
  .wing.is-sounding .wbar {{ box-shadow: 0 0 14px rgba(74,222,128,.75), 0 0 6px rgba(56,189,248,.65); }}
  .orb-shell {{ position: relative; width: min(86vh, 410px); height: min(86vh, 410px); flex: 0 0 auto; display: flex; align-items: center; justify-content: center; }}
  .orb-ring {{ position: absolute; top: -7px; right: -7px; bottom: -7px; left: -7px; border-radius: 50%; border: 2px solid transparent; opacity: 0; pointer-events: none; transition: opacity .24s ease, border-color .24s ease; }}
  .orb {{ position: relative; width: 100%; height: 100%; border-radius: 50%; background: radial-gradient(circle at 36% 30%, #ffffff 0%, #f1f5f9 70%, #dbe4f0 100%); box-shadow: 0 0 28px rgba(255,255,255,0.13), inset 0 -6px 14px rgba(15,23,42,0.08); animation: breathe 3.2s ease-in-out infinite; cursor: pointer; transition: box-shadow .2s ease; }}
  .aora-bot-el {{ display: none; width: 100%; height: 100%; pointer-events: none; }}
  .face {{ position: absolute; top: 0; right: 0; bottom: 0; left: 0; animation: drift 6.4s ease-in-out infinite; }}
  .eye {{ position: absolute; top: 34%; width: 12%; height: 19%; border-radius: 999px; background: #0a0a0c; animation: blink 4s ease-in-out infinite; transition: top .18s ease, height .18s ease, width .18s ease; }}
  .eye.l {{ left: 30%; }} .eye.r {{ right: 30%; }}
  .mouth {{ position: absolute; left: 50%; top: 61%; width: 17%; height: 7.5%; margin-left: -8.5%; border-bottom: 3.5px solid #0a0a0c; border-radius: 0 0 999px 999px; opacity: 0.72; transition: all .18s ease; }}
  .wrap.st-listening .orb {{ box-shadow: 0 0 0 2px rgba(52,211,153,.42), 0 0 32px rgba(52,211,153,.24); animation: pulse 1.3s ease-in-out infinite; }}
  .wrap.st-listening .orb-ring {{ opacity: 1; border-color: rgba(52,211,153,.48); animation: ringPulse 1.4s ease-in-out infinite; }}
  .wrap.st-listening .face {{ animation: none; }}
  .wrap.st-listening .eye {{ top: 30%; height: 25%; }}
  .wrap.st-thinking .orb {{ box-shadow: 0 0 0 2px rgba(167,139,250,.32), 0 0 30px rgba(56,189,248,.18); animation: floaty 2.1s ease-in-out infinite; }}
  .wrap.st-thinking .orb-ring {{ opacity: 1; border: 2.5px solid rgba(167,139,250,.18); border-top-color: #a78bfa; border-right-color: #38bdf8; animation: spin 1.3s linear infinite; }}
  .wrap.st-thinking .face {{ animation: gaze 2.3s ease-in-out infinite; }}
  .wrap.st-thinking .eye {{ top: 35%; height: 14%; width: 12.5%; animation: none; }}
  .wrap.st-thinking .mouth {{ width: 11%; margin-left: -5.5%; height: 0; top: 63%; border-bottom: 3px solid #0a0a0c; border-radius: 999px; opacity: 0.55; }}
  .wrap.st-speaking .orb {{ box-shadow: 0 0 0 2px rgba(52,211,153,.36), 0 0 30px rgba(56,189,248,.22); animation: bob .58s ease-in-out infinite; }}
  .wrap.st-speaking .orb-ring {{ opacity: 0.85; border-color: rgba(56,189,248,.35); }}
  .wrap.st-speaking .face {{ animation: none; }}
  .wrap.st-speaking .eye {{ top: 32%; height: 20%; animation: speakEye .58s ease-in-out infinite; }}
  .wrap.st-speaking .mouth {{ width: 17%; margin-left: -8.5%; height: 11%; top: 58%; border: none; background: #0a0a0c; border-radius: 999px; opacity: 0.88; transform-origin: center center; transform: scaleY(0.35); transition: transform 60ms linear; }}
  .wrap.st-error .orb {{ box-shadow: 0 0 0 2.5px rgba(251,113,133,.5), 0 0 24px rgba(251,113,133,.22); animation: none; }}
  .wrap.st-error .eye {{ width: 15%; height: 5%; top: 40%; animation: none; }}
  .wrap.st-error .mouth {{ opacity: 0.35; }}
  .wrap.has-aora .orb {{ background: transparent; box-shadow: none; animation: none; display: flex; align-items: center; justify-content: center; }}
  .wrap.has-aora .orb .face {{ display: none; }}
  .wrap.has-aora .aora-bot-el {{ display: flex; align-items: center; justify-content: center; }}
  .dock {{ position: absolute; left: 22px; right: 22px; bottom: 6px; z-index: 6; width: auto; max-width: none; flex: 0 0 auto; height: auto; max-height: 64px; display: flex; flex-direction: column; align-items: center; justify-content: flex-start; overflow: hidden; margin-top: 0; padding: 2px 6px 0; border-radius: 8px 8px 0 0; font-family: var(--subtitle-font-family); background: linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(0,0,0,.65) 45%, rgba(0,0,0,.88) 100%); pointer-events: auto; }}
  .wrap.has-custom-bg .dock {{ background: linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(7,11,20,.78) 38%, rgba(7,11,20,.92) 100%); }}
  .q {{ flex: 0 0 auto; max-width: 100%; font-size: 12.5px; line-height: 1.4; color: var(--subtitle-text-color); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-height: 22px; margin-bottom: 4px; }}
  .q.collapsed {{ opacity: 0; max-height: 0; margin: 0; overflow: hidden; transition: opacity .28s ease, max-height .28s ease, margin .28s ease; }}
  .think-ui {{ display: none; width: 100%; flex: 1 1 auto; min-height: 0; flex-direction: column; align-items: center; }}
  .wrap.st-thinking .think-ui {{ display: flex; }}
  .wrap.st-thinking .a-box {{ display: none; }}
  .think-head {{ flex: 0 0 auto; width: 100%; display: flex; align-items: center; justify-content: center; font-size: 12.5px; line-height: 1.35; color: var(--subtitle-text-color); margin-bottom: 5px; }}
  .tdot {{ display: inline-block; width: 6px; height: 6px; border-radius: 50%; background: #38bdf8; margin-right: 6px; animation: dotPulse 1.1s ease-in-out infinite; }}
  .tlabel {{ color: var(--subtitle-text-color); font-weight: 500; }}
  .telapsed {{ margin-left: 8px; font-size: 11px; color: var(--subtitle-text-color); opacity: .72; font-variant-numeric: tabular-nums; }}
  .tbar {{ flex: 0 0 auto; position: relative; width: 72%; max-width: 280px; height: 2.5px; border-radius: 999px; background: rgba(148,163,184,.2); overflow: hidden; margin-bottom: 5px; }}
  .tfill {{ position: absolute; top: 0; left: 0; height: 100%; width: 36%; border-radius: 999px; background: linear-gradient(90deg, #a78bfa, #38bdf8, #34d399); animation: tbarSlide 1.5s ease-in-out infinite; transition: width .35s ease; }}
  .tbar.stage-synth .tfill {{ animation: none; width: 84%; left: 0; background: linear-gradient(90deg, #38bdf8, #34d399); }}
  .tscroll {{ flex: 1 1 auto; min-height: 0; width: 100%; overflow-y: auto; overflow-x: hidden; -webkit-overflow-scrolling: touch; padding: 1px 8px 3px; text-align: center; }}
  .tscroll.has-stream {{ text-align: left; }}
  .ttext {{ font-size: 12px; line-height: 1.38; color: var(--subtitle-text-color); word-break: break-word; white-space: pre-wrap; }}
  .tscroll.has-stream .ttext {{ color: var(--subtitle-text-color); }}
  .a-box {{ flex: 1 1 auto; min-height: 0; width: 100%; overflow-y: auto; overflow-x: hidden; -webkit-overflow-scrolling: touch; padding: 1px 10px 4px; text-align: center; }}
  .a-box.is-scrollable {{ text-align: left; }}
  .a {{ font-size: 15px; line-height: 1.42; color: var(--subtitle-text-color); word-break: break-word; white-space: pre-wrap; }}
  .a-box::-webkit-scrollbar, .tscroll::-webkit-scrollbar {{ width: 3px; }}
  .a-box::-webkit-scrollbar-thumb, .tscroll::-webkit-scrollbar-thumb {{ background: rgba(148,163,184,.28); border-radius: 999px; }}
  .home-btn {{ border: 1px solid rgba(148,163,184,.24); background: rgba(15,23,42,.66); color: rgba(226,232,240,.86); border-radius: 999px; padding: 2px 10px; font-size: 10.5px; line-height: 1.35; cursor: pointer; }}
  @media (max-height: 360px) {{
    .wrap {{ padding: 0; }}
    .orb-shell {{ width: min(72vh, 250px); height: min(72vh, 250px); }}
    .wing {{ height: 82px; }}
    .wing.left {{ margin-right: 14px; }}
    .wing.right {{ margin-left: 14px; }}
    .wbar {{ width: 4.5px; margin: 0 3.5px; }}
    .wing.left .wbar:nth-child(1), .wing.right .wbar:nth-child(5) {{ height: 32px; }}
    .wing.left .wbar:nth-child(2), .wing.right .wbar:nth-child(4) {{ height: 52px; }}
    .wing.left .wbar:nth-child(3), .wing.right .wbar:nth-child(3) {{ height: 72px; }}
    .wing.left .wbar:nth-child(4), .wing.right .wbar:nth-child(2) {{ height: 58px; }}
    .wing.left .wbar:nth-child(5), .wing.right .wbar:nth-child(1) {{ height: 40px; }}
    .dock {{ left: 16px; right: 16px; bottom: 4px; height: auto; max-height: 52px; margin-top: 0; }}
    .q {{ font-size: 11.5px; line-height: 1.4; max-height: 20px; margin-bottom: 3px; }}
    .think-head {{ font-size: 11.5px; line-height: 1.3; margin-bottom: 4px; }}
    .tbar {{ margin-bottom: 4px; }}
    .ttext {{ font-size: 11px; line-height: 1.35; }}
    .a {{ font-size: 13.5px; line-height: 1.38; }}
  }}
  @keyframes breathe {{ 0%,100% {{ transform: scale(1); }} 50% {{ transform: scale(1.028); }} }}
  @keyframes drift {{ 0%,100% {{ transform: translate(0,0); }} 35% {{ transform: translate(2.5px,-1.5px); }} 70% {{ transform: translate(-2.5px,1px); }} }}
  @keyframes pulse {{ 0%,100% {{ transform: scale(1); }} 50% {{ transform: scale(1.04); }} }}
  @keyframes ringPulse {{ 0%,100% {{ transform: scale(0.98); opacity: .55; }} 50% {{ transform: scale(1.06); opacity: 1; }} }}
  @keyframes floaty {{ 0%,100% {{ transform: translateY(0); }} 50% {{ transform: translateY(-4px); }} }}
  @keyframes spin {{ 0% {{ transform: rotate(0deg); }} 100% {{ transform: rotate(360deg); }} }}
  @keyframes bob {{ 0%,100% {{ transform: scale(1) translateY(0); }} 50% {{ transform: scale(1.025) translateY(-2px); }} }}
  @keyframes blink {{ 0%,88%,100% {{ transform: scaleY(1); }} 94% {{ transform: scaleY(0.12); }} }}
  @keyframes gaze {{ 0%,100% {{ transform: translateX(0); }} 35% {{ transform: translateX(-5px); }} 70% {{ transform: translateX(5px); }} }}
  @keyframes speakEye {{ 0%,100% {{ transform: scaleY(1); }} 50% {{ transform: scaleY(0.84); }} }}
  @keyframes dotPulse {{ 0%,100% {{ opacity: .35; transform: scale(.85); }} 50% {{ opacity: 1; transform: scale(1.15); }} }}
  @keyframes tbarSlide {{ 0% {{ left: -36%; }} 100% {{ left: 100%; }} }}
  @keyframes orbSquash {{ 0% {{ transform: scale(1,1); }} 26% {{ transform: scale(1.12,.88); }} 58% {{ transform: scale(.94,1.07); }} 82% {{ transform: scale(1.03,.98); }} 100% {{ transform: scale(1,1); }} }}
</style>
<div class="wrap st-idle" id="w" data-orb-state="idle" data-desktop-plugin="aora-bot">
  <div class="badge" id="badge"><span class="bdot"></span><span id="statusText">待机中</span></div>
  <div class="actions">
    <button class="stop-btn" id="stopBtn" type="button" hidden aria-hidden="true">停止</button>
    <button class="home-btn" id="homeBtn" type="button">待机</button>
  </div>
  <div class="stage">
    <div class="wing left" id="wingL" data-wave-active="false" data-wave-source="none" aria-hidden="true">
      <span class="wbar"></span><span class="wbar"></span><span class="wbar"></span><span class="wbar"></span><span class="wbar"></span>
    </div>
    <div class="orb-shell" id="orbShell">
      <div class="orb-ring" id="orbRing"></div>
      <div class="orb" id="orb" title="点按互动，处理中双击停止">
        <aora-bot class="aora-bot-el" id="aoraEl" {aora_attrs} state="idle" size="410" antics></aora-bot>
        <div class="face">
          <div class="eye l"></div>
          <div class="eye r"></div>
          <div class="mouth" id="mouth"></div>
        </div>
      </div>
    </div>
    <div class="wing right" id="wingR" data-wave-active="false" data-wave-source="none" aria-hidden="true">
      <span class="wbar"></span><span class="wbar"></span><span class="wbar"></span><span class="wbar"></span><span class="wbar"></span>
    </div>
  </div>
  <div class="dock">
    <div class="q collapsed" id="q"></div>
    <div class="think-ui" id="thinkUi">
      <div class="think-head"><span class="tdot"></span><span class="tlabel" id="tlabel">思考中…</span><span class="telapsed" id="telapsed"></span></div>
      <div class="tbar" id="tbar"><div class="tfill"></div></div>
      <div class="tscroll" id="tscroll"><div class="ttext" id="ttext">已收到问题，正在等待助手回复…</div></div>
    </div>
    <div class="a-box" id="abox"><div class="a" id="a"></div></div>
  </div>
</div>
<script>
(function () {{
  var BASE = {base_js};
  var HOME = {home_js};
  var IDLE_MS = {idle_ms};
  var AORA_MAP = {{
    idle: {{ st: "idle", emph: false, antics: true }},
    listening: {{ st: "listening", emph: true, antics: false }},
    thinking: {{ st: "thinking", emph: false, antics: false }},
    "thinking:waiting_agent": {{ st: "waiting", emph: false, antics: false }},
    "thinking:thinking_stream": {{ st: "thinking", emph: false, antics: false }},
    "thinking:synthesizing": {{ st: "composing", emph: false, antics: false }},
    "thinking:soft_wait": {{ st: "loading", emph: false, antics: false }},
    speaking: {{ st: "dictating", emph: false, antics: false }},
    error: {{ st: "confused", emph: false, antics: false }},
    dictating: {{ st: "dictating", emph: false, antics: false }},
    stopped: {{ st: "shy", emph: false, antics: false }},
    interrupted: {{ st: "shy", emph: false, antics: false }},
    searching: {{ st: "searching", emph: false, antics: false }},
    working: {{ st: "working", emph: false, antics: false }},
    happy: {{ st: "happy", emph: false, antics: false }},
    excited: {{ st: "excited", emph: true, antics: false }},
    "sleeping": {{ st: "sleeping", emph: false, antics: false }},
    "drowsy": {{ st: "drowsy", emph: false, antics: false }},
    "bored": {{ st: "bored", emph: false, antics: false }},
    "waking": {{ st: "waking", emph: false, antics: false }},
    "powering-down": {{ st: "powering-down", emph: false, antics: false }},
    "reading": {{ st: "reading", emph: false, antics: false }},
    "writing": {{ st: "writing", emph: false, antics: false }},
    "loading": {{ st: "loading", emph: false, antics: false }},
    "progress": {{ st: "progress", emph: false, antics: false }},
    "radar": {{ st: "radar", emph: false, antics: false }},
    "orbit": {{ st: "orbit", emph: false, antics: false }},
    "uploading": {{ st: "uploading", emph: false, antics: false }},
    "sending": {{ st: "sending", emph: false, antics: false }},
    "receiving": {{ st: "receiving", emph: false, antics: false }},
    "messaging": {{ st: "messaging", emph: false, antics: false }},
    "waiting": {{ st: "waiting", emph: false, antics: false }},
    "spawning": {{ st: "spawning", emph: false, antics: false }},
    "composing": {{ st: "composing", emph: false, antics: false }},
    "dragging": {{ st: "dragging", emph: false, antics: false }},
    "laughing": {{ st: "laughing", emph: false, antics: false }},
    "playful": {{ st: "playful", emph: false, antics: false }},
    "proud": {{ st: "proud", emph: false, antics: false }},
    "celebrate": {{ st: "celebrate", emph: true, antics: false }},
    "bouncing": {{ st: "bouncing", emph: false, antics: false }},
    "shy": {{ st: "shy", emph: false, antics: false }},
    "sad": {{ st: "sad", emph: false, antics: false }},
    "angry": {{ st: "angry", emph: false, antics: false }},
    "confused": {{ st: "confused", emph: false, antics: false }},
    "suspicious": {{ st: "suspicious", emph: false, antics: false }},
    "surprised": {{ st: "surprised", emph: false, antics: false }},
    "scared": {{ st: "scared", emph: false, antics: false }},
    "curious": {{ st: "curious", emph: false, antics: false }},
    "humming": {{ st: "humming", emph: false, antics: false }},
    "alerting": {{ st: "alerting", emph: true, antics: false }},
    "notifying": {{ st: "notifying", emph: false, antics: false }},
    "refusing": {{ st: "refusing", emph: false, antics: false }}
  }};
  var lastExpression = "";

  var POKE_REACTIONS = [
    {{ st: "happy", method: "bounce" }},
    {{ st: "playful", method: "burst" }},
    {{ st: "excited", method: "bounce" }},
    {{ st: "surprised", method: "spin" }},
    {{ st: "curious", method: "bounce" }},
    {{ st: "shy", method: "burst" }}
  ];
  var LABELS = {{ idle: "待机中", listening: "聆听中…", thinking: "思考中…", speaking: "播报中", error: "出错了" }};
  var aoraCfg = {aora_init_js};
  var bgCfg = {bg_init_js};
{_SUBTITLE_STYLE_JS}
  var aoraEl = document.getElementById("aoraEl");
  var aoraReady = false;
  var hasCustomBg = false;
  var pokeOverride = null, pokeTimer = null, pokeCount = 0, lastPokeIdx = -1, stopCount = 0;
  var w = document.getElementById("w"), q = document.getElementById("q"), abox = document.getElementById("abox"), a = document.getElementById("a");
  var orbShell = document.getElementById("orbShell"), statusText = document.getElementById("statusText"), stopBtn = document.getElementById("stopBtn");
  var wingL = document.getElementById("wingL"), wingR = document.getElementById("wingR"), mouth = document.getElementById("mouth");
  var barsL = wingL ? wingL.querySelectorAll(".wbar") : [], barsR = wingR ? wingR.querySelectorAll(".wbar") : [];
  var tlabel = document.getElementById("tlabel"), telapsed = document.getElementById("telapsed"), tbar = document.getElementById("tbar");
  var tscroll = document.getElementById("tscroll"), ttext = document.getElementById("ttext");
  var lastAi = "", lastThink = "", lastAudio = "", spec = null, specStart = 0, ttsDurMs = 0, ttsActive = false, keepOrbActive = false;
  var thinkStage = "", thinkDetail = "", thinkStartMs = 0, lastSeq = 0, lastState = "idle";
  var smoothed = [0, 0, 0, 0, 0];
  var qTimer = null, returnTimer = null, userScrollUntil = 0, thinkScrollUntil = 0;
  var scrollStartAt = 0, scrollLastTick = 0;

  function resolveAora(st, stage, expression) {{
    var ex = String(expression || "").toLowerCase();
    if (ex && AORA_MAP[ex]) return AORA_MAP[ex];
    var k = String(st || "idle").toLowerCase();
    var tg = String(stage || "").toLowerCase();
    var comp = tg ? (k + ":" + tg) : "";
    return (comp && AORA_MAP[comp]) || AORA_MAP[k] || AORA_MAP.idle;
  }}

  function isProcessing() {{
    return lastState === "listening" || lastState === "thinking" || lastState === "speaking" || !!ttsActive;
  }}

  function syncWrapClasses() {{
    if (!w) return;
    w.className = "wrap st-" + lastState + (aoraReady ? " has-aora" : "") + (hasCustomBg ? " has-custom-bg" : "");
    w.setAttribute("data-orb-state", lastState);
  }}

  function applyBackground(pb) {{
    if (!w || !pb || typeof pb !== "object") return;
    var t = String(pb.desktop_bg_type || bgCfg.desktop_bg_type || "solid").toLowerCase();
    var c = String(pb.desktop_bg_color || bgCfg.desktop_bg_color || "#000000");
    var g = String(pb.desktop_bg_gradient || bgCfg.desktop_bg_gradient || "");
    var img = String(pb.desktop_bg_image_url != null ? pb.desktop_bg_image_url : (bgCfg.desktop_bg_image_url || ""));
    bgCfg = {{ desktop_bg_type: t, desktop_bg_color: c, desktop_bg_gradient: g, desktop_bg_image_url: img }};
    if (t === "gradient" && g) {{
      w.style.background = g;
      hasCustomBg = true;
    }} else if (t === "image" && img) {{
      var u = img.indexOf("/static/") === 0 ? (BASE + img) : img;
      w.style.background = c + ' url("' + u + '") center center / cover no-repeat';
      hasCustomBg = true;
    }} else {{
      w.style.background = c;
      hasCustomBg = (c.toLowerCase() !== "#000000" && c.toLowerCase() !== "#000");
    }}
    syncWrapClasses();
  }}

  function goHome() {{
    clearTimeout(returnTimer);
    returnTimer = null;
    try {{ if (window.phonebox && typeof window.phonebox.goto === "function") {{ window.phonebox.goto(HOME); return; }} }} catch (_) {{}}
    fetch(BASE + "/api/phonebox/goto", {{ method: "POST", headers: {{ "Content-Type": "application/json" }}, body: JSON.stringify({{ page: HOME, countdown: 0 }}) }}).catch(function(){{}});
  }}

  function handlePoke() {{
    pokeCount += 1;
    if (orbShell && orbShell.classList) {{
      orbShell.classList.remove("is-squashing");
      void orbShell.offsetWidth;
      orbShell.classList.add("is-squashing");
    }}
    var idx = Math.floor(Math.random() * POKE_REACTIONS.length);
    if (POKE_REACTIONS.length > 1 && idx === lastPokeIdx) idx = (idx + 1) % POKE_REACTIONS.length;
    lastPokeIdx = idx;
    var rx = POKE_REACTIONS[idx] || POKE_REACTIONS[0];
    pokeOverride = rx.st;
    syncAoraVisual(lastState, thinkStage);
    if (aoraEl && rx.method && typeof aoraEl[rx.method] === "function") {{
      try {{ aoraEl[rx.method](); }} catch (_) {{}}
    }}
    clearTimeout(pokeTimer);
    pokeTimer = setTimeout(function () {{
      pokeTimer = null;
      pokeOverride = null;
      syncAoraVisual(lastState, thinkStage);
    }}, 1300);
  }}

  function stopTurn(reason) {{
    stopCount += 1;
    clearTimeout(returnTimer);
    returnTimer = null;
    return fetch(BASE + "/api/orb/stop", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ reason: reason || "user_stop", push_phonebox: true, stop_speaker: true }})
    }}).then(function (r) {{ return r && r.ok ? r.json() : null; }}).then(function (d) {{
      if (d && d.orb) applySnap(d.orb);
      return d;
    }}).catch(function () {{ return null; }});
  }}

  var homeBtnEl = document.getElementById("homeBtn");
  if (homeBtnEl) homeBtnEl.addEventListener("click", goHome);
  if (stopBtn) stopBtn.addEventListener("click", function () {{ stopTurn("stop_btn"); }});
  var orbElBtn = document.getElementById("orb");
  if (orbElBtn) {{
    var _lastTapAt = 0, _tapTimer = null;
    orbElBtn.addEventListener("click", function () {{
      var now = Date.now();
      if (_lastTapAt > 0 && (now - _lastTapAt) <= 320) {{
        _lastTapAt = 0;
        clearTimeout(_tapTimer);
        if (isProcessing()) stopTurn("double_tap");
        else handlePoke();
        return;
      }}
      _lastTapAt = now;
      if (isProcessing()) {{
        clearTimeout(_tapTimer);
        _tapTimer = setTimeout(function () {{ _lastTapAt = 0; handlePoke(); }}, 320);
      }} else {{
        handlePoke();
      }}
    }});
  }}
  ["touchstart", "wheel", "pointerdown"].forEach(function (ev) {{
    abox.addEventListener(ev, function () {{ userScrollUntil = Date.now() + 8000; }}, {{ passive: true }});
    tscroll.addEventListener(ev, function () {{ thinkScrollUntil = Date.now() + 8000; }}, {{ passive: true }});
  }});

  function setWings(vals, active, sounding) {{
    if (wingL) {{
      wingL.className = "wing left" + (active ? " is-active" : "") + (sounding ? " is-sounding" : "");
      wingL.setAttribute("data-wave-active", active ? "true" : "false");
      wingL.setAttribute("data-wave-source", active ? "spectrum" : "none");
    }}
    if (wingR) {{
      wingR.className = "wing right" + (active ? " is-active" : "") + (sounding ? " is-sounding" : "");
      wingR.setAttribute("data-wave-active", active ? "true" : "false");
      wingR.setAttribute("data-wave-source", active ? "spectrum" : "none");
    }}
    var sum = 0;
    for (var i = 0; i < 5; i++) {{
      var v = Math.max(0, Math.min(1, Number(vals[i]) || 0));
      sum += v;
      var sc = (0.16 + 0.84 * v).toFixed(3);
      var op = (active ? (0.48 + 0.52 * v) : 0).toFixed(2);
      var li = 4 - i;
      if (barsL[li]) {{ barsL[li].style.transform = "scaleY(" + sc + ")"; barsL[li].style.opacity = op; }}
      if (barsR[i]) {{ barsR[i].style.transform = "scaleY(" + sc + ")"; barsR[i].style.opacity = op; }}
    }}
    if (mouth && lastState === "speaking") {{
      var mean = sum / 5;
      mouth.style.transform = "scaleY(" + (0.28 + 0.92 * mean).toFixed(2) + ")";
    }} else if (mouth) {{
      mouth.style.transform = "";
    }}
  }}

  function resetWings() {{
    smoothed = [0, 0, 0, 0, 0];
    setWings(smoothed, false, false);
  }}

  function loadSpectrum(url, startedMs) {{
    if (!url) return;
    specStart = startedMs || Date.now();
    if (url === lastAudio && spec) return;
    lastAudio = url;
    spec = null;
    fetch(BASE + url).then(function(r){{ return r.ok ? r.json() : null; }}).then(function(d){{
      if (d && d.frames && lastAudio === url) {{
        spec = d;
        if (d.duration_ms && !ttsDurMs) ttsDurMs = d.duration_ms;
      }}
    }}).catch(function(){{}});
  }}

  function renderThinkingProgress(nowMs) {{
    if (lastState !== "thinking") return;
    var sec = thinkStartMs > 0 ? Math.max(0, Math.floor((nowMs - thinkStartMs) / 1000)) : 0;
    if (telapsed) telapsed.textContent = sec > 0 ? (sec + "s") : "";
    var isSynth = thinkStage === "synthesizing";
    var isSoftWait = thinkStage === "soft_wait";
    if (tbar) tbar.className = "tbar" + (isSynth ? " stage-synth" : "");
    var lbl = thinkDetail || "思考中…";
    if (isSynth) {{
      lbl = thinkDetail || "已收到回复，正在合成语音…";
    }} else if (isSoftWait) {{
      lbl = thinkDetail || "回复稍慢，正在等待重试…";
    }} else if (!lastThink) {{
      if (sec >= 12) lbl = "回复较长，请稍候…";
      else if (sec >= 5) lbl = "模型深度思考中…";
      else lbl = thinkDetail || "思考中…";
    }}
    if (tlabel) tlabel.textContent = lbl;
    if (!lastThink && ttext) {{
      tscroll.classList.remove("has-stream");
      ttext.textContent = isSynth
        ? "文本已就绪，正在生成自然语音播报…"
        : (isSoftWait
            ? "当前等待超时，仍在保持连接，请稍候或再问一次…"
            : (sec >= 10 ? "对话耗时稍长，正在整理完整回答…" : "已收到问题，正在等待助手思考回复…"));
    }}
  }}

  function tick() {{
    var nowMs = Date.now();
    if (lastState === "speaking" && spec && spec.frames && spec.frames.length) {{
      var idx = Math.floor((nowMs - specStart) / (spec.frame_ms || 50));
      if (idx >= 0 && idx < spec.frames.length) {{
        var row = spec.frames[idx], maxV = 0;
        for (var i = 0; i < 5; i++) {{
          var tv = Number(row[i]) || 0;
          var nv = smoothed[i] + (tv - smoothed[i]) * (tv > smoothed[i] ? 0.55 : 0.26);
          if (nv < 0.005) nv = 0;
          smoothed[i] = nv;
          if (nv > maxV) maxV = nv;
        }}
        setWings(smoothed, maxV > 0.01, maxV > 0.04);
      }} else {{
        resetWings();
      }}
    }} else {{
      if (wingL && wingL.getAttribute("data-wave-active") === "true") resetWings();
    }}

    if (lastState === "thinking") {{
      renderThinkingProgress(nowMs);
      if (lastThink && nowMs > thinkScrollUntil && tscroll.scrollHeight > tscroll.clientHeight + 2) {{
        var tMax = tscroll.scrollHeight - tscroll.clientHeight;
        if (tscroll.scrollTop < tMax) {{
          tscroll.scrollTop = Math.min(tMax, tscroll.scrollTop + 0.65);
        }}
      }}
    }} else if (lastAi && nowMs >= scrollStartAt && nowMs > userScrollUntil) {{
      var maxScroll = abox.scrollHeight - abox.clientHeight;
      if (maxScroll > 3) {{
        abox.classList.add("is-scrollable");
        if (scrollLastTick > 0 && abox.scrollTop < maxScroll) {{
          var dt = Math.min(0.1, (nowMs - scrollLastTick) / 1000);
          var speed = 28;
          if (ttsDurMs > 2500) {{
            var avail = Math.max(2.0, (ttsDurMs - 1400) / 1000);
            speed = Math.max(18, Math.min(68, maxScroll / avail));
          }}
          abox.scrollTop = Math.min(maxScroll, abox.scrollTop + speed * dt);
        }}
        scrollLastTick = nowMs;
      }}
    }}
    requestAnimationFrame(tick);
  }}
  requestAnimationFrame(tick);

{_MD_TO_PLAIN_JS}

  function setAttrSafe(el, k, v) {{
    if (!el) return;
    if (v === null || v === false || v === "") {{
      if (typeof el.removeAttribute === "function") el.removeAttribute(k);
    }} else if (v === true) {{
      if (typeof el.setAttribute === "function") el.setAttribute(k, "");
    }} else {{
      if (typeof el.setAttribute === "function") el.setAttribute(k, String(v));
    }}
  }}

  function syncAoraVisual(st, stage) {{
    if (!aoraEl) return;
    var m = resolveAora(st, stage, lastExpression);
    setAttrSafe(aoraEl, "character", aoraCfg.character || "dot");
    setAttrSafe(aoraEl, "style-id", aoraCfg.style_id || "vector");
    setAttrSafe(aoraEl, "variant", aoraCfg.variant || "solid");
    setAttrSafe(aoraEl, "color", aoraCfg.color || "");
    setAttrSafe(aoraEl, "face", aoraCfg.face || "");
    setAttrSafe(aoraEl, "state", pokeOverride || m.st);
    setAttrSafe(aoraEl, "emphasis", !!m.emph);
    setAttrSafe(aoraEl, "antics", !!m.antics);
    var vh = (typeof window !== "undefined" && window.innerHeight) ? window.innerHeight : 480;
    var orbPx = Math.round(Math.min(vh * 0.86, vh <= 360 ? 300 : 410));
    if (orbShell && orbShell.clientHeight) orbPx = Math.min(orbPx, orbShell.clientHeight);
    setAttrSafe(aoraEl, "size", String(orbPx));
  }}

  function markAoraReady() {{
    aoraReady = true;
    if (w) {{
      syncWrapClasses();
      if (typeof w.setAttribute === "function") w.setAttribute("data-aora-active", "true");
    }}
    syncAoraVisual(lastState, thinkStage);
  }}

  function canBootAora() {{
    try {{
      if (!aoraEl || typeof document === "undefined" || typeof document.createElement !== "function" || !document.head) return false;
      if (typeof window === "undefined" || !window.customElements || typeof window.customElements.define !== "function") return false;
      if (!("noModule" in document.createElement("script"))) return false;
      new Function("class C{{#x=1;}} return ({{a:1}})" + "?" + ".a " + "?" + "? 1;");
      return true;
    }} catch (_) {{
      return false;
    }}
  }}

  function bootAora() {{
    if (!canBootAora()) return;
    if (typeof window.customElements.get === "function" && window.customElements.get("aora-bot")) {{
      markAoraReady();
      return;
    }}
    try {{
      var sc = document.createElement("script");
      sc.type = "module";
      sc.crossOrigin = "anonymous";
      sc.src = BASE + "/static/vendor/aora-bot/aora-bot.js";
      sc.onload = function () {{
        if (window.customElements && typeof window.customElements.whenDefined === "function") {{
          window.customElements.whenDefined("aora-bot").then(markAoraReady).catch(function () {{}});
        }}
      }};
      document.head.appendChild(sc);
    }} catch (_) {{}}
  }}

  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {{
    window.addEventListener("resize", function () {{ syncAoraVisual(lastState, thinkStage); }});
  }}

  function applySnap(s) {{
    if (!s || typeof s !== "object") return;
    var seq = Number(s.state_seq) || 0;
    if (seq > 0 && lastSeq > 0 && seq < lastSeq && (lastSeq - seq) < 50) return;
    if (seq > 0) lastSeq = seq;

    var st = s.orb_state || "idle";
    var nextStage = (st === "thinking") ? String(s.thinking_stage || "").trim() : "";
    lastExpression = String(s.expression || "").toLowerCase();
    if (aoraEl && typeof aoraEl.setAttribute === "function") {{
      aoraEl.setAttribute("data-expression", lastExpression);
      aoraEl.setAttribute("data-expression-explicit", String(s.expression_explicit || "").toLowerCase());
    }}
    var prev = lastState;
    lastState = st;
    thinkStage = nextStage;
    ttsActive = !!s.tts_active;
    keepOrbActive = !!s.keep_orb;
    if (s.phonebox && typeof s.phonebox === "object") {{
      if (s.phonebox.home_page) HOME = String(s.phonebox.home_page);
      applyBackground(s.phonebox);
    }}
    applySubtitleStyle(w, s.display, s.phonebox || bgCfg);
    if (s.display && typeof s.display === "object") {{
      var d = s.display;
      if (d.aora_character) aoraCfg.character = String(d.aora_character);
      if (d.aora_style) aoraCfg.style_id = String(d.aora_style);
      if (d.aora_variant) aoraCfg.variant = String(d.aora_variant);
      if (typeof d.aora_color === "string") aoraCfg.color = d.aora_color;
      if (typeof d.aora_face === "string") aoraCfg.face = d.aora_face;
    }}
    if (prev !== st && pokeOverride) {{
      pokeOverride = null;
      clearTimeout(pokeTimer);
      pokeTimer = null;
    }}
    syncWrapClasses();
    if (statusText) {{
      var lbl = LABELS[st] || st;
      if (st === "thinking" && nextStage === "synthesizing") lbl = "合成语音…";
      statusText.textContent = lbl;
    }}
    if (stopBtn) {{
      var showStop = isProcessing();
      if (stopBtn.classList) stopBtn.classList.toggle("is-visible", showStop);
      if (showStop) stopBtn.removeAttribute("hidden");
      else stopBtn.setAttribute("hidden", "");
    }}
    syncAoraVisual(st, nextStage);

    // Any active session state (or explicit keep_orb hold) MUST cancel pending auto-return home!
    if (st === "listening" || st === "thinking" || st === "speaking" || ttsActive || keepOrbActive) {{
      clearTimeout(returnTimer);
      returnTimer = null;
    }}

    var u = mdToPlain(s.caption_user || s.user_text || "");
    var ai = (st === "thinking") ? "" : mdToPlain(s.caption_ai || s.subtitle || "");
    if (!u) {{
      q.textContent = "";
      q.classList.add("collapsed");
    }} else {{
      q.textContent = u;
      if (st === "listening" || st === "thinking" || !ai) {{
        clearTimeout(qTimer);
        q.classList.remove("collapsed");
      }}
    }}

    if (st === "thinking") {{
      thinkStage = (s.thinking_stage || "waiting_agent").trim();
      thinkDetail = mdToPlain(s.thinking_detail || "");
      var ts = Number(s.thinking_started_at_ms) || 0;
      if (ts > 0) thinkStartMs = ts;
      else if (prev !== "thinking" || thinkStartMs <= 0) thinkStartMs = Date.now();
      var th = mdToPlain(s.thinking_text || "");
      if (th !== lastThink) {{
        lastThink = th;
        if (th) {{
          tscroll.classList.add("has-stream");
          ttext.textContent = th;
          if (Date.now() > thinkScrollUntil) {{
            tscroll.scrollTop = Math.max(0, tscroll.scrollHeight - tscroll.clientHeight);
          }}
        }}
      }}
      renderThinkingProgress(Date.now());
    }} else {{
      lastThink = "";
      thinkStage = "";
      thinkDetail = "";
      thinkStartMs = 0;
      if (ai !== lastAi) {{
        lastAi = ai;
        a.textContent = ai;
        abox.scrollTop = 0;
        abox.classList.toggle("is-scrollable", abox.scrollHeight > abox.clientHeight + 3);
        scrollStartAt = Date.now() + 1200;
        scrollLastTick = 0;
        clearTimeout(qTimer);
        if (ai && u && (st === "speaking" || st === "idle")) {{
          q.classList.remove("collapsed");
          qTimer = setTimeout(function () {{ if (lastAi) q.classList.add("collapsed"); }}, 2200);
        }}
      }}
    }}

    if (st === "speaking" && s.audio_spectrum_url) {{
      ttsDurMs = Number(s.tts_duration_ms) || ttsDurMs;
      loadSpectrum(s.audio_spectrum_url, Number(s.tts_started_at_ms) || Date.now());
    }} else if (st !== "speaking") {{
      resetWings();
      if (prev === "speaking" && st === "idle" && !ttsActive && !keepOrbActive) {{
        clearTimeout(returnTimer);
        returnTimer = setTimeout(function () {{
          if (lastState !== "idle" || ttsActive || keepOrbActive) return;
          if (Date.now() < userScrollUntil) return;
          goHome();
        }}, Math.min(2500, IDLE_MS));
      }}
    }}
  }}

  window.Lx04CustomOrb = {{
    pluginId: "aora-bot",
    applySnap: applySnap,
    goHome: goHome,
    handlePoke: handlePoke,
    stopTurn: stopTurn,
    mdToPlain: mdToPlain,
    getAoraState: function () {{
      return {{ active: aoraReady, config: aoraCfg, state: pokeOverride || resolveAora(lastState, thinkStage).st, pokeCount: pokeCount, stopCount: stopCount, hasCustomBg: hasCustomBg }};
    }}
  }};
  applyBackground(bgCfg);
  applySubtitleStyle(w, {{}}, bgCfg);
  bootAora();
  syncAoraVisual(lastState, thinkStage);
  if (window.phonebox && typeof window.phonebox.on === "function") {{
    window.phonebox.on("push", function (p) {{ if (p && p.laoai) applySnap(p.laoai); }});
  }}
  function poll() {{
    fetch(BASE + "/api/orb").then(function(r){{ return r.ok ? r.json() : null; }}).then(applySnap).catch(function(){{}});
  }}
  poll();
  setInterval(poll, 450);
}})();
</script>"""


def build_orb_page_config(
    lx04_base_url: str,
    *,
    page_id: str = DEFAULT_ORB_PAGE_ID,
    title: str = DEFAULT_DESKTOP_PAGE_TITLE,
    icon: str = "⚪",
    home_page: str = "home",
    idle_return_seconds: int = DEFAULT_ORB_IDLE_RETURN_SECONDS,
    use_url_widget: bool = False,
    display_config: dict[str, Any] | None = None,
    background_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an official PhoneBox 12x6 Page object hosting the LaoAi orb (custom-html-only default)."""
    base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
    safe_home = urllib.parse.quote((home_page or "home").strip() or "home", safe="")
    orb_url = f"{base}/phonebox/orb?home={safe_home}"
    html_fallback = build_custom_html_orb_snippet(
        base,
        home_page=home_page,
        idle_return_seconds=idle_return_seconds,
        display_config=display_config,
        background_config=background_config,
    )
    return {
        "id": (page_id or DEFAULT_ORB_PAGE_ID).strip() or DEFAULT_ORB_PAGE_ID,
        "title": (title or DEFAULT_DESKTOP_PAGE_TITLE).strip() or DEFAULT_DESKTOP_PAGE_TITLE,
        "icon": (icon or "⚪").strip() or "⚪",
        "enabled": True,
        "idleSec": max(0, int(idle_return_seconds)),
        "widgets": [
            {
                "id": f"{(page_id or DEFAULT_ORB_PAGE_ID).strip()}-widget",
                "type": "html",
                "x": 0,
                "y": 0,
                "w": 12,
                "h": 6,
                "options": {
                    "url": orb_url if use_url_widget else "",
                    "html": html_fallback,
                    "transparent": False,
                },
            }
        ],
    }


def build_admin_settings_page_config(
    lx04_base_url: str,
    *,
    page_id: str = DEFAULT_ADMIN_SETTINGS_PAGE_ID,
) -> dict[str, Any]:
    """Build a PC-admin-only PhoneBox page (enabled=False so it NEVER appears on the 4-inch speaker)."""
    base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
    settings_url = f"{base}/phonebox/settings"
    return {
        "id": (page_id or DEFAULT_ADMIN_SETTINGS_PAGE_ID).strip() or DEFAULT_ADMIN_SETTINGS_PAGE_ID,
        "title": "老爱设置（仅电脑管理页）",
        "icon": "⚙️",
        # Strictly disabled on the 4-inch speaker panel; visible & editable in PC PhoneBox admin only.
        "enabled": False,
        "widgets": [
            {
                "id": f"{page_id}-widget",
                "type": "html",
                "x": 0,
                "y": 0,
                "w": 12,
                "h": 6,
                "options": {
                    "url": settings_url,
                    "html": (
                        f'<div style="padding:16px;color:#e2e8f0;font-family:system-ui">'
                        f'<h3>老爱桌面设置（电脑管理页）</h3>'
                        f'<p>请打开 <a href="{settings_url}" style="color:#38bdf8">{settings_url}</a> '
                        f'配置对话模式与唤醒来源（音箱 4 寸屏不做配置录入）。</p></div>'
                    ),
                    "transparent": False,
                },
            }
        ],
    }


def build_admin_settings_shortcut(
    lx04_base_url: str,
    *,
    shortcut_id: str = DEFAULT_ADMIN_SHORTCUT_ID,
) -> dict[str, Any]:
    """Build a PhoneBox shortcut entry opening the PC configuration panel (:8875/phonebox/settings)."""
    base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
    return {
        "id": shortcut_id,
        "label": "老爱设置",
        "icon": "⚙️",
        "color": "#38bdf8",
        "cmd": f"{base}/phonebox/settings",
    }


def build_exportable_pages_bundle(
    lx04_base_url: str,
    *,
    page_id: str = DEFAULT_ORB_PAGE_ID,
    title: str = DEFAULT_DESKTOP_PAGE_TITLE,
    icon: str = "⚪",
    home_page: str = "home",
    idle_return_seconds: int = DEFAULT_ORB_IDLE_RETURN_SECONDS,
    use_url_widget: bool = False,
    display_config: dict[str, Any] | None = None,
    background_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an official PhoneBox export/import bundle (`{"phonebox": "pages", "version": 1, "pages": [...]}`)."""
    return {
        "phonebox": "pages",
        "version": 1,
        "pages": [
            build_orb_page_config(
                lx04_base_url,
                page_id=page_id,
                title=title,
                icon=icon,
                home_page=home_page,
                idle_return_seconds=idle_return_seconds,
                use_url_widget=use_url_widget,
                display_config=display_config,
                background_config=background_config,
            )
        ],
    }


def build_orb_push_payload(snap: dict[str, Any]) -> dict[str, Any]:
    """Convert an authoritative /api/orb snapshot into a PhoneBox POST /api/push/laoai payload."""
    state = str(snap.get("orb_state") or "idle")
    subtitle = markdown_to_speaker_plain(str(snap.get("subtitle") or ""))
    caption_ai = "" if state == "thinking" else markdown_to_speaker_plain(str(snap.get("caption_ai") or subtitle))
    user_text = markdown_to_speaker_plain(str(snap.get("caption_user") or snap.get("user_text") or ""))
    payload: dict[str, Any] = {
        "orb_state": state,
        "subtitle": subtitle,
        "caption_ai": caption_ai,
        "caption_user": user_text,
        "user_text": user_text,
        "thinking_text": markdown_to_speaker_plain(str(snap.get("thinking_text") or "")),
        "thinking_stage": str(snap.get("thinking_stage") or ""),
        "thinking_detail": markdown_to_speaker_plain(str(snap.get("thinking_detail") or "")),
        "thinking_started_at_ms": int(snap.get("thinking_started_at_ms") or 0),
        "tts_active": bool(snap.get("tts_active", False)),
        "tts_started_at_ms": int(snap.get("tts_started_at_ms") or 0),
        "tts_duration_ms": int(snap.get("tts_duration_ms") or 0),
        "keep_orb": bool(snap.get("keep_orb", False)),
    }
    spec_url = snap.get("audio_spectrum_url")
    if isinstance(spec_url, str) and spec_url.strip():
        payload["audio_spectrum_url"] = spec_url.strip()
    seq = int(snap.get("state_seq") or 0)
    if seq > 0:
        payload["state_seq"] = seq
    pb = snap.get("phonebox")
    if isinstance(pb, dict):
        pb_out: dict[str, Any] = {}
        if pb.get("home_page"):
            pb_out["home_page"] = str(pb["home_page"])
        for bg_key in ("desktop_bg_type", "desktop_bg_color", "desktop_bg_gradient", "desktop_bg_image_url"):
            if bg_key in pb and isinstance(pb[bg_key], str):
                pb_out[bg_key] = pb[bg_key]
        if pb_out:
            payload["phonebox"] = pb_out
    disp = snap.get("display")
    if isinstance(disp, dict):
        payload["display"] = {
            "aora_character": str(disp.get("aora_character") or "dot"),
            "aora_style": str(disp.get("aora_style") or "vector"),
            "aora_variant": str(disp.get("aora_variant") or "solid"),
            "aora_color": str(disp.get("aora_color") or ""),
            "aora_face": str(disp.get("aora_face") or ""),
        }
    return payload


class PhoneBoxClient:
    """Thin stdlib HTTP client for PhoneBox PC Agent public endpoints (default :8765)."""

    def __init__(self, agent_url: str = DEFAULT_PHONEBOX_AGENT_URL, *, timeout: float = 3.0) -> None:
        self.agent_url = _clean_base_url(agent_url, DEFAULT_PHONEBOX_AGENT_URL)
        self.timeout = float(timeout)

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.agent_url}{path}"
        data = None
        headers: dict[str, str] = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                if not raw:
                    return {"ok": True, "status": resp.status}
                try:
                    parsed = json.loads(raw)
                    return parsed if isinstance(parsed, dict) else {"ok": True, "data": parsed}
                except json.JSONDecodeError:
                    return {"ok": True, "raw": raw}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"PhoneBox HTTP {exc.code} on {method} {path}: {body or exc}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"PhoneBox unreachable at {self.agent_url}: {exc.reason}") from exc

    def get_settings(self) -> dict[str, Any]:
        return self._request_json("GET", "/api/settings")

    def put_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        return self._request_json("PUT", "/api/settings", settings)

    def goto_page(self, page_id: str, *, countdown: int = 0) -> dict[str, Any]:
        safe_page = urllib.parse.quote(str(page_id).strip() or "1", safe="")
        cd = max(0, min(30, int(countdown)))
        return self._request_json("POST", f"/api/goto/{safe_page}?countdown={cd}", {})

    def goto_home(self, *, home_page: str = "home", countdown: int = 0) -> dict[str, Any]:
        return self.goto_page(home_page or "home", countdown=countdown)

    def push_value(self, key: str, payload: dict[str, Any], *, ttl: int | None = None) -> dict[str, Any]:
        safe_key = urllib.parse.quote(str(key).strip() or "laoai", safe="")
        q = f"?ttl={int(ttl)}" if ttl is not None and int(ttl) > 0 else ""
        return self._request_json("POST", f"/api/push/{safe_key}{q}", payload)

    def ensure_instant_switch(
        self,
        *,
        orb_page_id: str = DEFAULT_ORB_PAGE_ID,
        min_idle_sec: int = DEFAULT_ORB_IDLE_RETURN_SECONDS,
    ) -> bool:
        """Enforce minDwellSec=0, switchCountdownSec=0, and laoai-orb idleSec>=min_idle_sec.

        Preserves custom-html-only widget config untouched (never rewrites options.url).
        Returns True if settings were updated via PUT /api/settings, False if already compliant.
        """
        cfg = self.get_settings()
        display = dict(cfg.get("display") or {})
        need_put = False
        if int(display.get("minDwellSec") or 0) != 0 or int(display.get("switchCountdownSec") or 0) != 0:
            display["minDwellSec"] = 0
            display["switchCountdownSec"] = 0
            need_put = True

        pages_in = cfg.get("pages")
        pages_out = list(pages_in) if isinstance(pages_in, list) else None
        if pages_out is not None:
            for idx, page in enumerate(pages_out):
                if isinstance(page, dict) and str(page.get("id") or "") == orb_page_id:
                    raw_idle = page.get("idleSec")
                    cur_idle = int(raw_idle) if isinstance(raw_idle, (int, float)) else 0
                    if 0 < cur_idle < min_idle_sec:
                        new_page = dict(page)
                        new_page["idleSec"] = int(min_idle_sec)
                        pages_out[idx] = new_page
                        need_put = True
                    break

        if not need_put:
            return False

        updated = dict(cfg)
        updated["display"] = display
        if pages_out is not None:
            updated["pages"] = pages_out
        self.put_settings(updated)
        return True

    def probe(
        self,
        *,
        orb_page_id: str = DEFAULT_ORB_PAGE_ID,
        dsh_pet_page_id: str = "laoai-dsh-pet",
    ) -> dict[str, Any]:
        try:
            settings = self.get_settings()
        except Exception as exc:
            return {
                "reachable": False,
                "agent_url": self.agent_url,
                "orb_page_installed": False,
                "default_orb_page_installed": False,
                "dsh_pet_page_installed": False,
                "pages": [],
                "page_items": [],
                "error": str(exc),
            }
        pages = settings.get("pages") if isinstance(settings.get("pages"), list) else []
        page_ids = [str(p.get("id") or p.get("template") or "") for p in pages if isinstance(p, dict)]
        page_items = [
            {
                "id": str(p.get("id") or p.get("template") or ""),
                "title": str(p.get("title") or p.get("id") or ""),
                "icon": str(p.get("icon") or ""),
                "enabled": bool(p.get("enabled", True)),
            }
            for p in pages
            if isinstance(p, dict) and (p.get("id") or p.get("template"))
        ]
        shortcuts = settings.get("shortcuts") if isinstance(settings.get("shortcuts"), list) else []
        shortcut_ids = [str(s.get("id") or "") for s in shortcuts if isinstance(s, dict)]
        return {
            "reachable": True,
            "agent_url": self.agent_url,
            "orb_page_installed": orb_page_id in page_ids,
            "default_orb_page_installed": DEFAULT_ORB_PAGE_ID in page_ids,
            "dsh_pet_page_installed": dsh_pet_page_id in page_ids,
            "admin_shortcut_installed": DEFAULT_ADMIN_SHORTCUT_ID in shortcut_ids,
            "pages": page_ids,
            "page_items": page_items,
            "error": "",
        }

    def install_companion_pages(
        self,
        lx04_base_url: str,
        *,
        include_orb_page: bool = True,
        include_dsh_pet_page: bool = False,
        orb_page_id: str = DEFAULT_ORB_PAGE_ID,
        orb_title: str = DEFAULT_DESKTOP_PAGE_TITLE,
        orb_icon: str = "⚪",
        dsh_pet_page_id: str = "laoai-dsh-pet",
        dsh_pet_title: str = DEFAULT_DESKTOP_PAGE_TITLE,
        dsh_pet_icon: str = "🐾",
        dsh_pet_pet_id: str = "main",
        dsh_pet_character: str | None = None,
        include_dsh_pet_caption: bool = False,
        home_page: str = "home",
        idle_return_seconds: int = DEFAULT_ORB_IDLE_RETURN_SECONDS,
        use_url_widget: bool = False,
        include_admin_page: bool = True,
        display_config: dict[str, Any] | None = None,
        background_config: dict[str, Any] | None = None,
        retire_other_companion_pages: bool | None = None,
        extra_companion_page_ids: tuple[str, ...] | list[str] | None = None,
    ) -> PhoneBoxInstallResult:
        """Idempotently register/update the active LaoAi desktop page in PhoneBox via PUT /api/settings.

        Preserves all unrelated user PhoneBox pages and shortcuts untouched.
        When only one companion face is installed (the normal settings path), any other
        known companion page (legacy「老爱表情球」/ laoai-orb or laoai-dsh-pet) is removed
        so PhoneBox only shows one desktop-image page titled「老爱桌宠」.
        """
        from lx04_onebot.phonebox.dsh_pet import build_dsh_pet_page_config

        if not include_orb_page and not include_dsh_pet_page:
            raise ValueError("At least one of include_orb_page or include_dsh_pet_page must be True.")

        if retire_other_companion_pages is None:
            # Single-face sync retires the other companion page; dual install keeps both.
            retire_other_companion_pages = not (include_orb_page and include_dsh_pet_page)

        base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
        entries_to_install: list[dict[str, Any]] = []
        if include_orb_page:
            entries_to_install.append(
                build_orb_page_config(
                    base,
                    page_id=orb_page_id,
                    title=orb_title or DEFAULT_DESKTOP_PAGE_TITLE,
                    icon=orb_icon,
                    home_page=home_page,
                    idle_return_seconds=idle_return_seconds,
                    use_url_widget=use_url_widget,
                    display_config=display_config,
                    background_config=background_config,
                )
            )
        if include_dsh_pet_page:
            entries_to_install.append(
                build_dsh_pet_page_config(
                    base,
                    page_id=dsh_pet_page_id,
                    title=dsh_pet_title or DEFAULT_DESKTOP_PAGE_TITLE,
                    icon=dsh_pet_icon,
                    pet_id=dsh_pet_pet_id,
                    home_page=home_page,
                    idle_return_seconds=idle_return_seconds,
                    use_url_widget=use_url_widget,
                    include_caption_widget=include_dsh_pet_caption,
                    background_config=background_config,
                    character=dsh_pet_character,
                )
            )

        admin_page = build_admin_settings_page_config(base)
        admin_shortcut = build_admin_settings_shortcut(base)

        current = self.get_settings()
        updated = dict(current)

        pages = list(updated.get("pages")) if isinstance(updated.get("pages"), list) else []

        def _upsert_page(page_list: list[Any], entry: dict[str, Any]) -> None:
            eid = entry["id"]
            for idx, item in enumerate(page_list):
                if isinstance(item, dict) and item.get("id") == eid:
                    page_list[idx] = entry
                    return
            page_list.append(entry)

        installed_id_set = {str(entry["id"]) for entry in entries_to_install}
        if retire_other_companion_pages:
            retire_ids = set(COMPANION_DESKTOP_PAGE_IDS)
            retire_ids.add(str(orb_page_id or DEFAULT_ORB_PAGE_ID).strip() or DEFAULT_ORB_PAGE_ID)
            retire_ids.add(str(dsh_pet_page_id or "laoai-dsh-pet").strip() or "laoai-dsh-pet")
            if extra_companion_page_ids:
                for raw in extra_companion_page_ids:
                    pid = str(raw or "").strip()
                    if pid:
                        retire_ids.add(pid)
            retire_ids -= installed_id_set
            # Never touch the PC admin settings page or unrelated user pages.
            retire_ids.discard(DEFAULT_ADMIN_SETTINGS_PAGE_ID)
            if retire_ids:
                pages = [
                    item
                    for item in pages
                    if not (isinstance(item, dict) and str(item.get("id") or "") in retire_ids)
                ]

        for entry in entries_to_install:
            _upsert_page(pages, entry)
        if include_admin_page:
            _upsert_page(pages, admin_page)
        updated["pages"] = pages

        shortcuts = list(updated.get("shortcuts")) if isinstance(updated.get("shortcuts"), list) else []
        replaced_sc = False
        for idx, item in enumerate(shortcuts):
            if isinstance(item, dict) and item.get("id") == admin_shortcut["id"]:
                shortcuts[idx] = admin_shortcut
                replaced_sc = True
                break
        if not replaced_sc:
            shortcuts.append(admin_shortcut)
        updated["shortcuts"] = shortcuts

        self.put_settings(updated)
        primary = entries_to_install[0]
        installed_ids = tuple(entry["id"] for entry in entries_to_install)
        ids_label = "、".join(f"'{pid}'" for pid in installed_ids)
        retire_note = ""
        if retire_other_companion_pages:
            retire_note = "；已合并/移除其它桌面形象页，仅保留一个「老爱桌宠」"
        return PhoneBoxInstallResult(
            ok=True,
            agent_url=self.agent_url,
            orb_page_id=primary["id"],
            orb_widget_url=primary["widgets"][0]["options"]["url"],
            settings_url=admin_shortcut["cmd"],
            pages_count=len(pages),
            detail=(
                f"已通过 PUT /api/settings 写入 PhoneBox 页面 {ids_label}"
                f"（空闲 {idle_return_seconds}s 回主页）及电脑管理页入口{retire_note}。"
            ),
            installed_page_ids=installed_ids,
        )

    def install_orb_page(
        self,
        lx04_base_url: str,
        *,
        page_id: str = DEFAULT_ORB_PAGE_ID,
        title: str = DEFAULT_DESKTOP_PAGE_TITLE,
        icon: str = "⚪",
        home_page: str = "home",
        idle_return_seconds: int = DEFAULT_ORB_IDLE_RETURN_SECONDS,
        use_url_widget: bool = False,
        include_admin_page: bool = True,
        display_config: dict[str, Any] | None = None,
        background_config: dict[str, Any] | None = None,
        retire_other_companion_pages: bool = True,
    ) -> PhoneBoxInstallResult:
        """Idempotently register/update the LaoAi desktop (aora) page; retires the other companion page by default."""
        return self.install_companion_pages(
            lx04_base_url,
            include_orb_page=True,
            include_dsh_pet_page=False,
            orb_page_id=page_id,
            orb_title=title,
            orb_icon=icon,
            home_page=home_page,
            idle_return_seconds=idle_return_seconds,
            use_url_widget=use_url_widget,
            include_admin_page=include_admin_page,
            display_config=display_config,
            background_config=background_config,
            retire_other_companion_pages=retire_other_companion_pages,
        )

    def install_dsh_pet_page(
        self,
        lx04_base_url: str,
        *,
        page_id: str = "laoai-dsh-pet",
        title: str = DEFAULT_DESKTOP_PAGE_TITLE,
        icon: str = "🐾",
        pet_id: str = "main",
        include_caption_widget: bool = True,
        home_page: str = "home",
        idle_return_seconds: int = DEFAULT_ORB_IDLE_RETURN_SECONDS,
        use_url_widget: bool = False,
        include_admin_page: bool = True,
        background_config: dict[str, Any] | None = None,
        dsh_pet_character: str | None = None,
        retire_other_companion_pages: bool = True,
    ) -> PhoneBoxInstallResult:
        """Idempotently register/update the LaoAi desktop-pet page; retires laoai-orb by default."""
        return self.install_companion_pages(
            lx04_base_url,
            include_orb_page=False,
            include_dsh_pet_page=True,
            dsh_pet_page_id=page_id,
            dsh_pet_title=title,
            dsh_pet_icon=icon,
            dsh_pet_pet_id=pet_id,
            dsh_pet_character=dsh_pet_character,
            include_dsh_pet_caption=include_caption_widget,
            home_page=home_page,
            idle_return_seconds=idle_return_seconds,
            use_url_widget=use_url_widget,
            include_admin_page=include_admin_page,
            background_config=background_config,
            retire_other_companion_pages=retire_other_companion_pages,
        )
