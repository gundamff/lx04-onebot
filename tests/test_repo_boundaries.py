"""Tests verifying three-repo split boundaries in slimmed lx04-onebot."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from lx04_onebot.plugins import (
    PluginInstallTarget,
    load_plugin_adapter_from_dir,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGINS_DIR = REPO_ROOT / "plugins"
APP_SRC_DIR = REPO_ROOT / "src" / "lx04_onebot"

LX04_FLASH_URL = "https://github.com/gundamff/lx04-flash"
LX04_ASTRBOT_URL = "https://github.com/gundamff/lx04-astrbot-plugin"


def test_slimmed_repository_boundaries_and_cross_links() -> None:
    # 1. No root LICENSE or NOTICE file (license remains TBD)
    assert not (REPO_ROOT / "LICENSE").exists()
    assert not (REPO_ROOT / "LICENSE.txt").exists()
    assert not (REPO_ROOT / "NOTICE").exists()

    # 2. Moved flash/ tree is gone; no .ps1 or .sh scripts in app src or device
    assert not (REPO_ROOT / "flash").exists()
    assert list(APP_SRC_DIR.rglob("*.ps1")) == []
    assert list(APP_SRC_DIR.rglob("*.sh")) == []
    assert list((REPO_ROOT / "device").rglob("*.ps1")) == []
    assert list((REPO_ROOT / "device").rglob("*.sh")) == []

    # 3. No duplicate in-tree AstrBot plugin copy; pointer README exists instead
    astrbot_dir = PLUGINS_DIR / "astrbot-companion"
    assert not (astrbot_dir / "adapter.py").exists()
    assert not (astrbot_dir / "plugin.json").exists()
    assert not (REPO_ROOT / "config" / "astrbot-companion.example.toml").exists()
    astrbot_pointer = (astrbot_dir / "README.md").read_text(encoding="utf-8")
    assert LX04_ASTRBOT_URL in astrbot_pointer

    # 4. src/lx04_onebot/plugins/ contains ONLY host-side loader/registry & abstract interface
    internal_plugin_py = sorted(p.name for p in (APP_SRC_DIR / "plugins").glob("*.py"))
    assert internal_plugin_py == ["__init__.py", "base.py", "registry.py"]

    # 5. Remaining in-tree plugins are quota-status-board + DSH/Hermes prototypes
    assert (PLUGINS_DIR / "plugin-manifest.schema.json").is_file()
    schema = json.loads((PLUGINS_DIR / "plugin-manifest.schema.json").read_text(encoding="utf-8"))
    assert "plugin_id" in schema["required"]
    for plugin_id in ("dsh-tavern-companion", "hermes-companion", "quota-status-board"):
        manifest = json.loads((PLUGINS_DIR / plugin_id / "plugin.json").read_text(encoding="utf-8"))
        assert manifest["status"] == "prototype"
        assert manifest["entrypoint"].endswith("Adapter")
        assert (PLUGINS_DIR / plugin_id / "adapter.py").is_file()
        assert not (APP_SRC_DIR / "plugins" / f"{plugin_id.replace('-', '_')}.py").exists()

    # 6. Key docs cross-link cleanly to the two split repos
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    arch = (REPO_ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    modules = (REPO_ROOT / "docs" / "modules.md").read_text(encoding="utf-8")
    roadmap = (REPO_ROOT / "docs" / "roadmap.md").read_text(encoding="utf-8")
    hw_notes = (REPO_ROOT / "docs" / "hardware-notes.md").read_text(encoding="utf-8")
    device_readme = (REPO_ROOT / "device" / "README.md").read_text(encoding="utf-8")
    plugins_readme = (PLUGINS_DIR / "README.md").read_text(encoding="utf-8")

    for text in (readme, arch, modules, roadmap, hw_notes, device_readme, plugins_readme):
        assert LX04_FLASH_URL in text
        assert LX04_ASTRBOT_URL in text


def test_host_can_path_load_external_standalone_plugin_directory(tmp_path: Path) -> None:
    ext_dir = tmp_path / "external-sample-plugin"
    ext_dir.mkdir()
    (ext_dir / "plugin.json").write_text(
        json.dumps(
            {
                "plugin_id": "external-sample",
                "name": "External Sample Plugin",
                "platform": "sample",
                "version": "0.1.0",
                "description": "Path-loaded external plugin smoke test.",
                "supported_targets": ["pc"],
                "default_target": "pc",
                "status": "prototype",
                "entrypoint": "adapter.py:SampleExternalAdapter",
            }
        ),
        encoding="utf-8",
    )
    (ext_dir / "adapter.py").write_text(
        "\n".join(
            [
                "from lx04_onebot.plugins.base import AgentPluginAdapter, PluginRuntimeStatus",
                "from lx04_onebot.plugins.registry import PluginInstallTarget",
                "class SampleExternalAdapter(AgentPluginAdapter):",
                "    def __init__(self, manifest):",
                "        self._manifest = manifest",
                "        self._running = False",
                "    @property",
                "    def manifest(self):",
                "        return self._manifest",
                "    async def start(self, install_target, config=None):",
                "        self._running = True",
                "    async def stop(self):",
                "        self._running = False",
                "    async def status(self):",
                "        return PluginRuntimeStatus(",
                "            plugin_id=self._manifest.plugin_id,",
                "            platform=self._manifest.platform,",
                "            install_target=PluginInstallTarget.PC,",
                "            implemented=True,",
                "            running=self._running,",
                "        )",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    loaded = load_plugin_adapter_from_dir(ext_dir)
    assert loaded.manifest.plugin_id == "external-sample"

    async def _run() -> None:
        await loaded.start(PluginInstallTarget.PC, {})
        st = await loaded.status()
        assert st.running is True
        await loaded.stop()
        st2 = await loaded.status()
        assert st2.running is False

    asyncio.run(_run())
