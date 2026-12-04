"""DSH Tavern companion — PC persona sync + orb mood mapping (no LX04 required)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

from lx04_onebot.plugins.base import AgentPluginAdapter, PluginRuntimeStatus
from lx04_onebot.plugins.registry import PluginInstallTarget, PluginManifest, load_plugin_manifests

_PLUGIN_DIR = Path(__file__).resolve().parent
_DEFAULT_LOCAL_CONFIG = Path("config/dsh-tavern-companion.local.toml")

_DEFAULT_MOOD_MAP = {
    "joy": "happy",
    "anger": "angry",
    "sadness": "sad",
    "neutral": "idle",
    "affection": "happy",
    "curious": "thinking",
}


def load_plugin_local_config(path: Path | None = None) -> dict[str, Any]:
    candidate = path or _DEFAULT_LOCAL_CONFIG
    if not candidate.is_file():
        return {
            "persona_file": "config/feeds/dsh-persona.local.json",
            "mood_map": dict(_DEFAULT_MOOD_MAP),
        }
    with candidate.open("rb") as fh:
        data = tomllib.load(fh)
    return data if isinstance(data, dict) else {}


def load_persona(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {
            "name": "",
            "summary": "",
            "mood": "neutral",
            "loaded": False,
            "detail": f"persona file missing: {path}（可复制示例到 gitignored 路径）",
        }
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"name": "", "summary": "", "mood": "neutral", "loaded": False, "detail": str(exc)}
    if not isinstance(raw, dict):
        return {"name": "", "summary": "", "mood": "neutral", "loaded": False, "detail": "persona JSON must be object"}
    return {
        "name": str(raw.get("name") or raw.get("char_name") or ""),
        "summary": str(raw.get("summary") or raw.get("description") or "")[:240],
        "mood": str(raw.get("mood") or "neutral"),
        "loaded": True,
        "detail": f"loaded {path}",
    }


def map_mood_to_orb(mood: str, mood_map: dict[str, str] | None = None) -> str:
    table = mood_map or _DEFAULT_MOOD_MAP
    key = (mood or "neutral").strip().lower()
    return table.get(key, table.get("neutral", "idle"))


class DshTavernCompanionAdapter(AgentPluginAdapter):
    """PC-testable persona load + mood→orb mapping. No secrets; persona path is local-only."""

    def __init__(self, manifest: PluginManifest | None = None) -> None:
        if manifest is None:
            for item in load_plugin_manifests(_PLUGIN_DIR.parent):
                if item.plugin_id == "dsh-tavern-companion":
                    manifest = item
                    break
        if manifest is None:
            raise RuntimeError("dsh-tavern-companion plugin.json not found")
        self._manifest = manifest
        self._target = PluginInstallTarget.PC
        self._running = False
        self._persona: dict[str, Any] = {}
        self._orb_mood = "idle"
        self._detail = "idle"

    @property
    def manifest(self) -> PluginManifest:
        return self._manifest

    async def start(self, install_target: PluginInstallTarget, config: dict[str, Any] | None = None) -> None:
        self._target = install_target
        local = load_plugin_local_config()
        merged = {**local, **(config or {})}
        persona_path = Path(str(merged.get("persona_file") or "config/feeds/dsh-persona.local.json"))
        mood_map = merged.get("mood_map") if isinstance(merged.get("mood_map"), dict) else dict(_DEFAULT_MOOD_MAP)
        mood_map = {str(k): str(v) for k, v in mood_map.items()}
        self._persona = load_persona(persona_path)
        self._orb_mood = map_mood_to_orb(str(self._persona.get("mood") or "neutral"), mood_map)
        self._running = True
        self._detail = (
            f"persona_loaded={self._persona.get('loaded')} orb_mood={self._orb_mood} "
            f"name={self._persona.get('name')!r}"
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

    def persona_snapshot(self) -> dict[str, Any]:
        return {"persona": dict(self._persona), "orb_mood": self._orb_mood}
