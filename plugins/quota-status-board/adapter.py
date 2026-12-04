"""quota-status-board AgentPluginAdapter — PC-runnable collector lifecycle."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_PLUGIN_DIR = Path(__file__).resolve().parent
if str(_PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_DIR))

from collector import write_status_local  # noqa: E402

from lx04_onebot.plugins.base import AgentPluginAdapter, PluginRuntimeStatus
from lx04_onebot.plugins.registry import PluginInstallTarget, PluginManifest, load_plugin_manifests


class QuotaStatusBoardAdapter(AgentPluginAdapter):
    """Runs the local quota collector on start; does not require LX04."""

    def __init__(self, manifest: PluginManifest | None = None) -> None:
        if manifest is None:
            manifests = load_plugin_manifests(_PLUGIN_DIR.parent)
            for item in manifests:
                if item.plugin_id == "quota-status-board":
                    manifest = item
                    break
        if manifest is None:
            raise RuntimeError("quota-status-board plugin.json not found")
        self._manifest = manifest
        self._target = PluginInstallTarget.PC
        self._running = False
        self._config: dict[str, Any] = {}
        self._last_output: str = ""
        self._detail = "idle"

    @property
    def manifest(self) -> PluginManifest:
        return self._manifest

    async def start(self, install_target: PluginInstallTarget, config: dict[str, Any] | None = None) -> None:
        self._target = install_target
        self._config = dict(config or {})
        sources = self._config.get("sources_path")
        output = self._config.get("output_path")
        secrets = self._config.get("secrets_path")
        path = write_status_local(
            sources_path=Path(sources) if sources else None,
            output_path=Path(output) if output else None,
            secrets_file=Path(secrets) if secrets else None,
        )
        self._last_output = str(path)
        self._running = True
        self._detail = f"collector wrote {path} (target={install_target.value})"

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
