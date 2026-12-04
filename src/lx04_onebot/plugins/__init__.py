"""Host-side loader, registry, and neutral interface for external `plugins/` packages.

Boundary rule:
- Core speaker main app features (emotion orb, basic settings, three conversation modes,
  wake/ASR bypass, TTS playback) belong in `device/` + `src/lx04_onebot/`.
- Flashing and installation scripts belong in standalone top-level `flash/`.
- Concrete agent adapter plugins (AstrBot, DSH 酒馆, Hermes, etc.) MUST stay in the
  standalone top-level `plugins/` directory, NOT inside `src/lx04_onebot/`.
"""

from __future__ import annotations

from lx04_onebot.plugins.base import AgentPluginAdapter, PluginRuntimeStatus
from lx04_onebot.plugins.registry import (
    PluginInstallTarget,
    PluginManifest,
    PluginRegistry,
    load_plugin_adapter,
    load_plugin_manifests,
    parse_entrypoint,
)

__all__ = [
    "AgentPluginAdapter",
    "PluginInstallTarget",
    "PluginManifest",
    "PluginRegistry",
    "PluginRuntimeStatus",
    "load_plugin_adapter",
    "load_plugin_manifests",
    "parse_entrypoint",
]
