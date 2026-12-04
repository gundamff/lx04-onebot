"""Host-side loader, registry, and neutral interface for external plugins.

Boundary rule:
- Core speaker main app features (emotion orb, basic settings, three conversation modes,
  wake/ASR bypass, TTS playback) belong in `device/` + `src/lx04_onebot/`.
- Flashing and installation scripts live in https://github.com/gundamff/lx04-flash.
- The AstrBot companion plugin lives in https://github.com/gundamff/lx04-astrbot-plugin
  and can be path-loaded with `load_plugin_adapter_from_dir`.
- In-tree prototypes (quota-status-board, DSH Tavern, Hermes) live under top-level
  `plugins/`, NOT inside `src/lx04_onebot/`.
"""

from __future__ import annotations

from lx04_onebot.plugins.base import AgentPluginAdapter, PluginRuntimeStatus
from lx04_onebot.plugins.registry import (
    PluginInstallTarget,
    PluginManifest,
    PluginRegistry,
    load_plugin_adapter,
    load_plugin_adapter_from_dir,
    load_plugin_manifest_from_dir,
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
    "load_plugin_adapter_from_dir",
    "load_plugin_manifest_from_dir",
    "load_plugin_manifests",
    "parse_entrypoint",
]
