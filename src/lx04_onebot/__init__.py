"""lx04-onebot: Speaker main app core & PC preview/debug runtime for Xiaomi XiaoAI LX04.

Repository three-part layout:
1. Speaker main app (device/ + src/lx04_onebot/ + config/):
   emotion orb, basic settings, three conversation modes (stock XiaoAI / OneBot /
   bidirectional realtime voice), wake/ASR bypass contracts, and TTS playback.
   NOTE: No flashing scripts and no platform plugin implementations belong here.
2. Flashing & installation scripts: standalone top-level flash/ directory.
3. Agent adapter plugins (AstrBot, DSH Tavern, Hermes, etc.): standalone top-level plugins/ directory.
"""

__version__ = "0.1.0.dev0"

__all__ = ["__version__"]
