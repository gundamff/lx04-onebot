"""Plugin manifest schema and directory loader for lx04-onebot extensions."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class PluginInstallTarget(str, Enum):
    """Where an extra capability plugin can be installed and executed."""

    SPEAKER = "speaker"
    PC = "pc"
    BOTH = "both"


@dataclass(frozen=True)
class PluginManifest:
    """Declarative metadata for a bot-platform or extra-capability plugin."""

    plugin_id: str
    name: str
    platform: str  # e.g. "astrbot" | "dsh_tavern" | "hermes" | "status_dashboard"
    version: str
    description: str
    supported_targets: tuple[PluginInstallTarget, ...] = (
        PluginInstallTarget.PC,
        PluginInstallTarget.SPEAKER,
    )
    default_target: PluginInstallTarget = PluginInstallTarget.PC
    status: str = "planned"  # "planned" | "prototype" | "ready"
    capabilities: tuple[str, ...] = ()
    entrypoint: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PluginManifest:
        raw_targets = data.get("supported_targets", ["pc", "speaker"])
        targets = tuple(PluginInstallTarget(str(t)) for t in raw_targets)
        default_target = PluginInstallTarget(str(data.get("default_target", "pc")))
        if default_target not in targets and PluginInstallTarget.BOTH not in targets:
            raise ValueError(
                f"Plugin {data.get('plugin_id')!r} default_target={default_target.value!r} "
                f"is not in supported_targets={[t.value for t in targets]}"
            )
        return cls(
            plugin_id=str(data["plugin_id"]),
            name=str(data["name"]),
            platform=str(data["platform"]),
            version=str(data.get("version", "0.1.0")),
            description=str(data.get("description", "")),
            supported_targets=targets,
            default_target=default_target,
            status=str(data.get("status", "planned")),
            capabilities=tuple(str(c) for c in data.get("capabilities", [])),
            entrypoint=str(data.get("entrypoint", "")),
            extra=dict(data.get("extra", {})),
        )


def load_plugin_manifests(plugins_dir: str | Path) -> list[PluginManifest]:
    """Discover all `plugin.json` manifests under `plugins/<name>/plugin.json`."""
    root = Path(plugins_dir)
    if not root.is_dir():
        return []
    manifests: list[PluginManifest] = []
    for manifest_file in sorted(root.glob("*/plugin.json")):
        raw = json.loads(manifest_file.read_text(encoding="utf-8"))
        manifests.append(PluginManifest.from_dict(raw))
    return manifests


class PluginRegistry:
    """In-memory catalog of discovered plugins and their selected install targets."""

    def __init__(self, manifests: list[PluginManifest] | None = None) -> None:
        self._manifests: dict[str, PluginManifest] = {}
        for item in manifests or []:
            self._manifests[item.plugin_id] = item

    def list_plugins(self) -> list[PluginManifest]:
        return list(self._manifests.values())

    def get(self, plugin_id: str) -> PluginManifest | None:
        return self._manifests.get(plugin_id)

    def filter_by_target(self, target: PluginInstallTarget) -> list[PluginManifest]:
        return [
            m
            for m in self._manifests.values()
            if target in m.supported_targets or PluginInstallTarget.BOTH in m.supported_targets
        ]
