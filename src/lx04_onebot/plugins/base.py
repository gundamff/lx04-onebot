"""Abstract plugin adapter interface for in-tree and external-repo plugins.

NOTE: This module only defines the host-side interface contract so `src/lx04_onebot/`
stays clean as the speaker main app runtime. Concrete platform adapter plugins live
either in standalone repositories (e.g. https://github.com/gundamff/lx04-astrbot-plugin,
loaded via `registry.load_plugin_adapter_from_dir`) or in the top-level `plugins/`
directory (`quota-status-board`, plus DSH Tavern / Hermes prototypes loaded via
`registry.load_plugin_adapter`).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from lx04_onebot.plugins.registry import PluginInstallTarget, PluginManifest


@dataclass(frozen=True)
class PluginRuntimeStatus:
    """Minimal status snapshot reported by an external adapter plugin."""

    plugin_id: str
    platform: str
    install_target: PluginInstallTarget
    implemented: bool = False
    running: bool = False
    detail: str = ""


class AgentPluginAdapter(ABC):
    """Neutral V1 lifecycle interface for external agent adapter plugins."""

    @property
    @abstractmethod
    def manifest(self) -> PluginManifest:
        """Return the declarative manifest loaded from `plugin.json`."""

    @abstractmethod
    async def start(self, install_target: PluginInstallTarget, config: dict[str, Any] | None = None) -> None:
        """Initialize the plugin for the selected install target (`speaker` or `pc`)."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop the plugin cleanly."""

    @abstractmethod
    async def status(self) -> PluginRuntimeStatus:
        """Return current implementation and runtime status."""
