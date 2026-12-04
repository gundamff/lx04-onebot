"""AstrBot companion — PC-testable lifecycle, emotion hints, TTS chunking, command registry."""

from __future__ import annotations

import json
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from lx04_onebot.plugins.base import AgentPluginAdapter, PluginRuntimeStatus
from lx04_onebot.plugins.registry import PluginInstallTarget, PluginManifest, load_plugin_manifests

_PLUGIN_DIR = Path(__file__).resolve().parent
_DEFAULT_LOCAL_CONFIG = Path("config/astrbot-companion.local.toml")

# Minimal orb mood keywords for PC preview (not a full NLP stack).
_EMOTION_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("happy", ("哈哈", "太好了", "开心", "棒", "好的")),
    ("sad", ("抱歉", "难过", "可惜", "失败")),
    ("thinking", ("思考", "让我想想", "分析", "正在")),
    ("listening", ("请问", "你说", "我在听")),
)


def load_plugin_local_config(path: Path | None = None) -> dict[str, Any]:
    candidate = path or _DEFAULT_LOCAL_CONFIG
    if not candidate.is_file():
        return {
            "astrbot_webui_url": "http://127.0.0.1:6185",
            "onebot_probe_url": "http://127.0.0.1:6199/",
            "tts_chunk_chars": 80,
            "custom_commands": ["状态", "切换表情"],
        }
    with candidate.open("rb") as fh:
        data = tomllib.load(fh)
    return data if isinstance(data, dict) else {}


def emotion_hint_from_text(text: str) -> str:
    cleaned = (text or "").strip()
    if not cleaned:
        return "idle"
    for mood, keywords in _EMOTION_RULES:
        for word in keywords:
            if word in cleaned:
                return mood
    return "speaking"


def chunk_tts_text(text: str, max_chars: int = 80) -> list[str]:
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    limit = max(16, int(max_chars))
    chunks: list[str] = []
    buf = ""
    for ch in cleaned:
        buf += ch
        if len(buf) >= limit and ch in "。！？；\n.!?;":
            chunks.append(buf.strip())
            buf = ""
    if buf.strip():
        chunks.append(buf.strip())
    return chunks


def probe_http(url: str, *, timeout: float = 2.0) -> dict[str, Any]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"ok": True, "status": int(resp.status), "url": url}
    except urllib.error.HTTPError as exc:
        # HTTPError means the port answered — useful reachability signal for PC wiring tests.
        return {"ok": True, "status": int(exc.code), "url": url, "detail": "http_error_but_reachable"}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"ok": False, "status": 0, "url": url, "detail": str(exc)}


class AstrBotCompanionAdapter(AgentPluginAdapter):
    """PC-first AstrBot companion: probe + emotion/TTS helpers; secrets stay local."""

    def __init__(self, manifest: PluginManifest | None = None) -> None:
        if manifest is None:
            for item in load_plugin_manifests(_PLUGIN_DIR.parent):
                if item.plugin_id == "astrbot-companion":
                    manifest = item
                    break
        if manifest is None:
            raise RuntimeError("astrbot-companion plugin.json not found")
        self._manifest = manifest
        self._target = PluginInstallTarget.PC
        self._running = False
        self._config: dict[str, Any] = {}
        self._last_probe: dict[str, Any] = {}
        self._detail = "idle"

    @property
    def manifest(self) -> PluginManifest:
        return self._manifest

    async def start(self, install_target: PluginInstallTarget, config: dict[str, Any] | None = None) -> None:
        self._target = install_target
        local = load_plugin_local_config()
        merged = {**local, **(config or {})}
        self._config = merged
        webui = str(merged.get("astrbot_webui_url") or "http://127.0.0.1:6185")
        onebot = str(merged.get("onebot_probe_url") or "http://127.0.0.1:6199/")
        self._last_probe = {
            "webui": probe_http(webui),
            "onebot": probe_http(onebot),
            "emotion_demo": emotion_hint_from_text("好的，让我想想"),
            "tts_chunks_demo": chunk_tts_text(
                "第一句。第二句比较长一点用于分段。第三句。",
                max_chars=int(merged.get("tts_chunk_chars") or 80),
            ),
            "custom_commands": list(merged.get("custom_commands") or []),
        }
        self._running = True
        reachable = any(p.get("ok") for p in (self._last_probe["webui"], self._last_probe["onebot"]))
        self._detail = (
            f"pc helpers ready; astrbot reachable={reachable}; "
            f"probe={json.dumps(self._last_probe['webui'], ensure_ascii=False)}"
        )

    async def stop(self) -> None:
        self._running = False
        self._detail = "stopped"

    async def status(self) -> PluginRuntimeStatus:
        return PluginRuntimeStatus(
            plugin_id=self._manifest.plugin_id,
            platform=self._manifest.platform,
            install_target=self._target,
            implemented=True,
            running=self._running,
            detail=self._detail,
        )

    def last_probe(self) -> dict[str, Any]:
        return dict(self._last_probe)
