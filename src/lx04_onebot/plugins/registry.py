"""Plugin manifest schema and directory/path loader for lx04-onebot extensions."""

from __future__ import annotations

import importlib.util
import json
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from lx04_onebot.plugins.base import AgentPluginAdapter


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


def load_plugin_manifest_from_dir(plugin_dir: str | Path) -> PluginManifest:
    """Load a single `plugin.json` directly from a standalone plugin directory."""
    manifest_file = Path(plugin_dir) / "plugin.json"
    if not manifest_file.is_file():
        raise FileNotFoundError(f"Plugin manifest not found: {manifest_file}")
    raw = json.loads(manifest_file.read_text(encoding="utf-8"))
    return PluginManifest.from_dict(raw)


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


def parse_entrypoint(entrypoint: str) -> tuple[str, str]:
    """Parse `adapter.py:ClassName` style entrypoints used by plugins."""
    cleaned = (entrypoint or "").strip()
    if not cleaned or ":" not in cleaned:
        raise ValueError(f"Invalid plugin entrypoint {entrypoint!r}; expected 'file.py:Symbol'")
    module_part, _, symbol = cleaned.partition(":")
    module_part = module_part.strip()
    symbol = symbol.strip()
    if not module_part or not symbol:
        raise ValueError(f"Invalid plugin entrypoint {entrypoint!r}; expected 'file.py:Symbol'")
    return module_part, symbol


def _load_adapter_from_root(manifest: PluginManifest, plugin_root: Path) -> AgentPluginAdapter:
    if not manifest.entrypoint:
        raise ValueError(f"Plugin {manifest.plugin_id!r} has empty entrypoint (still planned?)")
    module_file, symbol = parse_entrypoint(manifest.entrypoint)
    target = plugin_root / module_file
    if not target.is_file():
        raise FileNotFoundError(f"Plugin entrypoint file not found: {target}")
    module_name = f"lx04_external_plugin_{manifest.plugin_id.replace('-', '_')}_{target.stem}"
    spec = importlib.util.spec_from_file_location(module_name, target)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load plugin module spec for {target}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    attr = getattr(module, symbol, None)
    if attr is None:
        raise AttributeError(f"Plugin symbol {symbol!r} not found in {target}")
    adapter_obj = attr(manifest) if callable(attr) else attr
    for required in ("manifest", "start", "stop", "status"):
        if not hasattr(adapter_obj, required):
            raise TypeError(f"Plugin {manifest.plugin_id!r} entrypoint missing {required}()")
    return adapter_obj  # type: ignore[return-value]


def load_plugin_adapter(
    manifest: PluginManifest,
    plugins_dir: str | Path,
) -> AgentPluginAdapter:
    """Import a concrete AgentPluginAdapter from `plugins/<id>/<entrypoint>` via importlib.

    Host code stays free of platform business logic; only path-based loading lives here.
    """
    plugin_root = Path(plugins_dir) / manifest.plugin_id
    return _load_adapter_from_root(manifest, plugin_root)


def load_plugin_adapter_from_dir(plugin_dir: str | Path) -> AgentPluginAdapter:
    """Load an external standalone plugin repo checkout (e.g. `../lx04-astrbot-plugin`) by path."""
    root = Path(plugin_dir)
    manifest = load_plugin_manifest_from_dir(root)
    return _load_adapter_from_root(manifest, root)
