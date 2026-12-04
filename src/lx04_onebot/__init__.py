"""lx04-onebot: Speaker main app core & PC preview/debug runtime for Xiaomi XiaoAI LX04.

Three-repository ecosystem layout:
1. Speaker main app (this repo: https://github.com/gundamff/lx04-onebot):
   device/ (Android WebView kiosk shell) + src/lx04_onebot/ + config/ + in-tree
   quota-status-board and DSH Tavern / Hermes prototypes (which may split out later).
   NOTE: No flashing scripts and no platform plugin implementations belong inside src/lx04_onebot/.
2. Flashing, backup & install scripts: https://github.com/gundamff/lx04-flash
3. AstrBot companion plugin: https://github.com/gundamff/lx04-astrbot-plugin
"""

__version__ = "0.1.0.dev0"

__all__ = ["__version__"]
