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
    RealtimeSessionOptions,
    RealtimeToolCall,
    RealtimeVoiceBackend,
    RealtimeVoiceBackendStub,
    create_realtime_backend,
)
from lx04_onebot.realtime.doubao_seeduplex import DoubaoSeeduplexRealtimeBackend
from lx04_onebot.realtime.gemini_live import GeminiLiveRealtimeBackend
from lx04_onebot.realtime.host_session import (
    RealtimeHostConfig,
    RealtimeHostSession,
    RealtimeHostSnapshot,
    RealtimeOrbTarget,
)
from lx04_onebot.realtime.local_loopback import LocalLoopbackRealtimeBackend, build_loopback_pcm16
from lx04_onebot.realtime.playback import (
    ACTION_PLAY_TTS,
    ACTION_STOP_TTS,
    KIOSK_KEEPALIVE_COMPONENT,
    NullRealtimePlaybackSink,
    REALTIME_SPEAKER_DOWNLINK_RATE_HZ,
    RealtimePlaybackSink,
    RecordingRealtimePlaybackSink,
    SpeakerAlarmRealtimePlaybackSink,
    SpeakerStreamRealtimePlaybackSink,
    WavOrbRealtimePlaybackSink,
    build_speaker_alarm_play_adb_args,
    build_speaker_alarm_stop_adb_args,
)
from lx04_onebot.realtime.uplink import (
    DEFAULT_FRAME_DURATION_MS,
    DEFAULT_INPUT_SAMPLE_RATE_HZ,
    DEFAULT_PCM16_FRAME_BYTES,
    AsyncIterableMicSource,
    QueueRealtimeMicSource,
    RealtimeMicSource,
    pcm_chunks_from_wav_bytes,
    pcm_frame_byte_size,
    slice_pcm_frames,
)

__all__ = [
    "ACTION_PLAY_TTS",
    "ACTION_STOP_TTS",
    "AsyncIterableMicSource",
    "DEFAULT_FRAME_DURATION_MS",
    "DEFAULT_INPUT_SAMPLE_RATE_HZ",
    "DEFAULT_PCM16_FRAME_BYTES",
    "DoubaoSeeduplexRealtimeBackend",
    "GeminiLiveRealtimeBackend",
    "KIOSK_KEEPALIVE_COMPONENT",
    "LocalLoopbackRealtimeBackend",
    "NullRealtimePlaybackSink",
    "QueueRealtimeMicSource",
    "RealtimeAudioChunk",
    "RealtimeEvent",
    "RealtimeHostConfig",
    "RealtimeHostSession",
    "RealtimeHostSnapshot",
    "RealtimeMicSource",
    "RealtimeOrbTarget",
    "RealtimePlaybackSink",
    "RealtimeSessionInfo",
    "RealtimeSessionOptions",
    "RealtimeToolCall",
    "RealtimeVoiceBackend",
    "RealtimeVoiceBackendStub",
    "REALTIME_SPEAKER_DOWNLINK_RATE_HZ",
    "RecordingRealtimePlaybackSink",
    "SpeakerAlarmRealtimePlaybackSink",
    "SpeakerStreamRealtimePlaybackSink",
    "WavOrbRealtimePlaybackSink",
    "build_loopback_pcm16",
    "build_speaker_alarm_play_adb_args",
    "build_speaker_alarm_stop_adb_args",
    "create_realtime_backend",
    "pcm_chunks_from_wav_bytes",
    "pcm_frame_byte_size",
    "slice_pcm_frames",
]
