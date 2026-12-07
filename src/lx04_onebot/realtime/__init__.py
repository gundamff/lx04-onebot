"""Provider-agnostic bidirectional realtime voice backend interfaces (Conversation Mode 3).

Mode 3 bypasses OneBot for the live speech session and connects directly to a
bidirectional realtime voice / bidirectional TTS backend such as:
- OpenAI Realtime
- Gemini Live
- Doubao Seeduplex
- Hermes
- Custom compatible WebSocket/WebRTC endpoints

XiaoAI wake-word arbitration can still trigger the session handoff, after which
microphone capture and speaker output belong to the realtime backend.

NOTE: First version defines the clean provider-agnostic contract and configuration
surfaces only. Platform-specific audio streaming implementations will be added by
priority without reverse-engineering closed-source APKs.
"""

from __future__ import annotations

from lx04_onebot.realtime.base import (
    RealtimeAudioChunk,
    RealtimeEvent,
    RealtimeSessionInfo,
    RealtimeVoiceBackend,
    RealtimeVoiceBackendStub,
    create_realtime_backend,
)
from lx04_onebot.realtime.doubao_seeduplex import DoubaoSeeduplexRealtimeBackend
from lx04_onebot.realtime.gemini_live import GeminiLiveRealtimeBackend
from lx04_onebot.realtime.local_loopback import LocalLoopbackRealtimeBackend

__all__ = [
    "DoubaoSeeduplexRealtimeBackend",
    "GeminiLiveRealtimeBackend",
    "LocalLoopbackRealtimeBackend",
    "RealtimeAudioChunk",
    "RealtimeEvent",
    "RealtimeSessionInfo",
    "RealtimeVoiceBackend",
    "RealtimeVoiceBackendStub",
    "create_realtime_backend",
]
