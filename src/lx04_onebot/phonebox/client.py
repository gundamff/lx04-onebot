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

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

DEFAULT_PHONEBOX_AGENT_URL = "http://127.0.0.1:8765"
DEFAULT_ORB_PAGE_ID = "laoai-orb"
DEFAULT_ADMIN_SETTINGS_PAGE_ID = "laoai-settings"
DEFAULT_ADMIN_SHORTCUT_ID = "laoai-settings"


@dataclass(frozen=True)
class PhoneBoxInstallResult:
    ok: bool
    agent_url: str
    orb_page_id: str
    orb_widget_url: str
    settings_url: str
    pages_count: int = 0
    detail: str = ""


def _clean_base_url(raw: str, fallback: str) -> str:
    cleaned = (raw or "").strip().rstrip("/")
    return cleaned if cleaned else fallback.rstrip("/")


def build_custom_html_orb_snippet(
    lx04_base_url: str,
    *,
    home_page: str = "1",
    idle_return_seconds: int = 15,
) -> str:
    """Build a lightweight sandboxed Custom HTML snippet for PhoneBox's `html` widget.

    Works when a user pastes this into a PhoneBox Custom HTML widget without setting
    `options.url` (or as fallback). Display & tap only — zero mute/ASR/TTS logic here.
    """
    base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
    base_js = json.dumps(base)
    home_js = json.dumps((home_page or "1").strip() or "1")
    idle_ms = max(3000, int(idle_return_seconds) * 1000) if idle_return_seconds > 0 else 15000
    return f"""<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: 100%; height: 100%; background: #000; color: #f4f6fb; overflow: hidden; font-family: system-ui, "PingFang SC", "Microsoft YaHei", sans-serif; }}
  .wrap {{ position: relative; width: 100%; height: 100%; display: flex; flex-direction: column; align-items: center; justify-content: space-between; padding: 14px 36px 22px; }}
  .stage {{ position: relative; width: 100%; flex: 0 0 46%; display: flex; align-items: center; justify-content: center; }}
  .orb {{ position: relative; width: 148px; height: 148px; border-radius: 50%; background: #fff; box-shadow: 0 0 28px rgba(255,255,255,0.12); animation: breathe 3.2s ease-in-out infinite; cursor: pointer; }}
  .wrap.st-listening .orb {{ box-shadow: 0 0 0 3px rgba(74,222,128,.45), 0 0 32px rgba(74,222,128,.24); animation: pulse 1.3s ease-in-out infinite; }}
  .wrap.st-thinking .orb {{ animation: floaty 2s ease-in-out infinite; }}
  .wrap.st-speaking .orb {{ box-shadow: 0 0 0 2px rgba(74,222,128,.35), 0 0 30px rgba(74,222,128,.2); animation: bob .58s ease-in-out infinite; }}
  .eye {{ position: absolute; top: 34%; width: 11%; height: 22%; border-radius: 999px; background: #0a0a0c; animation: blink 4.2s ease-in-out infinite; transition: all .18s ease; }}
  .eye.l {{ left: 31%; }} .eye.r {{ right: 31%; }}
  .wrap.st-listening .eye {{ top: 30%; height: 27%; }}
  .wrap.st-thinking .eye {{ top: 35%; height: 15%; animation: gaze 2.2s ease-in-out infinite; }}
  .wrap.st-speaking .eye {{ top: 33%; height: 21%; animation: speakEye .58s ease-in-out infinite; }}
  .wave {{ position: absolute; left: 4px; top: 50%; transform: translateY(-50%); height: 104px; display: flex; align-items: flex-end; }}
  .bar {{ width: 6px; height: 100%; border-radius: 999px; background: #4ade80; margin-right: 6px; transform-origin: center bottom; transform: scaleY(0.06); opacity: 0.3; transition: transform 60ms linear, opacity 100ms ease; }}
  .caps {{ width: 100%; flex: 1 1 auto; min-height: 0; display: flex; flex-direction: column; align-items: center; overflow: hidden; margin-top: 6px; }}
  .q {{ flex: 0 0 auto; max-width: 100%; font-size: 14px; color: #6dff9a; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; transition: opacity .35s ease, max-height .35s ease; max-height: 24px; margin-bottom: 4px; }}
  .q.collapsed {{ opacity: 0; max-height: 0; margin: 0; overflow: hidden; }}
  .a-box {{ flex: 1 1 auto; min-height: 0; width: 100%; overflow-y: auto; -webkit-overflow-scrolling: touch; padding: 2px 10px 8px; text-align: center; }}
  .a {{ font-size: 16px; line-height: 1.45; color: #f8fafc; word-break: break-word; }}
  .home-btn {{ position: absolute; right: 14px; bottom: 8px; border: 1px solid rgba(148,163,184,.28); background: rgba(15,23,42,.65); color: #cbd5e1; border-radius: 999px; padding: 3px 10px; font-size: 11px; cursor: pointer; }}
  @keyframes breathe {{ 0%,100% {{ transform: scale(1); }} 50% {{ transform: scale(1.03); }} }}
  @keyframes pulse {{ 0%,100% {{ transform: scale(1); }} 50% {{ transform: scale(1.045); }} }}
  @keyframes floaty {{ 0%,100% {{ transform: translateY(0); }} 50% {{ transform: translateY(-5px); }} }}
  @keyframes bob {{ 0%,100% {{ transform: scale(1) translateY(0); }} 50% {{ transform: scale(1.03) translateY(-2px); }} }}
  @keyframes blink {{ 0%,88%,100% {{ transform: scaleY(1); }} 94% {{ transform: scaleY(0.12); }} }}
  @keyframes gaze {{ 0%,100% {{ transform: translateX(0); }} 35% {{ transform: translateX(-5px); }} 70% {{ transform: translateX(5px); }} }}
  @keyframes speakEye {{ 0%,100% {{ transform: scaleY(1); }} 50% {{ transform: scaleY(0.8); }} }}
</style>
<div class="wrap st-idle" id="w">
  <div class="stage">
    <div class="wave" id="wave"><span class="bar"></span><span class="bar"></span><span class="bar"></span><span class="bar"></span><span class="bar"></span></div>
    <div class="orb" id="orb" title="点按返回待机"><div class="eye l"></div><div class="eye r"></div></div>
  </div>
  <div class="caps">
    <div class="q" id="q"></div>
    <div class="a-box" id="abox"><div class="a" id="a"></div></div>
  </div>
  <button class="home-btn" id="homeBtn" type="button">返回待机</button>
</div>
<script>
(function () {{
  var BASE = {base_js};
  var HOME = {home_js};
  var IDLE_MS = {idle_ms};
  var w = document.getElementById("w"), q = document.getElementById("q"), abox = document.getElementById("abox"), a = document.getElementById("a");
  var bars = document.querySelectorAll("#wave .bar");
  var lastAi = "", lastAudio = "", spec = null, specStart = 0, qTimer = null, returnTimer = null, userScrollUntil = 0, lastState = "idle";
  function goHome() {{
    try {{ if (window.phonebox && typeof window.phonebox.goto === "function") {{ window.phonebox.goto(HOME); return; }} }} catch (_) {{}}
    fetch(BASE + "/api/phonebox/goto", {{ method: "POST", headers: {{ "Content-Type": "application/json" }}, body: JSON.stringify({{ page: HOME, countdown: 0 }}) }}).catch(function(){{}});
  }}
  document.getElementById("homeBtn").addEventListener("click", goHome);
  abox.addEventListener("touchstart", function () {{ userScrollUntil = Date.now() + 8000; }}, {{ passive: true }});
  function setBars(vals) {{
    for (var i = 0; i < bars.length; i++) {{
      var v = Math.max(0, Math.min(1, Number(vals[i]) || 0));
      bars[i].style.transform = "scaleY(" + (0.06 + 0.94 * v).toFixed(3) + ")";
      bars[i].style.opacity = (0.28 + 0.72 * v).toFixed(2);
    }}
  }}
  function loadSpectrum(url, startedMs) {{
    if (!url || url === lastAudio) return;
    lastAudio = url;
    spec = null;
    specStart = startedMs || Date.now();
    fetch(BASE + url).then(function(r){{ return r.ok ? r.json() : null; }}).then(function(d){{ if (d && d.frames) spec = d; }}).catch(function(){{}});
  }}
  function tick() {{
    if (lastState === "speaking" && spec && spec.frames && spec.frames.length) {{
      var idx = Math.floor((Date.now() - specStart) / (spec.frame_ms || 50));
      if (idx >= 0 && idx < spec.frames.length) setBars(spec.frames[idx]);
      else setBars([0,0,0,0,0]);
    }} else {{
      setBars([0,0,0,0,0]);
    }}
    if (Date.now() > userScrollUntil && abox.scrollHeight > abox.clientHeight + 4) {{
      abox.scrollTop = Math.min(abox.scrollHeight - abox.clientHeight, abox.scrollTop + 0.55);
    }}
    requestAnimationFrame(tick);
  }}
  requestAnimationFrame(tick);
  function applySnap(s) {{
    if (!s) return;
    var st = s.orb_state || "idle";
    var prev = lastState;
    lastState = st;
    w.className = "wrap st-" + st;
    var u = (s.caption_user || s.user_text || "").trim();
    var ai = (s.caption_ai || s.subtitle || "").trim();
    if (ai !== lastAi) {{
      lastAi = ai;
      a.textContent = ai;
      abox.scrollTop = 0;
      clearTimeout(qTimer);
      q.classList.remove("collapsed");
      if (ai && u && (st === "speaking" || st === "idle")) {{
        qTimer = setTimeout(function () {{ q.classList.add("collapsed"); }}, 2200);
      }}
    }}
    q.textContent = u;
    if (!u) q.classList.add("collapsed");
    if (st === "speaking" && s.audio_spectrum_url) loadSpectrum(s.audio_spectrum_url, s.tts_started_at_ms);
    if (prev === "speaking" && st === "idle") {{
      clearTimeout(returnTimer);
      returnTimer = setTimeout(function () {{ if (Date.now() > userScrollUntil) goHome(); }}, Math.min(2500, IDLE_MS));
    }}
  }}
  if (window.phonebox && typeof window.phonebox.on === "function") {{
    window.phonebox.on("push", function (p) {{ if (p && p.laoai) applySnap(p.laoai); }});
  }}
  setInterval(function () {{
    fetch(BASE + "/api/orb").then(function(r){{ return r.json(); }}).then(applySnap).catch(function(){{}});
  }}, 450);
}})();
</script>"""


def build_orb_page_config(
    lx04_base_url: str,
    *,
    page_id: str = DEFAULT_ORB_PAGE_ID,
    title: str = "老爱表情球",
    icon: str = "⚪",
    home_page: str = "1",
    idle_return_seconds: int = 15,
    use_url_widget: bool = True,
) -> dict[str, Any]:
    """Build an official PhoneBox 12x6 Page object hosting the LaoAi orb."""
    base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
    safe_home = urllib.parse.quote((home_page or "1").strip() or "1", safe="")
    orb_url = f"{base}/phonebox/orb?home={safe_home}"
    html_fallback = build_custom_html_orb_snippet(
        base,
        home_page=home_page,
        idle_return_seconds=idle_return_seconds,
    )
    return {
        "id": (page_id or DEFAULT_ORB_PAGE_ID).strip() or DEFAULT_ORB_PAGE_ID,
        "title": (title or "老爱表情球").strip() or "老爱表情球",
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
                    "transparent": True,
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
    title: str = "老爱表情球",
    icon: str = "⚪",
    home_page: str = "1",
    idle_return_seconds: int = 15,
    use_url_widget: bool = True,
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
            )
        ],
    }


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

    def goto_home(self, *, home_page: str = "1", countdown: int = 0) -> dict[str, Any]:
        return self.goto_page(home_page or "1", countdown=countdown)

    def push_value(self, key: str, payload: dict[str, Any], *, ttl: int | None = None) -> dict[str, Any]:
        safe_key = urllib.parse.quote(str(key).strip() or "laoai", safe="")
        q = f"?ttl={int(ttl)}" if ttl is not None and int(ttl) > 0 else ""
        return self._request_json("POST", f"/api/push/{safe_key}{q}", payload)

    def probe(self, *, orb_page_id: str = DEFAULT_ORB_PAGE_ID) -> dict[str, Any]:
        try:
            settings = self.get_settings()
        except Exception as exc:
            return {
                "reachable": False,
                "agent_url": self.agent_url,
                "orb_page_installed": False,
                "pages": [],
                "error": str(exc),
            }
        pages = settings.get("pages") if isinstance(settings.get("pages"), list) else []
        page_ids = [str(p.get("id") or p.get("template") or "") for p in pages if isinstance(p, dict)]
        shortcuts = settings.get("shortcuts") if isinstance(settings.get("shortcuts"), list) else []
        shortcut_ids = [str(s.get("id") or "") for s in shortcuts if isinstance(s, dict)]
        return {
            "reachable": True,
            "agent_url": self.agent_url,
            "orb_page_installed": orb_page_id in page_ids,
            "admin_shortcut_installed": DEFAULT_ADMIN_SHORTCUT_ID in shortcut_ids,
            "pages": page_ids,
            "error": "",
        }

    def install_orb_page(
        self,
        lx04_base_url: str,
        *,
        page_id: str = DEFAULT_ORB_PAGE_ID,
        title: str = "老爱表情球",
        icon: str = "⚪",
        home_page: str = "1",
        idle_return_seconds: int = 15,
        use_url_widget: bool = True,
        include_admin_page: bool = True,
    ) -> PhoneBoxInstallResult:
        """Idempotently register/update the LaoAi orb page and PC settings shortcut in PhoneBox via PUT /api/settings."""
        base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
        orb_page = build_orb_page_config(
            base,
            page_id=page_id,
            title=title,
            icon=icon,
            home_page=home_page,
            idle_return_seconds=idle_return_seconds,
            use_url_widget=use_url_widget,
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

        _upsert_page(pages, orb_page)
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
        return PhoneBoxInstallResult(
            ok=True,
            agent_url=self.agent_url,
            orb_page_id=orb_page["id"],
            orb_widget_url=orb_page["widgets"][0]["options"]["url"],
            settings_url=admin_shortcut["cmd"],
            pages_count=len(pages),
            detail=f"已通过 PUT /api/settings 写入 PhoneBox 页面 '{orb_page['id']}'（空闲 {idle_return_seconds}s 回主页）及电脑管理页入口。",
        )
