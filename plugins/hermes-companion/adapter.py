"""Hermes companion — Mode 3 handoff hooks + session status (PC); never touches Nabu APK."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, Callable

from lx04_onebot.plugins.base import AgentPluginAdapter, PluginRuntimeStatus
from lx04_onebot.plugins.registry import PluginInstallTarget, PluginManifest, load_plugin_manifests

_PLUGIN_DIR = Path(__file__).resolve().parent
_DEFAULT_LOCAL_CONFIG = Path("config/hermes-companion.local.toml")

HandoffHook = Callable[[dict[str, Any]], None]


def load_plugin_local_config(path: Path | None = None) -> dict[str, Any]:
    candidate = path or _DEFAULT_LOCAL_CONFIG
    if not candidate.is_file():
        return {
            "realtime_provider_preference": "local_loopback",
            "note": "PC handoff hooks only; cloud Hermes streaming remains a host realtime stub/gap",
        }
    with candidate.open("rb") as fh:
        data = tomllib.load(fh)
    return data if isinstance(data, dict) else {}


class HermesCompanionAdapter(AgentPluginAdapter):
    """In-process Mode 3 handoff hook registry for PC tests. No APK reverse engineering."""

    def __init__(self, manifest: PluginManifest | None = None) -> None:
        if manifest is None:
            for item in load_plugin_manifests(_PLUGIN_DIR.parent):
                if item.plugin_id == "hermes-companion":
                    manifest = item
                    break
        if manifest is None:
            raise RuntimeError("hermes-companion plugin.json not found")
        self._manifest = manifest
        self._target = PluginInstallTarget.PC
        self._running = False
        self._hooks: list[HandoffHook] = []
        self._session: dict[str, Any] = {"state": "idle", "provider": "", "events": []}
        self._config: dict[str, Any] = {}
        self._detail = "idle"

    @property
    def manifest(self) -> PluginManifest:
        return self._manifest

    def register_handoff_hook(self, hook: HandoffHook) -> None:
        self._hooks.append(hook)

    def clear_hooks(self) -> None:
        self._hooks.clear()

    def emit_handoff(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Simulate XiaoAI wake → Mode 3 handoff on PC without device audio."""
        event = {
            "kind": "handoff",
            "payload": dict(payload),
            "hooks_notified": len(self._hooks),
        }
        self._session["state"] = "handed_off"
        self._session["provider"] = str(
            payload.get("provider") or self._config.get("realtime_provider_preference") or "local_loopback"
        )
        events = list(self._session.get("events") or [])
        events.append(event)
        self._session["events"] = events[-20:]
        for hook in list(self._hooks):
            hook(dict(payload))
        return event

    def session_status(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "session": dict(self._session),
            "hook_count": len(self._hooks),
            "nabu_apk_touched": False,
        }

    async def start(self, install_target: PluginInstallTarget, config: dict[str, Any] | None = None) -> None:
        self._target = install_target
        local = load_plugin_local_config()
        self._config = {**local, **(config or {})}
        self._session = {
            "state": "ready",
            "provider": str(self._config.get("realtime_provider_preference") or "local_loopback"),
            "events": [],
        }
        self._running = True
        self._detail = (
            f"handoff hooks ready (pc); preferred_provider={self._session['provider']}; "
            "closed Nabu APK is never opened or decompiled"
        )

    async def stop(self) -> None:
        self._running = False
        self._session["state"] = "stopped"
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
