"""Stateful runtime backing the unified LX04/PC Settings UI, Emotion Orb, and Status Preview."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from lx04_onebot import __version__
from lx04_onebot.asr import (
    filter_zh_stt_text,
    inspect_wav_bytes,
    save_asr_debug_wav,
    transcribe_wav_bytes,
)
from lx04_onebot.bridge import DailyManagementBridgeStub
from lx04_onebot.config import (
    DEFAULT_DESKTOP_BG_COLOR,
    DEFAULT_DESKTOP_BG_GRADIENT,
    EarlyFeedbackConfig,
    ProactiveConfig,
    AppConfig,
    ConfigError,
    PHONEBOX_RESERVED_PORT,
    RealtimeConnectionProfile,
    config_to_basic_settings_dict,
    infer_onebot_backend_type,
    legacy_mode_from_axes,
    derive_axes_from_legacy,
    load_config,
    normalize_conversation_mode,
    save_config_toml,
    save_local_secrets,
    validate_config,
    SUPPORTED_REALTIME_LOCAL_AGENT_MODES,
)
from lx04_onebot.early_feedback import (
    FillerAudioCache,
    is_early_filler_audio_url,
    pick_filler_phrase,
)
from lx04_onebot.reply_router import JevReplyRouter
from lx04_onebot.models import (
    ConversationMode,
    DeviceEvent,
    DeviceEventType,
    OrbDisplayState,
    PipelineState,
    TurnRecord,
)
from lx04_onebot.onebot import (
    AgentGateway,
    OneBotReverseWSClient,
    create_onebot_gateway,
    test_onebot_connectivity,
)
from lx04_onebot.outbound_proxy import PROXY_SECRET_KEY, configured_proxy, validate_proxy_url
from lx04_onebot.phonebox import (
    DEFAULT_DSH_PET_PAGE_ID,
    DEFAULT_DESKTOP_PAGE_TITLE,
    DEFAULT_ORB_PAGE_ID,
    DSH_PET_ASSETS_STATIC_PREFIX,
    DSH_PET_ASSETS_VERSION,
    DshPetClient,
    DshPetProxyResult,
    PhoneBoxClient,
    build_custom_html_caption_widget_snippet,
    build_custom_html_dsh_pet_widget_snippet,
    build_custom_html_orb_snippet,
    build_dsh_pet_page_config,
    build_exportable_pages_bundle,
    build_orb_page_config,
    build_orb_push_payload,
    list_self_hosted_asset_files,
    load_animation_catalog,
    map_orb_state_to_dsh_pet,
    normalize_pet_character,
    normalize_pet_clip_name,
    proxy_dsh_pet_request,
    with_pet_character_query,
)
from lx04_onebot.pipeline import TurnBasedPipeline
from lx04_onebot.plugins import load_plugin_manifests
from lx04_onebot.realtime import (
    NullRealtimePlaybackSink,
    RealtimeAudioChunk,
    RealtimeHostConfig,
    RealtimeHostSession,
    RealtimeMicSource,
    RealtimePlaybackSink,
    RealtimeSessionOptions,
    RealtimeToolCall,
    RealtimeVoiceBackend,
    SpeakerAlarmRealtimePlaybackSink,
    SpeakerStreamRealtimePlaybackSink,
    WavOrbRealtimePlaybackSink,
    create_realtime_backend,
    pcm_chunks_from_wav_bytes,
)
from lx04_onebot.realtime.device_native import DeviceNativeDuplexRealtimeBackend
from lx04_onebot.realtime.doubao_seeduplex import (
    DEFAULT_DOUBAO_SEEDUPLEX_ENDPOINT,
    DEFAULT_DOUBAO_SEEDUPLEX_MODEL,
    DEFAULT_DOUBAO_SEEDUPLEX_VOICE,
    DoubaoSeeduplexRealtimeBackend,
)
from lx04_onebot.realtime.local_agent import (
    RealtimeLocalAgentConfig,
    RealtimeLocalAgentExecutor,
    default_local_agent_tool_schema,
)
from lx04_onebot.realtime.telemetry_events import parse_telemetry_events
from lx04_onebot.speaker_client import SpeakerApkClient, normalize_speaker_base_url
from lx04_onebot.text import markdown_to_speaker_plain
from lx04_onebot.web.expressions import (
    DEFAULT_EXPRESSION_ROTATE_INTERVAL_MS,
    derive_expression,
    expression_group_id,
    normalize_expression,
    rotate_expression_in_group,
    session_default_expression,
)
from lx04_onebot.tts import create_tts_provider, extract_wav_spectrum_file, list_system_voices, speak_plain_segmented

logger = logging.getLogger(__name__)

BUILTIN_EXPRESSION_PACKS: dict[str, dict[str, Any]] = {
    "dot-classic": {
        "id": "dot-classic",
        "name": "球球 · 经典实色 (Dot)",
        "engine": "aora-bot",
        "author": "Powered by Aora Bot (MIT)",
        "version": "1.0.0",
        "character": "dot",
        "style_id": "vector",
        "variant": "solid",
        "color": "cream",
        "face": "capsule",
        "background": "#070b14",
        "glow": "#e2d4b7",
        "accent_listening": "#34d399",
        "accent_thinking": "#a78bfa",
        "accent_speaking": "#fbbf24",
    },
    "beep-neon": {
        "id": "beep-neon",
        "name": "哔哔机器人 · 暗夜霓虹 (Beep Neon)",
        "engine": "aora-bot",
        "author": "Powered by Aora Bot (MIT)",
        "version": "1.0.0",
        "character": "beep",
        "style_id": "vector",
        "variant": "neon",
        "color": "cyan",
        "face": "screen",
        "background": "#050914",
        "glow": "#22d3ee",
        "accent_listening": "#34d399",
        "accent_thinking": "#818cf8",
        "accent_speaking": "#f59e0b",
    },
    "mochi-glass": {
        "id": "mochi-glass",
        "name": "糯糯 · 柔光琉璃 (Mochi Glass)",
        "engine": "aora-bot",
        "author": "Powered by Aora Bot (MIT)",
        "version": "1.0.0",
        "character": "mochi",
        "style_id": "vector",
        "variant": "glass",
        "color": "blue",
        "face": "cute",
        "background": "#060d1c",
        "glow": "#38bdf8",
        "accent_listening": "#34d399",
        "accent_thinking": "#a78bfa",
        "accent_speaking": "#fbbf24",
    },
    "nimbo-soft": {
        "id": "nimbo-soft",
        "name": "云宝 · 柔雾云朵 (Nimbo Soft)",
        "engine": "aora-bot",
        "author": "Powered by Aora Bot (MIT)",
        "version": "1.0.0",
        "character": "nimbo",
        "style_id": "vector",
        "variant": "soft",
        "color": "cyan",
        "face": "sparkle",
        "background": "#06111c",
        "glow": "#67e8f9",
        "accent_listening": "#2dd4bf",
        "accent_thinking": "#818cf8",
        "accent_speaking": "#fcd34d",
    },
    "miso-sticker": {
        "id": "miso-sticker",
        "name": "喵喵 · 暖橙贴纸 (Miso Sticker)",
        "engine": "aora-bot",
        "author": "Powered by Aora Bot (MIT)",
        "version": "1.0.0",
        "character": "miso",
        "style_id": "vector",
        "variant": "sticker",
        "color": "orange",
        "face": "cute",
        "background": "#120c07",
        "glow": "#fb923c",
        "accent_listening": "#4ade80",
        "accent_thinking": "#c084fc",
        "accent_speaking": "#fde047",
    },
    "twinkle-pixel": {
        "id": "twinkle-pixel",
        "name": "亮亮 · 像素潮玩 (Twinkle Pixel)",
        "engine": "aora-bot",
        "author": "Powered by Aora Bot (MIT)",
        "version": "1.0.0",
        "character": "twinkle",
        "style_id": "pixel",
        "variant": "crisp",
        "color": "yellow",
        "face": "cute",
        "background": "#0b0b18",
        "glow": "#facc15",
        "accent_listening": "#34d399",
        "accent_thinking": "#a78bfa",
        "accent_speaking": "#fb923c",
    },
}

AORA_CHARACTER_CATALOG: list[dict[str, str]] = [
    {"id": "dot", "name_zh": "球球", "name_en": "Dot", "note": "经典圆球 · 胶囊眼"},
    {"id": "mochi", "name_zh": "糯糯", "name_en": "Mochi", "note": "软糯团子"},
    {"id": "beep", "name_zh": "哔哔", "name_en": "Beep", "note": "桌面小机器人"},
    {"id": "nimbo", "name_zh": "云宝", "name_en": "Nimbo", "note": "云朵伙伴"},
    {"id": "twinkle", "name_zh": "亮亮", "name_en": "Twinkle", "note": "小星星"},
    {"id": "miso", "name_zh": "喵喵", "name_en": "Miso", "note": "橘猫"},
    {"id": "pip", "name_zh": "团团", "name_en": "Pip", "note": "灵动团子"},
    {"id": "byte", "name_zh": "比特", "name_en": "Byte", "note": "紫罗兰极客"},
    {"id": "luna", "name_zh": "露娜", "name_en": "Luna", "note": "弯月"},
    {"id": "orbi", "name_zh": "环环", "name_en": "Orbi", "note": "行星环"},
    {"id": "chatty", "name_zh": "叨叨", "name_en": "Chatty", "note": "对话气泡"},
    {"id": "waddle", "name_zh": "摇摇", "name_en": "Waddle", "note": "小企鹅"},
    {"id": "hop", "name_zh": "跳跳", "name_en": "Hop", "note": "小兔"},
    {"id": "lumi", "name_zh": "点点", "name_en": "Lumi", "note": "灵感灯泡"},
    {"id": "berry", "name_zh": "莓莓", "name_en": "Berry", "note": "小草莓"},
    {"id": "boba", "name_zh": "波波", "name_en": "Boba", "note": "珍珠奶茶"},
]

AORA_STYLE_VARIANTS: dict[str, list[str]] = {
    "vector": [
        "solid",
        "neon",
        "glass",
        "soft",
        "outline",
        "sticker",
        "paper",
        "riso",
        "pencil",
        "marker",
        "crayon",
        "watercolor",
        "chalk",
        "origami",
        "relief",
        "gothic",
    ],
    "pixel": ["crisp", "dot", "block"],
    "kaomoji": ["plain", "bubble"],
    "ascii": ["classic"],
}

AORA_COLOR_OPTIONS: list[dict[str, str]] = [
    {"id": "", "label": "跟随角色默认"},
    {"id": "cream", "label": "奶白 (cream)"},
    {"id": "cyan", "label": "青蓝 (cyan)"},
    {"id": "blue", "label": "天蓝 (blue)"},
    {"id": "violet", "label": "紫罗兰 (violet)"},
    {"id": "orange", "label": "暖橙 (orange)"},
    {"id": "yellow", "label": "明黄 (yellow)"},
    {"id": "green", "label": "翠绿 (green)"},
    {"id": "pink", "label": "粉红 (pink)"},
    {"id": "magenta", "label": "洋红 (magenta)"},
    {"id": "red", "label": "赤红 (red)"},
    {"id": "sage", "label": "鼠尾草 (sage)"},
    {"id": "ivory", "label": "象牙白 (ivory)"},
    {"id": "navy", "label": "深海蓝 (navy)"},
    {"id": "black", "label": "墨黑/反白 (black)"},
]

AORA_FACE_OPTIONS: list[dict[str, str]] = [
    {"id": "", "label": "跟随角色默认"},
    {"id": "cute", "label": "萌系圆眼 (cute)"},
    {"id": "capsule", "label": "胶囊眼 (capsule)"},
    {"id": "eyes", "label": "大眼模式 (eyes)"},
    {"id": "line", "label": "极简线条脸 (line)"},
    {"id": "sparkle", "label": "星光眼 (sparkle)"},
    {"id": "glossy", "label": "水润光泽眼 (glossy)"},
    {"id": "screen", "label": "像素屏眼 (screen)"},
    {"id": "shades", "label": "墨镜酷眼 (shades)"},
    {"id": "brow", "label": "有眉表情 (brow)"},
    {"id": "button", "label": "纽扣眼 (button)"},
    {"id": "specs", "label": "圆眼镜 (specs)"},
    {"id": "bigmouth", "label": "大嘴活力 (bigmouth)"},
]

AORA_STATE_MAPPING: dict[str, dict[str, str]] = {
    "idle": {"aora_state": "idle", "desc": "自然呼吸眨眼 + 偶发闲置小动作"},
    "listening": {"aora_state": "listening", "desc": "专注倾听 + 放大聚睛 + 拾音光晕"},
    "thinking": {"aora_state": "thinking", "desc": "上望思考 + 思维气泡点特效"},
    "speaking": {"aora_state": "dictating", "desc": "动态张嘴说话 + 声波特效"},
    "error": {"aora_state": "confused", "desc": "困惑表情提示"},
}

_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{2,40}$")
_SAFE_DEVICE_SERIAL_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,64}$")
_SAFE_SERVICE_ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9._:/-]+$")
# Device wake handoff: nobody-spoke ceiling (host closes; MiVpm was never stopped).
_DEVICE_HANDOFF_NO_INPUT_SECONDS = 50.0
# 16 kHz mono PCM16. Speech during session.open must survive until the socket accepts it.
_REALTIME_MIC_PREROLL_MAX_BYTES = 16000 * 2 * 4


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class _PersistentOneBotAskGateway:
    """Sync-ask adapter that routes realtime local-agent tasks through the
    runtime's persistent OneBot reverse-WS connection (e.g. the DSH bridge).
    """

    def __init__(self, runtime: "PreviewRuntime") -> None:
        self._runtime = runtime

    async def ask(self, transcript, timeout_seconds: float):  # noqa: ANN001, ANN201
        return self._runtime._ask_persistent_onebot_blocking(transcript, timeout_seconds)


class PreviewRuntime:
    """Thread-safe controller bridging synchronous HTTP handlers with async OneBot/TTS runtime."""

    def __init__(
        self,
        *,
        example_config_path: str | Path = "config/config.example.toml",
        local_config_path: str | Path = "config/config.local.toml",
        secrets_path: str | Path = "config/secrets.local.json",
        plugins_dir: str | Path = "plugins",
        asr_debug_dir: str | Path | None = None,
    ) -> None:
        self.example_config_path = Path(example_config_path)
        self.local_config_path = Path(local_config_path)
        self.secrets_path = Path(secrets_path)
        self.plugins_dir = Path(plugins_dir)
        env_debug = os.environ.get("LX04_ASR_DEBUG_DIR", "").strip()
        self.asr_debug_dir = Path(asr_debug_dir) if asr_debug_dir is not None else Path(env_debug or "asr_debug")

        self._lock = threading.RLock()
        self._turn_lock = threading.Lock()
        self._ws_loop: asyncio.AbstractEventLoop | None = None
        self._ws_thread: threading.Thread | None = None
        self._persistent_reverse_ws: OneBotReverseWSClient | None = None
        self._persistent_reverse_ws_key: tuple[Any, ...] | None = None
        self._logs: deque[dict[str, str]] = deque(maxlen=200)
        self._history: deque[dict[str, Any]] = deque(maxlen=30)
        self._orb_state: OrbDisplayState = OrbDisplayState.IDLE
        self._subtitle: str = ""
        self._caption_user: str = ""
        self._caption_ai: str = ""
        self._last_turn_source: str = ""
        self._last_audio_url: str | None = None
        self._tts_active: bool = False
        self._tts_seq: int = 0
        self._tts_started_at_ms: int = 0
        self._tts_duration_ms: int = 0
        self._keep_orb: bool = False
        self._thinking_text: str = ""
        self._thinking_stage: str = ""
        self._thinking_detail: str = ""
        self._thinking_started_at_ms: int = 0
        # Rich visual expression override (aora-bot animation id); expires at _expression_until_ms.
        self._expression: str = ""
        self._expression_until_ms: int = 0
        # Active desktop-pet one-shot clip push (self-hosted dsh-pet page polls this).
        self._pet_anim_clip: str = ""
        self._pet_anim_seq: int = 0
        self._pet_anim_until_ms: int = 0
        # Auto-rotate within EXPRESSION_GROUPS when no explicit override is set.
        self._expr_rotate_ctx: str = ""
        self._expr_rotate_last: str = ""
        self._expr_rotate_at_ms: int = 0
        self._turn_complete: bool = True
        self._turn_complete_reason: str = ""
        self._turn_cancel_seq: int = 0
        self._last_stop_reason: str = ""
        self._last_stop_at_ms: int = 0
        self._active_turn_loop: asyncio.AbstractEventLoop | None = None
        self._active_turn_task: asyncio.Task[Any] | None = None
        self._active_turn_pipeline: TurnBasedPipeline | None = None
        self._active_turn_tts: Any | None = None
        self._speaker_stop_hook: Callable[[str], Any] | None = None
        self._state_seq: int = 0
        self._spectrum_cache: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
        self._last_connection_check: dict[str, Any] = {
            "ok": None,
            "mode": "",
            "detail": "尚未执行连通测试",
            "checked_at": "",
        }
        self._voices_cache: list[dict[str, str]] | None = None
        self._dsh_pet_last_sig: tuple[Any, ...] | None = None
        self._dsh_pet_last_sync: dict[str, Any] = {
            "ok": None,
            "action": "",
            "work_status": None,
            "task": None,
            "error": "",
        }
        self._dsh_pet_pending: tuple[str, str, str, str] | None = None
        self._dsh_pet_worker_running: bool = False
        self._realtime_session: RealtimeHostSession | None = None
        # PCM that arrives while Doubao/session.start is still connecting.
        # The device is already posting; dropping those frames is the missed utterance.
        self._realtime_mic_arming: bool = False
        self._realtime_mic_preroll: deque[tuple[bytes, int, int, str, bool]] = deque()
        self._realtime_mic_preroll_bytes: int = 0
        self._realtime_tool_call_handler: Callable[[RealtimeToolCall], Any] | None = None
        self._realtime_device_handoff: bool = False
        self._realtime_playback_sink_name: str = ""
        self._realtime_playback_sink: RealtimePlaybackSink | None = None
        self._realtime_speaker_play_hook: Callable[[str, int], None] | None = None
        self._realtime_speaker_stop_hook: Callable[[], None] | None = None
        self._realtime_adb_runner: Callable[..., Any] | None = None
        self._device_telemetry_epoch: int = 0
        self._device_telemetry_prev_orb: str = ""
        self._device_telemetry_prev_mic_frames: int = 0
        self._device_telemetry_prev_mic_bytes: int = 0
        self._device_telemetry_prev_audio_bytes: int = 0
        self._device_telemetry_prev_audio_chunks: int = 0
        self._device_telemetry_prev_user_speech: bool = False
        self._device_telemetry_prev_running: bool | None = None
        self._device_telemetry_prev_ready: bool | None = None
        self._device_telemetry_prev_recording: bool | None = None
        self._device_telemetry_prev_playing: bool | None = None
        self._device_telemetry_prev_listening: bool | None = None
        self._device_telemetry_prev_speaking: bool | None = None
        self._device_telemetry_prev_user_text: str = ""
        self._device_telemetry_prev_assistant_text: str = ""
        self._device_telemetry_prev_error: str = ""
        self._device_telemetry_seen_any: bool = False
        self._host_tl_file_lock = threading.Lock()
        self._host_tl_log_path: Path | None = None
        self._listening_capture_active: bool = False
        self._early_filler_cache: FillerAudioCache | None = None
        self._early_filler_cache_dir: Path | None = None
        self._reply_router: JevReplyRouter | None = None
        self._last_speaker_client_ip: str = ""
        self._phonebox_instant_switch_cache: dict[tuple[str, str], int] = {}
        self._allow_background_device_sync_in_tests: bool = False
        self._realtime_local_agent_executor: RealtimeLocalAgentExecutor | None = None
        self._device_pending_commands: deque[dict[str, Any]] = deque(maxlen=24)
        self._realtime_tool_handler_lock = threading.Lock()

        self.config: AppConfig = self._load_initial_config()
        self._reply_router = JevReplyRouter(self.config.reply_router, secrets_file=self.secrets_path)
        self._refresh_realtime_local_agent_executor()
        self._log("INFO", f"已加载配置（对话模式={self.config.conversation.mode}, OneBot={self.config.onebot.mode}, TTS={self.config.tts.provider}）")

    def _ensure_ws_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._ws_loop is not None and not self._ws_loop.is_closed():
                return self._ws_loop
            loop = asyncio.new_event_loop()
            ready = threading.Event()

            def _runner() -> None:
                asyncio.set_event_loop(loop)
                ready.set()
                loop.run_forever()

            thread = threading.Thread(target=_runner, name="lx04-onebot-ws-loop", daemon=True)
            thread.start()
            ready.wait(timeout=5.0)
            self._ws_loop = loop
            self._ws_thread = thread
            return loop

    def _run_on_ws_loop(self, coro: Any, *, timeout: float | None = None) -> Any:
        loop = self._ensure_ws_loop()
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        return fut.result(timeout=timeout)

    @staticmethod
    def _reverse_ws_key(cfg: AppConfig) -> tuple[Any, ...]:
        ob = cfg.onebot
        return (
            ob.reverse_ws_url or f"ws://{ob.host}:{ob.port}/ws",
            ob.self_id,
            ob.user_id,
            ob.message_type,
            ob.group_id,
            ob.access_token_env,
            ob.heartbeat_interval_seconds,
            ob.auto_reconnect,
        )

    async def _get_persistent_reverse_ws_async(self, cfg: AppConfig) -> OneBotReverseWSClient:
        key = self._reverse_ws_key(cfg)
        if self._persistent_reverse_ws is not None and self._persistent_reverse_ws_key != key:
            old = self._persistent_reverse_ws
            self._persistent_reverse_ws = None
            self._persistent_reverse_ws_key = None
            try:
                await old.stop()
            except Exception:
                pass
        if self._persistent_reverse_ws is None:
            self._persistent_reverse_ws = OneBotReverseWSClient(cfg.onebot)
            self._persistent_reverse_ws_key = key
            self._wire_onebot_proactive_handlers(self._persistent_reverse_ws)
        return self._persistent_reverse_ws

    def _wire_onebot_proactive_handlers(self, gateway: Any) -> None:
        """Attach backend-agnostic proactive push handlers onto a OneBot gateway."""
        if hasattr(gateway, "set_proactive_action_handler"):
            gateway.set_proactive_action_handler(self.handle_onebot_proactive_action)
        if hasattr(gateway, "set_unsolicited_reply_handler"):
            gateway.set_unsolicited_reply_handler(self.handle_onebot_unsolicited_reply)

    async def handle_onebot_unsolicited_reply(self, reply: Any) -> None:
        """Speak unsolicited OneBot send_*_msg text via the proactive channel."""
        text = str(getattr(reply, "text", "") or "").strip()
        if not text:
            return
        source = str(getattr(reply, "source", "") or "onebot_unsolicited").strip() or "onebot_unsolicited"
        try:
            self.proactive_announce(text=text, keep_orb=True, source=source)
        except Exception as exc:  # noqa: BLE001
            self._log("WARN", f"[主动通道] OneBot 未请求回复播报失败：{exc}")

    def handle_onebot_proactive_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """Dispatch lx04_proactive_announce / report (and aliases) from OneBot API frames."""
        from lx04_onebot.onebot.proactive_actions import (
            coerce_optional_bool,
            coerce_optional_int,
            coerce_optional_str,
            is_proactive_report_action,
        )

        body = params if isinstance(params, dict) else {}
        if is_proactive_report_action(action):
            text = (
                coerce_optional_str(body.get("text"))
                or coerce_optional_str(body.get("message"))
                or coerce_optional_str(body.get("result"))
                or ""
            )
            return self.proactive_report(
                text=text,
                clip=coerce_optional_str(body.get("clip")),
                keep_orb=coerce_optional_bool(body.get("keep_orb"))
                if coerce_optional_bool(body.get("keep_orb")) is not None
                else True,
                source=coerce_optional_str(body.get("source")) or "task_done",
                speak_base_url=coerce_optional_str(body.get("speak_base_url")),
                host_origin=coerce_optional_str(body.get("host_origin")),
                agent_url=coerce_optional_str(body.get("agent_url")),
            )

        keep_raw = coerce_optional_bool(body.get("keep_orb"))
        return self.proactive_announce(
            text=coerce_optional_str(body.get("text"))
            or coerce_optional_str(body.get("message"))
            or "",
            audio_url=coerce_optional_str(body.get("audio_url")),
            clip=coerce_optional_str(body.get("clip") or body.get("anim") or body.get("name")),
            expression=coerce_optional_str(body.get("expression")),
            state=coerce_optional_str(body.get("state")),
            keep_orb=keep_raw,
            goto=bool(body["goto"]) if isinstance(body.get("goto"), bool) else True,
            source=coerce_optional_str(body.get("source")) or "onebot_proactive",
            subtitle=coerce_optional_str(body.get("subtitle")),
            user_text=coerce_optional_str(body.get("user_text")),
            hold_ms=coerce_optional_int(body.get("hold_ms")),
            speak_base_url=coerce_optional_str(body.get("speak_base_url")),
            host_origin=coerce_optional_str(body.get("host_origin")),
            agent_url=coerce_optional_str(body.get("agent_url")),
        )

    def _ask_persistent_onebot_blocking(self, transcript, timeout_seconds: float):  # noqa: ANN001, ANN201
        """Run one OneBot ask on the runtime's WS loop, safe from a worker thread."""
        with self._lock:
            cfg = self.config
        limit = float(timeout_seconds)

        async def _ask() -> Any:
            gateway = await self._get_persistent_reverse_ws_async(cfg)
            gateway.set_thinking_callback(None)
            gateway.set_turn_complete_callback(None)
            await gateway.ensure_connected()
            return await gateway.ask(transcript, limit)

        return self._run_on_ws_loop(_ask(), timeout=limit + 5.0)

    def _reset_persistent_reverse_ws(self) -> None:
        with self._lock:
            client = self._persistent_reverse_ws
            loop = self._ws_loop
            self._persistent_reverse_ws = None
            self._persistent_reverse_ws_key = None
        if client is not None and loop is not None and not loop.is_closed():
            try:
                asyncio.run_coroutine_threadsafe(client.stop(), loop).result(timeout=3.0)
            except Exception:
                pass

    def close(self) -> None:
        """Cleanly close any persistent OneBot WS connection and background event loop."""
        self._stop_realtime_host_session_quiet()
        self._reset_persistent_reverse_ws()
        with self._lock:
            loop = self._ws_loop
            thread = self._ws_thread
            self._ws_loop = None
            self._ws_thread = None
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass
            if thread is not None and thread.is_alive():
                thread.join(timeout=2.0)
            try:
                loop.close()
            except Exception:
                pass

    def _load_initial_config(self) -> AppConfig:
        if self.local_config_path.is_file():
            try:
                return load_config(self.local_config_path)
            except ConfigError as exc:
                self._log("WARN", f"本地配置校验失败，回退至示例配置：{exc}")
        if self.example_config_path.is_file():
            return load_config(self.example_config_path)
        return AppConfig()

    def _thinking_label(self) -> str:
        with self._lock:
            raw = self.config.display.thinking_label
        return (raw or "").strip() or "思考中…"

    def _get_early_filler_cache(self) -> FillerAudioCache:
        with self._lock:
            target_dir = Path(self.config.tts.output_dir) / "early_filler"
            if self._early_filler_cache is None or self._early_filler_cache_dir != target_dir:
                self._early_filler_cache = FillerAudioCache(
                    cache_dir=target_dir,
                    volume=self.config.tts.volume,
                    secrets_file=self.secrets_path,
                )
                self._early_filler_cache_dir = target_dir
            return self._early_filler_cache

    def _log(self, level: str, message: str) -> None:
        with self._lock:
            self._logs.append({"time": _now_iso(), "level": level, "message": message})

    def get_logs(self) -> list[dict[str, str]]:
        with self._lock:
            return list(self._logs)

    def get_voices(self) -> list[dict[str, str]]:
        with self._lock:
            if self._voices_cache is None:
                voices = [{"name": "default", "culture": "auto", "gender": "Auto"}]
                voices.extend(list_system_voices())
                self._voices_cache = voices
            return list(self._voices_cache)

    def list_expression_packs(self) -> list[dict[str, Any]]:
        packs: dict[str, dict[str, Any]] = {
            k: dict(v) for k, v in BUILTIN_EXPRESSION_PACKS.items()
        }
        pack_dir = Path(self.config.display.expression_pack_dir)
        if pack_dir.is_dir():
            for fp in sorted(pack_dir.glob("*.json")):
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and isinstance(data.get("id"), str):
                        packs[data["id"]] = data
                except (OSError, json.JSONDecodeError):
                    continue
        return list(packs.values())

    def import_expression_pack(self, pack_data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(pack_data, dict):
            raise ValueError("表情包必须为 JSON 对象。")
        pack_id = str(pack_data.get("id", "")).strip()
        if not _SAFE_ID_RE.match(pack_id):
            raise ValueError("表情包 id 须为 2-40 位字母、数字、下划线或连字符。")
        name = str(pack_data.get("name", pack_id)).strip() or pack_id
        style_id = str(pack_data.get("style_id", "vector")).strip() or "vector"
        if style_id not in AORA_STYLE_VARIANTS:
            style_id = "vector"
        normalized = {
            "id": pack_id,
            "name": name,
            "engine": "aora-bot",
            "author": str(pack_data.get("author", "custom")),
            "version": str(pack_data.get("version", "1.0.0")),
            "character": str(pack_data.get("character", "dot")).strip() or "dot",
            "style_id": style_id,
            "variant": str(pack_data.get("variant", "solid")).strip() or "solid",
            "color": str(pack_data.get("color", "")).strip(),
            "face": str(pack_data.get("face", "")).strip(),
            "background": str(pack_data.get("background", "#070b14")),
            "glow": str(pack_data.get("glow", "#22d3ee")),
            "accent_listening": str(pack_data.get("accent_listening", "#34d399")),
            "accent_thinking": str(pack_data.get("accent_thinking", "#a78bfa")),
            "accent_speaking": str(pack_data.get("accent_speaking", "#fbbf24")),
        }
        pack_dir = Path(self.config.display.expression_pack_dir)
        pack_dir.mkdir(parents=True, exist_ok=True)
        # Suffix with .local.json so custom imported packs stay local and gitignored
        out_file = pack_dir / f"{pack_id}.local.json"
        out_file.write_text(json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self._log("INFO", f"已导入自定义 Aora 角色预设：{name} ({pack_id})")
        return normalized

    def get_basic_settings_payload(self) -> dict[str, Any]:
        with self._lock:
            return {
                "version": __version__,
                "config_source": (
                    str(self.local_config_path)
                    if self.local_config_path.is_file()
                    else str(self.example_config_path)
                ),
                "settings": config_to_basic_settings_dict(
                    self.config,
                    secrets_file=self.secrets_path,
                ),
                "web": {
                    "host": self.config.web.host,
                    "port": self.config.web.port,
                    "phonebox_reserved_port": PHONEBOX_RESERVED_PORT,
                    "port_conflict": self.config.web.port == PHONEBOX_RESERVED_PORT,
                },
                "phonebox": asdict(self.config.phonebox),
                "early_feedback": {
                    "enabled": bool(self.config.early_feedback.enabled),
                    "speak_filler": bool(self.config.early_feedback.speak_filler),
                    "filler_phrases": list(self.config.early_feedback.filler_phrases),
                    "min_expected_wait_ms": int(self.config.early_feedback.min_expected_wait_ms),
                    "realtime_speak_filler": bool(self.config.early_feedback.realtime_speak_filler),
                },
                "reply_router": self._reply_router_settings_dict(check_key_when_disabled=True),
                "proxy": {"enabled": bool(configured_proxy(self.secrets_path))},
                "connection_status": dict(self._last_connection_check),
                "voices": self.get_voices(),
                "expression_packs": self.list_expression_packs(),
                "aora_catalog": {
                    "engine": "@aora-bot/element@0.3.0",
                    "license": "MIT",
                    "upstream": "https://github.com/sam70361/aora-bot",
                    "characters": AORA_CHARACTER_CATALOG,
                    "styles": AORA_STYLE_VARIANTS,
                    "colors": AORA_COLOR_OPTIONS,
                    "faces": AORA_FACE_OPTIONS,
                    "state_mapping": AORA_STATE_MAPPING,
                },
            }

    def verify_pin(self, provided_pin: str | None) -> bool:
        if not self.config.maintenance.settings_pin_enabled:
            return True
        expected = self.config.maintenance.resolve_settings_pin(secrets_file=self.secrets_path)
        if not expected:
            return True
        return (provided_pin or "").strip() == expected

    def update_basic_settings(self, payload: dict[str, Any], *, provided_pin: str | None = None) -> dict[str, Any]:
        with self._lock:
            if not self.verify_pin(provided_pin):
                raise PermissionError("设置页保护已开启，请输入正确的本地 PIN 码。")

            cfg = self.config
            proxy_in = payload.get("proxy", {})
            if not isinstance(proxy_in, dict):
                raise ConfigError("代理设置格式无效。")
            previous_proxy = configured_proxy(self.secrets_path)
            new_proxy = previous_proxy
            if proxy_in.get("clear") is True:
                new_proxy = None
            elif "http_url" in proxy_in:
                new_proxy = validate_proxy_url(proxy_in["http_url"]) or previous_proxy
            proxy_changed = new_proxy != previous_proxy
            conv = payload.get("conversation", {})
            axes_in = payload.get("axes", {})
            if not isinstance(axes_in, dict):
                axes_in = {}
            rt = payload.get("realtime", {})
            conn = payload.get("connection", {})
            wake = payload.get("wake", {})
            play = payload.get("playback", {})
            disp = payload.get("display", {})
            maint = payload.get("maintenance", {})
            proactive_in = payload.get("proactive", {})
            if not isinstance(proactive_in, dict):
                proactive_in = {}

            # Prefer explicit four-axis payload; fall back to legacy conversation.mode.
            if axes_in:
                dialogue = str(axes_in.get("dialogue", "turn")).strip().lower() or "turn"
                backend = str(axes_in.get("backend", "onebot")).strip().lower() or "onebot"
                new_conv_mode = legacy_mode_from_axes(dialogue, backend)
                new_wake_source = str(
                    axes_in.get("wake", wake.get("wake_source", cfg.pipeline.wake_source))
                ).strip().lower() or cfg.pipeline.wake_source
                new_proactive_mode = str(
                    axes_in.get("proactive", proactive_in.get("mode", cfg.proactive.mode))
                ).strip().lower() or cfg.proactive.mode
            else:
                new_conv_mode = normalize_conversation_mode(str(conv.get("mode", cfg.conversation.mode)))
                raw_wake_source = wake.get("wake_source", conv.get("wake_source", cfg.pipeline.wake_source))
                new_wake_source = str(raw_wake_source).strip().lower() or cfg.pipeline.wake_source
                new_proactive_mode = str(
                    proactive_in.get("mode", cfg.proactive.mode)
                ).strip().lower() or cfg.proactive.mode
            # Keep matrix valid when switching to stock_xiaoai without explicitly passing wake_source.
            if new_conv_mode == "stock_xiaoai" and "wake_source" not in wake and "wake_source" not in conv and "wake" not in axes_in:
                new_wake_source = "native_xiaoai"
            pb_in = payload.get("phonebox", {})
            if not isinstance(pb_in, dict):
                pb_in = {}
            new_phonebox = replace(
                cfg.phonebox,
                enabled=bool(pb_in.get("enabled", cfg.phonebox.enabled)),
                agent_url=str(pb_in.get("agent_url", cfg.phonebox.agent_url)).strip().rstrip("/")
                or cfg.phonebox.agent_url,
                orb_page_id=str(pb_in.get("orb_page_id", cfg.phonebox.orb_page_id)).strip()
                or cfg.phonebox.orb_page_id,
                orb_page_title=str(pb_in.get("orb_page_title", cfg.phonebox.orb_page_title)).strip()
                or cfg.phonebox.orb_page_title,
                orb_page_icon=str(pb_in.get("orb_page_icon", cfg.phonebox.orb_page_icon)).strip()
                or cfg.phonebox.orb_page_icon,
                home_page=str(pb_in.get("home_page", cfg.phonebox.home_page)).strip()
                or cfg.phonebox.home_page,
                idle_return_seconds=int(pb_in.get("idle_return_seconds", cfg.phonebox.idle_return_seconds)),
                public_base_url=str(pb_in.get("public_base_url", cfg.phonebox.public_base_url)).strip().rstrip("/"),
                dsh_pet_page_id=str(pb_in.get("dsh_pet_page_id", cfg.phonebox.dsh_pet_page_id)).strip()
                or cfg.phonebox.dsh_pet_page_id,
                dsh_pet_page_title=str(pb_in.get("dsh_pet_page_title", cfg.phonebox.dsh_pet_page_title)).strip()
                or cfg.phonebox.dsh_pet_page_title,
                dsh_pet_page_icon=str(pb_in.get("dsh_pet_page_icon", cfg.phonebox.dsh_pet_page_icon)).strip()
                or cfg.phonebox.dsh_pet_page_icon,
                dsh_pet_character=(
                    normalize_pet_character(str(pb_in["dsh_pet_character"]))
                    if "dsh_pet_character" in pb_in
                    else cfg.phonebox.dsh_pet_character
                ),
                dsh_pet_bridge_enabled=bool(
                    pb_in.get("dsh_pet_bridge_enabled", cfg.phonebox.dsh_pet_bridge_enabled)
                ),
                dsh_pet_upstream_url=(
                    str(pb_in["dsh_pet_upstream_url"]).strip().rstrip("/")
                    if "dsh_pet_upstream_url" in pb_in
                    else cfg.phonebox.dsh_pet_upstream_url
                ),
                dsh_pet_pet_id=str(pb_in.get("dsh_pet_pet_id", cfg.phonebox.dsh_pet_pet_id)).strip()
                or cfg.phonebox.dsh_pet_pet_id,
                dsh_pet_sync_work_status=bool(
                    pb_in.get("dsh_pet_sync_work_status", cfg.phonebox.dsh_pet_sync_work_status)
                ),
                desktop_bg_type=str(
                    pb_in.get("desktop_bg_type", cfg.phonebox.desktop_bg_type)
                ).strip().lower()
                or cfg.phonebox.desktop_bg_type,
                desktop_bg_color=str(
                    pb_in.get("desktop_bg_color", cfg.phonebox.desktop_bg_color)
                ).strip()
                or cfg.phonebox.desktop_bg_color,
                desktop_bg_gradient=str(
                    pb_in.get("desktop_bg_gradient", cfg.phonebox.desktop_bg_gradient)
                ).strip()
                or cfg.phonebox.desktop_bg_gradient,
                desktop_bg_image_url=(
                    str(pb_in["desktop_bg_image_url"]).strip()
                    if "desktop_bg_image_url" in pb_in
                    else cfg.phonebox.desktop_bg_image_url
                ),
            )
            new_wake_word = (
                "小爱同学"
                if new_wake_source == "native_xiaoai"
                else (str(wake.get("wake_word", cfg.pipeline.wake_word)).strip() or cfg.pipeline.wake_word)
            )
            ef_in = payload.get("early_feedback", {})
            if not isinstance(ef_in, dict):
                ef_in = {}
            raw_ef_phrases = ef_in.get("filler_phrases")
            if isinstance(raw_ef_phrases, list) and all(isinstance(p, str) for p in raw_ef_phrases):
                new_ef_phrases = tuple(p.strip() for p in raw_ef_phrases if p.strip())
            else:
                new_ef_phrases = cfg.early_feedback.filler_phrases
            new_early_feedback = replace(
                cfg.early_feedback,
                enabled=bool(ef_in.get("enabled", cfg.early_feedback.enabled)),
                speak_filler=bool(ef_in.get("speak_filler", cfg.early_feedback.speak_filler)),
                filler_phrases=new_ef_phrases,
                min_expected_wait_ms=int(
                    ef_in.get("min_expected_wait_ms", cfg.early_feedback.min_expected_wait_ms)
                ),
                realtime_speak_filler=bool(
                    ef_in.get("realtime_speak_filler", cfg.early_feedback.realtime_speak_filler)
                ),
            )
            rla_in = payload.get("realtime_local_agent", {})
            if not isinstance(rla_in, dict):
                rla_in = {}
            raw_rla_mode = rla_in.get("mode", cfg.realtime_local_agent.mode)
            new_rla_mode = str(raw_rla_mode).strip().lower() or cfg.realtime_local_agent.mode
            if new_rla_mode not in SUPPORTED_REALTIME_LOCAL_AGENT_MODES:
                raise ConfigError(
                    f"Unknown realtime_local_agent.mode: {raw_rla_mode!r} "
                    f"(supported: {', '.join(SUPPORTED_REALTIME_LOCAL_AGENT_MODES)})."
                )
            new_realtime_local_agent = replace(
                cfg.realtime_local_agent,
                enabled=bool(rla_in.get("enabled", cfg.realtime_local_agent.enabled)),
                mode=new_rla_mode,
                declare_tools=bool(
                    rla_in.get("declare_tools", cfg.realtime_local_agent.declare_tools)
                ),
            )

            rr_in = payload.get("reply_router", {})
            if not isinstance(rr_in, dict):
                rr_in = {}
            new_reply_router = replace(
                cfg.reply_router,
                enabled=bool(rr_in.get("enabled", cfg.reply_router.enabled)),
                provider=str(rr_in.get("provider", cfg.reply_router.provider)).strip().lower()
                or cfg.reply_router.provider,
                endpoint_url=str(rr_in.get("endpoint_url", cfg.reply_router.endpoint_url)).strip()
                or cfg.reply_router.endpoint_url,
                model=str(rr_in.get("model", cfg.reply_router.model)).strip()
                or cfg.reply_router.model,
                timeout_ms=int(rr_in.get("timeout_ms", cfg.reply_router.timeout_ms)),
                min_confidence=float(rr_in.get("min_confidence", cfg.reply_router.min_confidence)),
            )
            raw_backend_type = str(conn.get("backend_type", cfg.onebot.backend_type)).strip().lower()
            if "mode" in conn and str(conn.get("mode") or "").strip():
                new_onebot_mode = str(conn.get("mode")).strip()
            elif "backend_type" in conn and raw_backend_type:
                if raw_backend_type == "local_echo":
                    new_onebot_mode = "local_echo_ws"
                elif raw_backend_type == "offline_mock":
                    new_onebot_mode = "mock"
                elif raw_backend_type in {"astrbot", "dsh", "grok_bot", "hermes"}:
                    new_onebot_mode = "reverse_ws"
                else:
                    new_onebot_mode = cfg.onebot.mode
            else:
                new_onebot_mode = cfg.onebot.mode

            old_provider = cfg.realtime.provider.strip().lower()
            new_provider = str(rt.get("provider", old_provider)).strip().lower()
            # Keep provider-specific connection settings separate across a Google switch.
            crosses_google = old_provider != new_provider and "gemini_live" in {old_provider, new_provider}
            standby = cfg.realtime.standby_connection
            rt_defaults = cfg.realtime.connection_profile()
            if crosses_google:
                rt_defaults = (
                    standby if standby is not None and standby.provider == new_provider
                    else RealtimeConnectionProfile(provider=new_provider, endpoint_url="")
                )
                standby = cfg.realtime.connection_profile()
            new_cfg = AppConfig(
                device=replace(
                    cfg.device,
                    device_name=str(maint.get("device_name", cfg.device.device_name)).strip() or cfg.device.device_name,
                ),
                conversation=replace(
                    cfg.conversation,
                    mode=new_conv_mode,
                    disable_mijia_in_stock_mode=False,  # Guardrail: never disable Mi Home in stock mode
                ),
                realtime=replace(
                    cfg.realtime,
                    provider=new_provider,
                    endpoint_url=str(rt.get("endpoint_url", rt_defaults.endpoint_url)).strip(),
                    model=str(rt.get("model", rt_defaults.model)).strip(),
                    voice=str(rt.get("voice", rt_defaults.voice)).strip() or "default",
                    api_key_env=rt_defaults.api_key_env,
                    standby_connection=standby,
                    system_prompt=(
                        str(rt["system_prompt"]).strip()
                        if "system_prompt" in rt and rt["system_prompt"] is not None
                        else cfg.realtime.system_prompt
                    ),
                    handoff_after_xiaoai_wake=bool(
                        rt.get("handoff_after_xiaoai_wake", cfg.realtime.handoff_after_xiaoai_wake)
                    ),
                    auto_reconnect=bool(rt.get("auto_reconnect", cfg.realtime.auto_reconnect)),
                ),
                pipeline=replace(
                    cfg.pipeline,
                    wake_source=new_wake_source,
                    wake_word=new_wake_word,
                    takeover_on_arbitration_won=bool(
                        wake.get("takeover_on_arbitration_won", cfg.pipeline.takeover_on_arbitration_won)
                    ),
                    wake_trigger_policy=(
                        str(wake.get("wake_trigger_policy", cfg.pipeline.wake_trigger_policy)).strip().lower()
                        or cfg.pipeline.wake_trigger_policy
                    ),
                    asr_timeout_seconds=float(
                        wake.get("asr_timeout_seconds", cfg.pipeline.asr_timeout_seconds)
                    ),
                    allow_barge_in_on_new_wake=bool(
                        play.get("allow_barge_in_on_new_wake", cfg.pipeline.allow_barge_in_on_new_wake)
                    ),
                ),
                onebot=replace(
                    cfg.onebot,
                    mode=new_onebot_mode,
                    backend_type=raw_backend_type,
                    host=str(conn.get("host", cfg.onebot.host)).strip() or "127.0.0.1",
                    port=int(conn.get("port", cfg.onebot.port)),
                    reverse_ws_url=str(conn.get("reverse_ws_url", cfg.onebot.reverse_ws_url)).strip(),
                    forward_ws_host=str(conn.get("forward_ws_host", cfg.onebot.forward_ws_host)).strip() or "127.0.0.1",
                    forward_ws_port=int(conn.get("forward_ws_port", cfg.onebot.forward_ws_port)),
                    self_id=int(conn.get("self_id", cfg.onebot.self_id)),
                    user_id=int(conn.get("user_id", cfg.onebot.user_id)),
                    user_nickname=str(conn.get("user_nickname", cfg.onebot.user_nickname)).strip() or "LX04用户",
                    message_type=str(conn.get("message_type", cfg.onebot.message_type)),
                    group_id=int(conn.get("group_id", cfg.onebot.group_id)),
                    auto_reconnect=bool(conn.get("auto_reconnect", cfg.onebot.auto_reconnect)),
                    reconnect_interval_seconds=float(
                        conn.get("reconnect_interval_seconds", cfg.onebot.reconnect_interval_seconds)
                    ),
                ),
                tts=replace(
                    cfg.tts,
                    audio_source=str(play.get("audio_source", cfg.tts.audio_source)),
                    provider=str(play.get("provider", cfg.tts.provider)),
                    voice=str(play.get("voice", cfg.tts.voice)).strip() or "default",
                    rate=float(play.get("rate", cfg.tts.rate)),
                    volume=int(play.get("volume", cfg.tts.volume)),
                    play_audio=bool(play.get("play_audio", cfg.tts.play_audio)),
                    mimo_voice=str(play.get("mimo_voice", cfg.tts.mimo_voice)).strip() or cfg.tts.mimo_voice,
                ),
                display=replace(
                    cfg.display,
                    theme=str(disp.get("theme", cfg.display.theme)).strip() or "dot-classic",
                    aora_character=str(
                        disp.get("aora_character", cfg.display.aora_character)
                    ).strip() or "dot",
                    aora_style=str(
                        disp.get("aora_style", cfg.display.aora_style)
                    ).strip() or "vector",
                    aora_variant=str(
                        disp.get("aora_variant", cfg.display.aora_variant)
                    ).strip() or "solid",
                    aora_color=str(disp.get("aora_color", cfg.display.aora_color)).strip(),
                    aora_face=str(disp.get("aora_face", cfg.display.aora_face)).strip(),
                    show_subtitles=bool(disp.get("show_subtitles", cfg.display.show_subtitles)),
                    subtitle_font_size=int(disp.get("subtitle_font_size", cfg.display.subtitle_font_size)),
                    subtitle_text_color=str(
                        disp.get("subtitle_text_color", cfg.display.subtitle_text_color)
                    ).strip(),
                    subtitle_font_family=str(
                        disp.get("subtitle_font_family", cfg.display.subtitle_font_family)
                    ).strip(),
                    idle_mode=str(disp.get("idle_mode", cfg.display.idle_mode)),
                    brightness=int(disp.get("brightness", cfg.display.brightness)),
                    auto_screen_off_seconds=int(
                        disp.get("auto_screen_off_seconds", cfg.display.auto_screen_off_seconds)
                    ),
                    idle_label=str(disp.get("idle_label", cfg.display.idle_label)),
                    listening_label=str(disp.get("listening_label", cfg.display.listening_label)),
                    thinking_label=str(disp.get("thinking_label", cfg.display.thinking_label)),
                    speaking_label=str(disp.get("speaking_label", cfg.display.speaking_label)),
                ),
                early_feedback=new_early_feedback,
                reply_router=new_reply_router,
                maintenance=replace(
                    cfg.maintenance,
                    settings_pin_enabled=bool(
                        maint.get("settings_pin_enabled", cfg.maintenance.settings_pin_enabled)
                    ),
                    log_level=str(maint.get("log_level", cfg.maintenance.log_level)),
                ),
                web=cfg.web,
                phonebox=new_phonebox,
                proactive=ProactiveConfig(
                    mode=new_proactive_mode,
                    speak_base_url_hint=str(
                        proactive_in.get(
                            "speak_base_url_hint", cfg.proactive.speak_base_url_hint
                        )
                    ),
                ),
                daily_management_bridge=cfg.daily_management_bridge,
                realtime_local_agent=new_realtime_local_agent,
            )
            validate_config(new_cfg)
            save_config_toml(new_cfg, self.local_config_path)

            # Persist any explicitly supplied local secrets into gitignored secrets.local.json
            secret_updates: dict[str, str | None] = {}
            if proxy_changed:
                secret_updates[PROXY_SECRET_KEY] = new_proxy or ""
            if isinstance(conn.get("access_token"), str) and conn["access_token"].strip():
                secret_updates["onebot_access_token"] = conn["access_token"]
            if conn.get("clear_access_token") is True:
                secret_updates["onebot_access_token"] = ""
            rt_secret_key = "gemini_live_api_key" if new_provider == "gemini_live" else "realtime_api_key"
            if isinstance(rt.get("api_key"), str) and rt["api_key"].strip():
                secret_updates[rt_secret_key] = rt["api_key"]
            if rt.get("clear_api_key") is True:
                secret_updates[rt_secret_key] = ""
            if isinstance(play.get("mimo_api_key"), str) and play["mimo_api_key"].strip():
                secret_updates["MIMO_API_KEY"] = play["mimo_api_key"]
            secrets_in = payload.get("secrets", {})
            if isinstance(secrets_in, dict):
                if isinstance(secrets_in.get("mimo_api_key"), str) and secrets_in["mimo_api_key"].strip():
                    secret_updates["MIMO_API_KEY"] = secrets_in["mimo_api_key"]
                if isinstance(secrets_in.get("realtime_api_key"), str) and secrets_in["realtime_api_key"].strip():
                    secret_updates[rt_secret_key] = secrets_in["realtime_api_key"]
            if isinstance(maint.get("settings_pin"), str) and maint["settings_pin"].strip():
                secret_updates["settings_pin"] = maint["settings_pin"]
            if maint.get("clear_settings_pin") is True:
                secret_updates["settings_pin"] = ""
            if isinstance(rr_in.get("api_key"), str) and rr_in["api_key"].strip():
                secret_updates["jev_api_key"] = rr_in["api_key"]
            if rr_in.get("clear_api_key") is True:
                secret_updates["jev_api_key"] = ""
            if secret_updates:
                save_local_secrets(secret_updates, secrets_file=self.secrets_path)

            self.config = new_cfg
            if self._reply_router is not None:
                self._reply_router.update_config(new_cfg.reply_router)
            if (
                new_cfg.realtime_local_agent != cfg.realtime_local_agent
                or new_cfg.onebot != cfg.onebot
            ):
                self._refresh_realtime_local_agent_executor()
            if (
                new_cfg.conversation.mode != ConversationMode.REALTIME_VOICE.value
                or new_cfg.realtime != cfg.realtime
                or proxy_changed
            ):
                self._stop_realtime_host_session_quiet()
            self._reset_persistent_reverse_ws()
            self._log(
                "INFO",
                f"基础设置已保存至 {self.local_config_path}（唤醒={new_cfg.pipeline.wake_source}, 派生模式={new_cfg.conversation.mode}, 触发策略={new_cfg.pipeline.wake_trigger_policy}, 主动={new_cfg.proactive.mode}, OneBot={new_cfg.onebot.mode}, TTS={new_cfg.tts.provider}）",
            )
            self._schedule_device_config_sync("settings_updated")
            return self.get_basic_settings_payload()

    def reset_basic_settings(self, *, provided_pin: str | None = None) -> dict[str, Any]:
        with self._lock:
            if not self.verify_pin(provided_pin):
                raise PermissionError("设置页保护已开启，请输入正确的本地 PIN 码。")
            default_cfg = (
                load_config(self.example_config_path)
                if self.example_config_path.is_file()
                else AppConfig()
            )
            save_config_toml(default_cfg, self.local_config_path)
            if configured_proxy(self.secrets_path):
                save_local_secrets({PROXY_SECRET_KEY: ""}, secrets_file=self.secrets_path)
            self.config = default_cfg
            self._stop_realtime_host_session_quiet()
            self._reset_persistent_reverse_ws()
            self._log("WARN", "已将基础设置恢复为默认模板值（未改动仓库示例文件）")
            self._schedule_device_config_sync("settings_reset")
            return self.get_basic_settings_payload()

    def test_connection(self) -> dict[str, Any]:
        cfg = self.config
        if cfg.conversation.mode == "stock_xiaoai":
            result = {
                "ok": True,
                "mode": "stock_xiaoai",
                "detail": "当前为「官方原版小爱」模式，无需连接外部 OneBot；米家控制保持启用。",
                "checked_at": _now_iso(),
            }
        elif cfg.conversation.mode == "realtime_voice":
            rt = create_realtime_backend(cfg.realtime, secrets_file=self.secrets_path)
            info = asyncio.run(rt.describe())
            if info.implemented:
                result = {
                    "ok": (info.has_api_key and bool(info.endpoint_url)) if info.provider == "gemini_live" else True,
                    "mode": "realtime_voice",
                    "provider": info.provider,
                    "endpoint": info.endpoint_url,
                    "has_api_key": info.has_api_key,
                    "implemented": True,
                    "detail": (
                        f"{info.detail} 此检查只读取本机配置，未连接 Google。"
                        if info.provider == "gemini_live" else info.detail
                    ),
                    "checked_at": _now_iso(),
                }
            else:
                result = {
                    "ok": False,
                    "mode": "realtime_voice",
                    "provider": info.provider,
                    "endpoint": info.endpoint_url,
                    "has_api_key": info.has_api_key,
                    "implemented": False,
                    "detail": (
                        f"实时语音后端 ({info.provider}) 配置已就绪，但云厂商实流适配仍为占位。"
                        "PC 可先将 realtime.provider 设为 local_loopback 做文字回环联调。"
                        f"（对话不走 OneBot；密钥配置状态：{'已配置' if info.has_api_key else '未配置'}）"
                    ),
                    "checked_at": _now_iso(),
                }
        elif cfg.onebot.mode == "reverse_ws":
            url = cfg.onebot.reverse_ws_url or f"ws://{cfg.onebot.host}:{cfg.onebot.port}/ws"

            async def _check_persistent() -> dict[str, Any]:
                client = await self._get_persistent_reverse_ws_async(cfg)
                try:
                    await asyncio.wait_for(client.ensure_connected(), timeout=5.0)
                    return {
                        "ok": True,
                        "mode": "reverse_ws",
                        "endpoint": url,
                        "connect_count": client.connect_count,
                        "detail": f"已建立并复用单一 OneBot v11 反向 WebSocket 长连接：{url}",
                    }
                except Exception as exc:
                    detail = str(exc) or exc.__class__.__name__
                    return {
                        "ok": False,
                        "mode": "reverse_ws",
                        "endpoint": url,
                        "detail": f"无法连接反向 WebSocket ({url})：{detail}",
                    }

            res = self._run_on_ws_loop(_check_persistent())
            result = {**res, "checked_at": _now_iso()}
        else:
            res = asyncio.run(test_onebot_connectivity(cfg.onebot))
            result = {**res, "checked_at": _now_iso()}

        with self._lock:
            self._last_connection_check = result
        self._log("INFO" if result["ok"] else "WARN", f"连通测试：{result['detail']}")
        return result

    def set_preview_orb_state(
        self,
        state_name: str,
        subtitle: str | None = None,
        *,
        user_text: str | None = None,
        clear_captions: bool = False,
        turn_source: str | None = None,
        audio_url: str | None = None,
        tts_started_at_ms: int | None = None,
        tts_duration_ms: int | None = None,
        tts_done: bool = False,
        keep_orb: bool | None = None,
        thinking_text: str | None = None,
        thinking_append: bool = False,
        thinking_stage: str | None = None,
        thinking_detail: str | None = None,
        thinking_started_at_ms: int | None = None,
    ) -> dict[str, Any]:
        state = OrbDisplayState(state_name)
        now_ms = int(time.time() * 1000)
        clean_subtitle = markdown_to_speaker_plain(subtitle) if subtitle is not None else None
        clean_user_text = markdown_to_speaker_plain(user_text) if user_text is not None else None
        clean_thinking_text = markdown_to_speaker_plain(thinking_text) if thinking_text is not None else None
        clean_thinking_detail = markdown_to_speaker_plain(thinking_detail) if thinking_detail is not None else None
        with self._lock:
            prev_state = self._orb_state
            self._orb_state = state
            self._state_seq += 1
            if clear_captions:
                self._caption_user = ""
                self._caption_ai = ""
                self._subtitle = ""
                self._last_turn_source = ""
                self._thinking_text = ""
                self._thinking_stage = ""
                self._thinking_detail = ""
                self._thinking_started_at_ms = 0
            if state == OrbDisplayState.LISTENING and clean_user_text is None:
                # Fresh listening session must never show stale user_text from earlier turns.
                self._caption_user = ""
                if turn_source is None:
                    self._last_turn_source = ""
            if state == OrbDisplayState.IDLE and clean_subtitle == "" and clean_user_text is None:
                self._caption_user = ""
                if turn_source is None:
                    self._last_turn_source = ""
            user_changed = clean_user_text is not None and clean_user_text != self._caption_user
            if clean_user_text is not None:
                self._caption_user = clean_user_text
            if clean_subtitle is not None:
                self._subtitle = clean_subtitle
                # Waiting/thinking: subtitle may be status text; never mirror user ASR onto AI line.
                if state == OrbDisplayState.THINKING:
                    self._caption_ai = ""
                    if clean_thinking_detail is None:
                        cleaned_sub = clean_subtitle.strip()
                        if cleaned_sub and (clean_user_text is None or cleaned_sub != clean_user_text.strip()):
                            self._thinking_detail = cleaned_sub
                else:
                    self._caption_ai = clean_subtitle
            if turn_source is not None:
                self._last_turn_source = turn_source
            if isinstance(audio_url, str) and audio_url.strip():
                self._last_audio_url = audio_url.strip()

            if state == OrbDisplayState.THINKING:
                if thinking_started_at_ms is not None and thinking_started_at_ms > 0:
                    self._thinking_started_at_ms = int(thinking_started_at_ms)
                elif prev_state != OrbDisplayState.THINKING or self._thinking_started_at_ms <= 0:
                    self._thinking_started_at_ms = now_ms
                if (prev_state != OrbDisplayState.THINKING or user_changed) and clean_thinking_text is None:
                    self._thinking_text = ""
                if clean_thinking_text is not None:
                    if thinking_append and self._thinking_text:
                        sep = "\n" if (not self._thinking_text.endswith("\n") and not clean_thinking_text.startswith("\n")) else ""
                        merged = self._thinking_text + sep + clean_thinking_text
                        self._thinking_text = merged[-2400:]
                    else:
                        self._thinking_text = clean_thinking_text[-2400:]
                if thinking_stage is not None:
                    self._thinking_stage = thinking_stage.strip()
                elif not self._thinking_stage:
                    self._thinking_stage = "thinking_stream" if self._thinking_text else "waiting_agent"
                if clean_thinking_detail is not None:
                    self._thinking_detail = clean_thinking_detail.strip()
                elif not self._thinking_detail:
                    self._thinking_detail = self._thinking_label()
            else:
                self._thinking_text = ""
                self._thinking_stage = ""
                self._thinking_detail = ""
                self._thinking_started_at_ms = 0

            if state == OrbDisplayState.SPEAKING and not tts_done:
                self._tts_active = True
                if tts_started_at_ms is not None and tts_started_at_ms > 0:
                    self._tts_started_at_ms = int(tts_started_at_ms)
                    self._tts_seq += 1
                elif prev_state != OrbDisplayState.SPEAKING or (isinstance(audio_url, str) and audio_url.strip()):
                    self._tts_started_at_ms = now_ms
                    self._tts_seq += 1
                if tts_duration_ms is not None and tts_duration_ms >= 0:
                    self._tts_duration_ms = int(tts_duration_ms)
                elif self._last_audio_url:
                    spec = self._spectrum_for_audio_url_locked(self._last_audio_url)
                    if spec:
                        self._tts_duration_ms = int(spec.get("duration_ms") or 0)
            else:
                self._tts_active = False
                if tts_done or state in (OrbDisplayState.IDLE, OrbDisplayState.LISTENING, OrbDisplayState.THINKING):
                    self._tts_started_at_ms = 0
            if keep_orb is not None:
                self._keep_orb = bool(keep_orb)
            elif tts_done:
                self._keep_orb = False
            sync_sub = self._subtitle
            sync_stage = self._thinking_stage
            sync_detail = self._thinking_detail
        self._schedule_dsh_pet_state_sync(
            state.value,
            subtitle=sync_sub,
            thinking_stage=sync_stage,
            thinking_detail=sync_detail,
        )
        return self.get_orb_snapshot()

    def push_thinking_update(
        self,
        text: str = "",
        *,
        append: bool = True,
        stage: str = "",
        detail: str = "",
        started_at_ms: int | None = None,
    ) -> dict[str, Any]:
        """Stream live model/backend thinking content or stage progress onto the waiting orb."""
        now_ms = int(time.time() * 1000)
        cleaned = markdown_to_speaker_plain(text)
        clean_detail = markdown_to_speaker_plain(detail)
        with self._lock:
            if self._orb_state == OrbDisplayState.SPEAKING:
                # Never overwrite active TTS speaking screen with late thinking frames.
                return self.get_orb_snapshot()
            prev = self._orb_state
            self._orb_state = OrbDisplayState.THINKING
            self._state_seq += 1
            self._caption_ai = ""
            if started_at_ms is not None and started_at_ms > 0:
                self._thinking_started_at_ms = int(started_at_ms)
            elif prev != OrbDisplayState.THINKING or self._thinking_started_at_ms <= 0:
                self._thinking_started_at_ms = now_ms
            if cleaned:
                if append and self._thinking_text:
                    sep = "\n" if not self._thinking_text.endswith("\n") else ""
                    self._thinking_text = (self._thinking_text + sep + cleaned)[-2400:]
                else:
                    self._thinking_text = cleaned[-2400:]
            if stage.strip():
                self._thinking_stage = stage.strip()
            elif cleaned:
                self._thinking_stage = "thinking_stream"
            elif not self._thinking_stage:
                self._thinking_stage = "waiting_agent"
            if clean_detail:
                self._thinking_detail = clean_detail
                self._subtitle = clean_detail
            elif not self._thinking_detail:
                default_think = self._thinking_label()
                self._thinking_detail = default_think
                self._subtitle = default_think
            sync_sub = self._subtitle
            sync_stage = self._thinking_stage
            sync_detail = self._thinking_detail
        self._schedule_dsh_pet_state_sync(
            OrbDisplayState.THINKING.value,
            subtitle=sync_sub,
            thinking_stage=sync_stage,
            thinking_detail=sync_detail,
        )
        return self.get_orb_snapshot()

    def mark_turn_complete(self, *, reason: str = "agent_done") -> dict[str, Any]:
        """Record an explicit backend agent turn-complete signal."""
        with self._lock:
            self._turn_complete = True
            self._turn_complete_reason = (reason or "agent_done").strip() or "agent_done"
            self._state_seq += 1
        self._log("INFO", f"Agent 本轮结束信号（reason={self._turn_complete_reason}）")
        return self.get_orb_snapshot()

    def set_speaker_stop_hook(self, hook: Callable[[str], Any] | None) -> None:
        """Register an optional hook invoked when stop_active_turn() stops speaker playback."""
        with self._lock:
            self._speaker_stop_hook = hook

    def stop_active_turn(
        self,
        *,
        reason: str = "user_stop",
        push_phonebox: bool = True,
        stop_speaker: bool = True,
    ) -> dict[str, Any]:
        """Interrupt any in-flight thinking/waiting/speaking turn, stop speaker TTS, and return orb to idle."""
        clean_reason = (reason or "user_stop").strip() or "user_stop"
        now_ms = int(time.time() * 1000)
        with self._lock:
            prev_state = self._orb_state.value
            self._turn_cancel_seq += 1
            cancel_seq = self._turn_cancel_seq
            self._last_stop_reason = clean_reason
            self._last_stop_at_ms = now_ms

            active_pipeline = self._active_turn_pipeline
            active_task = self._active_turn_task
            active_loop = self._active_turn_loop
            active_tts = self._active_turn_tts
            rt_session = self._realtime_session
            speaker_hook = self._speaker_stop_hook
            rt_stop_hook = self._realtime_speaker_stop_hook
            speak_hint = (self.config.proactive.speak_base_url_hint or "").strip()
            pb_enabled = bool(self.config.phonebox.enabled)
            pb_agent_url = self.config.phonebox.agent_url

            self._orb_state = OrbDisplayState.IDLE
            self._tts_active = False
            self._keep_orb = False
            self._tts_started_at_ms = 0
            self._thinking_text = ""
            self._thinking_stage = ""
            self._thinking_detail = ""
            self._thinking_started_at_ms = 0
            # Clear leftover proactive placeholders like「准备播报…」/ source tags.
            self._subtitle = ""
            self._caption_user = ""
            self._caption_ai = ""
            self._last_turn_source = ""
            self._turn_complete = True
            self._turn_complete_reason = clean_reason
            self._state_seq += 1

        if active_pipeline is not None:
            try:
                active_pipeline.cancel()
            except Exception:
                pass

        if active_task is not None and active_loop is not None and not active_loop.is_closed():
            try:
                active_loop.call_soon_threadsafe(active_task.cancel)
            except Exception:
                pass

        if active_tts is not None:
            try:
                stop_coro = active_tts.stop()
                if asyncio.iscoroutine(stop_coro):
                    if active_loop is not None and not active_loop.is_closed():
                        asyncio.run_coroutine_threadsafe(stop_coro, active_loop)
                    else:
                        asyncio.run(stop_coro)
            except Exception:
                pass

        realtime_stopped = False
        device_duplex_stopped = False
        bridge_notified = False
        with self._lock:
            was_device_handoff = bool(self._realtime_device_handoff)
            was_device_native = self._realtime_playback_sink_name == "device_native"
        if rt_session is not None and (rt_session.is_running or was_device_handoff):
            try:
                self.stop_realtime_host_session()
                realtime_stopped = True
            except Exception as exc:
                self._log("WARN", f"停止实时语音会话失败：{exc}")
        try:
            from lx04_onebot.wake_bridge_control import request_wake_bridge_stop_turn

            bridge_notified = bool(request_wake_bridge_stop_turn(clean_reason))
        except Exception as exc:
            self._log("DEBUG", f"wake bridge stop-turn 跳过：{exc}")
        if (was_device_native or was_device_handoff) and not bridge_notified and stop_speaker:
            with self._lock:
                last_spk_ip = self._last_speaker_client_ip
            speak_hint_duplex = (self.config.proactive.speak_base_url_hint or "").strip()
            target_duplex_url = ""
            if speak_hint_duplex.startswith(("http://", "https://")) and "<" not in speak_hint_duplex:
                target_duplex_url = speak_hint_duplex
            elif last_spk_ip:
                target_duplex_url = f"http://{last_spk_ip}:8876"
            if target_duplex_url:
                try:
                    SpeakerApkClient(target_duplex_url, timeout=2.0).stop_realtime_duplex(mic_epoch=0)
                    device_duplex_stopped = True
                except Exception as exc:
                    self._log("WARN", f"音箱端 duplex 停止失败：{exc}")

        with self._lock:
            self._device_telemetry_epoch = 0
            self._device_telemetry_prev_orb = ""
            self._device_telemetry_prev_mic_frames = 0
            self._device_telemetry_prev_audio_bytes = 0
            self._device_telemetry_prev_user_speech = False
            self._listening_capture_active = False

        speaker_stopped = False
        speaker_stop_error = ""
        if stop_speaker:
            if callable(speaker_hook):
                try:
                    speaker_hook(clean_reason)
                    speaker_stopped = True
                except Exception as exc:
                    speaker_stop_error = str(exc) or exc.__class__.__name__
            elif callable(rt_stop_hook):
                try:
                    rt_stop_hook()
                    speaker_stopped = True
                except Exception as exc:
                    speaker_stop_error = str(exc) or exc.__class__.__name__
            elif (
                speak_hint.startswith(("http://", "https://"))
                and "<" not in speak_hint
                and ">" not in speak_hint
            ):
                try:
                    SpeakerApkClient(speak_hint, timeout=1.5).stop()
                    speaker_stopped = True
                except Exception as exc:
                    speaker_stop_error = str(exc) or exc.__class__.__name__

        self._log(
            "INFO",
            (
                f"用户中断当前回合（reason={clean_reason}, prev={prev_state}, "
                f"cancel_seq={cancel_seq}, speaker_stopped={speaker_stopped}, "
                f"realtime_stopped={realtime_stopped}, bridge_notified={bridge_notified}, "
                f"device_duplex_stopped={device_duplex_stopped}）"
            ),
        )
        snap = self.get_orb_snapshot()
        self._schedule_dsh_pet_state_sync("idle")
        if push_phonebox and pb_enabled:
            try:
                client = PhoneBoxClient(pb_agent_url, timeout=1.0)
                client.push_value("laoai", build_orb_push_payload(snap), ttl=120)
            except Exception as exc:
                self._log("WARN", f"中断回合后推送 PhoneBox 状态失败：{exc}")
        return {
            "ok": True,
            "stopped": True,
            "reason": clean_reason,
            "previous_state": prev_state,
            "turn_cancel_seq": cancel_seq,
            "realtime_stopped": realtime_stopped,
            "realtime_interrupted": realtime_stopped,
            "bridge_notified": bridge_notified,
            "device_duplex_stopped": device_duplex_stopped,
            "speaker_stopped": speaker_stopped,
            "speaker_stop_error": speaker_stop_error,
            "orb": snap,
        }

    def mark_tts_done(
        self,
        *,
        audio_url: str | None = None,
        reason: str = "tts_done",
        push_phonebox: bool = False,
    ) -> dict[str, Any]:
        """Record that device/client TTS playback completed and transition orb cleanly to idle."""
        if is_early_filler_audio_url(audio_url):
            self._log("INFO", f"早期过渡语播报完成，保持思考等待状态（reason={reason}, audio={audio_url}）")
            return self.get_orb_snapshot()
        with self._lock:
            rt_running = self._realtime_session is not None and self._realtime_session.is_running
            if rt_running:
                if audio_url:
                    self._last_audio_url = audio_url
                return self.get_orb_snapshot()
            self._tts_active = False
            self._keep_orb = False
            self._tts_started_at_ms = 0
            self._thinking_text = ""
            self._thinking_stage = ""
            self._thinking_detail = ""
            self._thinking_started_at_ms = 0
            self._state_seq += 1
            if self._orb_state == OrbDisplayState.SPEAKING:
                self._orb_state = OrbDisplayState.IDLE
            if audio_url:
                self._last_audio_url = audio_url
        self._log("INFO", f"TTS 播报完成（reason={reason}, audio={audio_url or self._last_audio_url or '-'}）")
        snap = self.get_orb_snapshot()
        self._schedule_dsh_pet_state_sync(str(snap.get("orb_state") or "idle"))
        if push_phonebox and self.config.phonebox.enabled:
            try:
                client = PhoneBoxClient(self.config.phonebox.agent_url, timeout=1.5)
                client.push_value("laoai", build_orb_push_payload(snap), ttl=120)
            except Exception as exc:
                self._log("WARN", f"TTS 完成后推送 PhoneBox 状态失败：{exc}")
        return snap

    def _spectrum_for_audio_url_locked(self, audio_url: str | None) -> dict[str, Any] | None:
        if not audio_url or not audio_url.startswith("/api/audio/"):
            return None
        fname = audio_url[len("/api/audio/") :].split("?", 1)[0]
        return self.get_audio_spectrum(fname)

    def get_audio_spectrum(self, filename: str) -> dict[str, Any] | None:
        """Compute and cache a real 5-band PCM spectrum envelope for a generated audio file."""
        audio_file = self.resolve_audio_file(filename)
        if audio_file is None:
            return None
        try:
            st = audio_file.stat()
            cache_key = str(audio_file.resolve())
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return None
        with self._lock:
            cached = self._spectrum_cache.get(cache_key)
            if cached and cached[0] == sig:
                return cached[1]
        if audio_file.suffix.lower() != ".wav":
            return {
                "frame_ms": 50,
                "fps": 20.0,
                "sample_rate": 0,
                "duration_ms": 0,
                "peak_rms": 0.0,
                "active_frame_ratio": 0.0,
                "bands": 5,
                "frames": [],
                "unsupported_format": audio_file.suffix.lower(),
            }
        try:
            spec = extract_wav_spectrum_file(audio_file)
        except Exception as exc:
            self._log("WARN", f"提取音频频谱失败 ({filename})：{exc}")
            return None
        with self._lock:
            if len(self._spectrum_cache) > 64:
                self._spectrum_cache.clear()
            self._spectrum_cache[cache_key] = (sig, spec)
        return spec

    def _explicit_expression_locked(self) -> str:
        if not self._expression:
            return ""
        if self._expression_until_ms and int(time.time() * 1000) >= self._expression_until_ms:
            self._expression = ""
            self._expression_until_ms = 0
            return ""
        return self._expression

    def _effective_expression_locked(self) -> str:
        explicit = self._explicit_expression_locked()
        if explicit:
            return explicit
        base = session_default_expression(self._orb_state.value, self._thinking_stage)
        group = expression_group_id(base)
        if not group:
            return base
        ctx = f"{self._orb_state.value}:{self._thinking_stage}:{group}"
        now_ms = int(time.time() * 1000)
        if ctx != self._expr_rotate_ctx:
            self._expr_rotate_ctx = ctx
            self._expr_rotate_last = base
            self._expr_rotate_at_ms = now_ms
        picked, rotated_at = rotate_expression_in_group(
            group,
            now_ms=now_ms,
            rotate_interval_ms=DEFAULT_EXPRESSION_ROTATE_INTERVAL_MS,
            last_picked=self._expr_rotate_last,
            last_rotate_ms=self._expr_rotate_at_ms,
        )
        self._expr_rotate_last = picked
        self._expr_rotate_at_ms = rotated_at
        return picked

    def set_expression(self, expression: str, *, hold_ms: int | None = None) -> dict[str, Any]:
        """Set (or clear with '') a rich visual expression without touching the session state."""
        raw = str(expression or "").strip()
        ex = normalize_expression(raw)
        if raw and not ex:
            raise ValueError(f"unknown expression: {raw}")
        with self._lock:
            self._expression = ex
            if ex and hold_ms and int(hold_ms) > 0:
                self._expression_until_ms = int(time.time() * 1000) + int(hold_ms)
            else:
                self._expression_until_ms = 0
            self._state_seq += 1
        return self.get_orb_snapshot()

    def play_pet_anim(
        self,
        clip: str,
        *,
        hold_ms: int | None = None,
        goto_pet: bool = False,
        agent_url: str | None = None,
    ) -> dict[str, Any]:
        """Queue a specific self-hosted dsh-pet `.webm` one-shot for the desktop pet page.

        The pet page polls `/api/orb` and plays when ``pet_anim.seq`` advances. This is the
        host-side active push path; APK ``:8876 /v1/show-orb`` still only carries session
        ``state`` and cannot name a clip.
        """
        filename = normalize_pet_clip_name(clip)
        if not filename:
            raise ValueError(f"unknown pet clip: {clip}")
        now_ms = int(time.time() * 1000)
        hold = int(hold_ms) if isinstance(hold_ms, (int, float)) and int(hold_ms) > 0 else 12000
        with self._lock:
            self._pet_anim_clip = filename
            self._pet_anim_seq += 1
            self._pet_anim_until_ms = now_ms + max(1500, hold)
            self._keep_orb = True
            self._state_seq += 1
            pet_page = self.config.phonebox.dsh_pet_page_id or DEFAULT_DSH_PET_PAGE_ID
        snap = self.get_orb_snapshot()
        goto_result: dict[str, Any] | None = None
        if goto_pet:
            try:
                goto_result = self.phonebox_goto(
                    pet_page,
                    countdown=0,
                    agent_url=agent_url,
                )
            except Exception as exc:  # noqa: BLE001 — surface goto failure without dropping anim
                goto_result = {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "clip": filename,
            "pet_anim": snap.get("pet_anim"),
            "orb": snap,
            "goto": goto_result,
        }

    def get_pet_animation_catalog(self, character: str | None = None) -> dict[str, Any]:
        """Return the checked-in animation catalog used by the self-hosted pet page."""
        from lx04_onebot.phonebox.dsh_pet import (
            PET_CHARACTERS,
            normalize_pet_character,
            preview_mapping_payload,
        )

        character = normalize_pet_character(character)
        info = PET_CHARACTERS[character]
        cat = load_animation_catalog(character)
        preview = preview_mapping_payload(character)
        return {
            "ok": True,
            "character": character,
            "characters": [
                {"id": cid, "name": cinfo["name"]} for cid, cinfo in PET_CHARACTERS.items()
            ],
            "version": info["version"],
            "assets_prefix": info["static_prefix"],
            "catalog": cat,
            "preview": preview,
            "assets": self._inspect_self_hosted_pet_assets(character),
        }

    def get_proactive_capabilities(self) -> dict[str, Any]:
        """Describe the backend-agnostic proactive channel (host orchestration + APK speak)."""
        hint = (self.config.proactive.speak_base_url_hint or "").strip()
        hint_ready = bool(hint) and "<" not in hint
        return {
            "ok": True,
            "channel": "proactive",
            "owner": "backend",
            "scheduling": "external",
            "scheduling_note": (
                "宿主不拥有业务触发（站起来提醒、长任务汇报、气氛话等）。"
                "由已连接的 agent 后端主动调用 HTTP 或 OneBot；"
                "本仓库不内置 cron，也不安装 OS 计划任务。"
            ),
            "visual_only_note": (
                "仅 clip/expression 时停留在 idle、清空字幕，不会进入 thinking/「准备播报…」。"
            ),
            "realtime_note": (
                "音箱实时语音对话与主动 HTTP/OneBot 通道彼此独立；"
                "主动播报不会接管实时双工会话。"
            ),
            "apk": {
                "port": 8876,
                "speak_base_url_hint": hint,
                "speak_base_url_configured": hint_ready,
                "endpoints": [
                    "GET /v1/health",
                    "POST /v1/show-orb",
                    "POST /v1/speak",
                    "POST /v1/stop",
                ],
                "can": {
                    "speak_text": True,
                    "speak_audio_url": True,
                    "show_orb_state": True,
                    "keep_orb": True,
                    "named_pet_clip": False,
                    "aora_expression": False,
                    "schedule": False,
                },
            },
            "host": {
                "port": int(self.config.web.port),
                "endpoints": [
                    "GET /api/proactive/capabilities",
                    "POST /api/proactive/announce",
                    "POST /api/proactive/report",
                    "POST /api/dsh-pet/anim",
                    "POST /api/orb/expression",
                    "POST /api/orb/state",
                    "POST /api/orb/stop",
                ],
                "onebot_actions": [
                    "lx04_proactive_announce",
                    "lx04_proactive_report",
                    "lx04_announce",
                    "lx04_report",
                ],
                "can": {
                    "named_pet_clip": True,
                    "aora_expression": True,
                    "announce_combined": True,
                    "task_report": True,
                    "onebot_proactive": True,
                    "auto_hook_long_task": False,
                    "schedule": False,
                },
                "cli": "python scripts/proactive_announce.py --help",
                "docs": "docs/proactive-channel.md",
            },
            "announce": {
                "path": "/api/proactive/announce",
                "combines": ["speak", "show_orb", "clip", "expression", "goto"],
                "fields": [
                    "text",
                    "audio_url",
                    "clip",
                    "expression",
                    "state",
                    "keep_orb",
                    "goto",
                    "source",
                    "subtitle",
                    "user_text",
                    "hold_ms",
                    "speak_base_url",
                    "host_origin",
                ],
            },
            "examples": {
                "speak_and_clip": {
                    "description": "调用方示例：语音 + 桌宠片段（业务触发由后端决定）",
                    "http": {
                        "method": "POST",
                        "path": "/api/proactive/announce",
                        "body": {
                            "text": "该站起来活动一下了。",
                            "clip": "超大伸懒腰",
                            "keep_orb": True,
                            "source": "backend",
                        },
                    },
                    "onebot": {
                        "action": "lx04_proactive_announce",
                        "params": {
                            "text": "该站起来活动一下了。",
                            "clip": "超大伸懒腰",
                            "keep_orb": True,
                            "source": "backend",
                        },
                    },
                },
                "task_report": {
                    "description": (
                        "调用方示例：长任务完成后汇报。"
                        "宿主不自动挂接；后端在结束时 POST /api/proactive/report 或 OneBot lx04_proactive_report。"
                    ),
                    "auto_hook": False,
                    "http": {
                        "method": "POST",
                        "path": "/api/proactive/report",
                        "body": {
                            "text": "任务做完了：报告已生成。",
                            "keep_orb": True,
                            "source": "task_done",
                        },
                    },
                    "onebot": {
                        "action": "lx04_proactive_report",
                        "params": {
                            "text": "任务做完了：报告已生成。",
                            "source": "task_done",
                        },
                    },
                },
                "atmosphere": {
                    "description": "调用方示例：只说话 / 只播片段 / 两者一起",
                    "voice": {
                        "path": "/api/proactive/announce",
                        "body": {"text": "嘿嘿，来玩一会儿！", "source": "backend"},
                    },
                    "clip": {
                        "path": "/api/proactive/announce",
                        "body": {"clip": "玩水枪", "goto": True, "source": "backend"},
                    },
                    "both": {
                        "path": "/api/proactive/announce",
                        "body": {
                            "text": "来玩水枪！",
                            "clip": "玩水枪",
                            "keep_orb": True,
                            "source": "backend",
                        },
                    },
                },
            },
            "backend_notes": {
                "http": "任意后端可用 HTTP 调用 announce/report（推荐 cron/HTTP 插件）。",
                "onebot": (
                    "OneBot 后端可发 lx04_proactive_announce / lx04_proactive_report；"
                    "无等待中的 ask() 时，未请求的 send_private_msg 也会走主动播报。"
                ),
                "dsh_cron": (
                    "当前 DeepSeek Harness 可用现成插件 @goodandready/dsh-cron 的 HTTP runtime "
                    "POST 到本通道；宿主不内置 DSH 插件。见 docs/proactive-channel.md。"
                ),
            },
        }

    def _resolve_speaker_base_url(self, speak_base_url: str | None = None) -> str | None:
        raw = (speak_base_url or self.config.proactive.speak_base_url_hint or "").strip()
        if not raw or "<" in raw:
            return None
        try:
            return normalize_speaker_base_url(raw)
        except ValueError:
            return None

    def proactive_announce(
        self,
        *,
        text: str = "",
        audio_url: str | None = None,
        clip: str | None = None,
        expression: str | None = None,
        state: str | None = None,
        keep_orb: bool | None = None,
        goto: bool = True,
        source: str = "proactive",
        subtitle: str | None = None,
        user_text: str | None = None,
        hold_ms: int | None = None,
        speak_base_url: str | None = None,
        host_origin: str | None = None,
        agent_url: str | None = None,
    ) -> dict[str, Any]:
        """Unified proactive channel: combine voice (APK :8876) + orb/pet visuals (host).

        Visual-only (clip/expression, no text/audio) stays on idle with empty captions.
        Never enter thinking /「准备播报…」unless the caller explicitly asks for speech or
        an explicit non-idle ``state``.
        """
        text_s = str(text or "").strip()
        audio_s = str(audio_url or "").strip() or None
        clip_s = str(clip or "").strip() or None
        expr_s = str(expression or "").strip() or None
        source_s = str(source or "proactive").strip() or "proactive"
        want_speech = bool(text_s or audio_s)
        visual_only = (not want_speech) and bool(clip_s or expr_s) and not (
            state and str(state).strip().lower() not in {"", "idle"}
        )
        if not want_speech and not clip_s and not expr_s and not state:
            raise ValueError("announce requires at least one of: text, audio_url, clip, expression, state")

        # Visual-only defaults: keep page briefly for the one-shot, never sticky "准备播报".
        if keep_orb is None:
            keep_orb_eff = True if want_speech else bool(clip_s or expr_s)
        else:
            keep_orb_eff = bool(keep_orb)

        results: dict[str, Any] = {
            "ok": True,
            "channel": "proactive",
            "source": source_s,
            "mode": "speech" if want_speech else ("visual" if visual_only else "state"),
            "anim": None,
            "expression": None,
            "speaker": None,
            "speaker_error": None,
            "goto": None,
            "orb": None,
        }

        # 1) Host visual first so /api/orb snapshot already carries pet_anim/expression.
        if clip_s:
            results["anim"] = self.play_pet_anim(
                clip_s,
                hold_ms=hold_ms,
                goto_pet=False,
                agent_url=agent_url,
            )
        if expr_s:
            results["expression"] = self.set_expression(
                expr_s,
                hold_ms=int(hold_ms) if isinstance(hold_ms, (int, float)) and int(hold_ms) > 0 else None,
            )

        eff_host = (host_origin or "").strip() or self.resolve_public_base_url()
        speaker_url = self._resolve_speaker_base_url(speak_base_url)

        if visual_only:
            # Idle + cleared captions. Do NOT use thinking — APK fills「准备播报…」for thinking.
            orb_state = "idle"
            sub = "" if subtitle is None else str(subtitle)
            u_text = "" if user_text is None else str(user_text)
            self.set_preview_orb_state(
                "idle",
                subtitle=sub,
                user_text=u_text,
                clear_captions=True,
                turn_source="",
                keep_orb=keep_orb_eff,
            )
        else:
            orb_state = (state or ("speaking" if want_speech else "idle")).strip().lower()
            if orb_state not in {"idle", "listening", "thinking", "speaking", "error"}:
                orb_state = "speaking" if want_speech else "idle"
            sub = subtitle if subtitle is not None else (text_s or None)
            # Never leak source tags like install_check onto the caption line.
            u_text = user_text if user_text is not None else (None if want_speech else "")

        # 2) Voice via APK, or idle show-orb only when we need device wake without speech.
        if speaker_url:
            client = SpeakerApkClient(speaker_url, timeout=70.0)
            try:
                if want_speech:
                    results["speaker"] = client.speak(
                        text_s,
                        audio_url=audio_s,
                        reply_text=sub if isinstance(sub, str) else text_s,
                        subtitle=sub if isinstance(sub, str) else text_s,
                        user_text=u_text if isinstance(u_text, str) else "",
                        keep_orb=keep_orb_eff,
                        state="speaking" if orb_state not in {"thinking", "speaking"} else orb_state,
                        source=source_s,
                        host_origin=eff_host,
                    )
                elif visual_only or orb_state == "idle":
                    # Wake / hold page on idle — empty captions avoid APK「准备播报…」default.
                    results["speaker"] = client.show_orb(
                        state="idle",
                        subtitle="",
                        user_text="",
                        thinking_detail="",
                        keep_orb=keep_orb_eff,
                        source=source_s,
                        host_origin=eff_host,
                    )
                else:
                    results["speaker"] = client.show_orb(
                        state=orb_state,
                        subtitle=sub if isinstance(sub, str) else "",
                        user_text=u_text if isinstance(u_text, str) else "",
                        keep_orb=keep_orb_eff,
                        source=source_s,
                        host_origin=eff_host,
                    )
            except Exception as exc:  # noqa: BLE001 — report soft failure; still apply host visuals
                results["speaker_error"] = str(exc)
                self._log("WARN", f"[主动通道] 音箱 :8876 调用失败：{exc}")
                results["host_assist"] = self.assist_apk_orb(
                    state="idle" if visual_only else orb_state,
                    subtitle="" if visual_only else (sub if isinstance(sub, str) else None),
                    user_text="" if visual_only else (u_text if isinstance(u_text, str) else None),
                    turn_source="" if visual_only else source_s,
                    keep_orb=keep_orb_eff,
                    goto_orb=bool(goto) and not bool(clip_s),
                    agent_url=agent_url,
                )
        elif want_speech:
            results["speaker_error"] = (
                "speak_base_url_hint 未配置或仍为占位符；无法语音播报，仅应用宿主视觉。"
                "请在 [proactive] speak_base_url_hint 填入 http://<音箱局域网IP>:8876"
            )
            results["partial"] = True
            results["host_assist"] = self.assist_apk_orb(
                state=orb_state,
                subtitle=sub if isinstance(sub, str) else text_s,
                user_text=u_text if isinstance(u_text, str) else "",
                turn_source=source_s,
                keep_orb=keep_orb_eff,
                goto_orb=bool(goto) and not bool(clip_s),
                agent_url=agent_url,
            )
        elif not visual_only:
            results["host_assist"] = self.assist_apk_orb(
                state=orb_state,
                subtitle=sub if isinstance(sub, str) else "",
                user_text=u_text if isinstance(u_text, str) else "",
                turn_source=source_s,
                keep_orb=keep_orb_eff,
                goto_orb=bool(goto) and not bool(clip_s),
                agent_url=agent_url,
            )

        # 3) Named pet clip must land on laoai-dsh-pet (APK assist defaults to orb_page_id).
        if clip_s and goto:
            pet_page = self.config.phonebox.dsh_pet_page_id or DEFAULT_DSH_PET_PAGE_ID
            try:
                results["goto"] = self.phonebox_goto(pet_page, countdown=0, agent_url=agent_url)
            except Exception as exc:  # noqa: BLE001
                results["goto"] = {"ok": False, "error": str(exc)}

        # Ensure final snapshot is idle+clean for visual-only (APK may have raced assist).
        if visual_only:
            results["orb"] = self.set_preview_orb_state(
                "idle",
                subtitle="",
                user_text="",
                clear_captions=True,
                turn_source="",
                keep_orb=keep_orb_eff,
            )
        else:
            results["orb"] = self.get_orb_snapshot()

        if results.get("speaker_error") and want_speech and not results.get("speaker"):
            results["ok"] = True
            results["partial"] = True
        self._log(
            "INFO",
            f"[主动通道] source={source_s} mode={results['mode']} speech={want_speech} "
            f"clip={clip_s or '-'} expr={expr_s or '-'}",
        )
        return results

    def proactive_report(
        self,
        *,
        text: str,
        clip: str | None = None,
        keep_orb: bool = True,
        source: str = "task_done",
        speak_base_url: str | None = None,
        host_origin: str | None = None,
        agent_url: str | None = None,
    ) -> dict[str, Any]:
        """Long-task completion voice report entry (caller must invoke when the job finishes).

        lx04-onebot has no built-in async job bus that auto-fires this; AstrBot / agent /
        OneBot plugins should call this (or ``/api/proactive/announce``) with the result text.
        """
        cleaned = str(text or "").strip()
        if not cleaned:
            raise ValueError("report text is required")
        return self.proactive_announce(
            text=cleaned,
            clip=clip,
            state="speaking",
            keep_orb=keep_orb,
            source=str(source or "task_done").strip() or "task_done",
            speak_base_url=speak_base_url,
            host_origin=host_origin,
            agent_url=agent_url,
        )

    def _pet_anim_payload_locked(self) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        clip = self._pet_anim_clip
        until = int(self._pet_anim_until_ms or 0)
        if clip and until and now_ms >= until:
            clip = ""
            self._pet_anim_clip = ""
            self._pet_anim_until_ms = 0
        return {
            "clip": clip,
            "seq": int(self._pet_anim_seq or 0),
            "until_ms": until if clip else 0,
        }

    def get_orb_snapshot(self) -> dict[str, Any]:
        with self._lock:
            audio_spectrum_url = (
                f"{self._last_audio_url}/spectrum"
                if (self._last_audio_url and self._last_audio_url.startswith("/api/audio/"))
                else None
            )
            pet_anim = self._pet_anim_payload_locked()
            return {
                "orb_state": self._orb_state.value,
                "subtitle": self._subtitle,
                "user_text": self._caption_user,
                "caption_user": self._caption_user,
                "caption_ai": self._caption_ai,
                "last_turn_source": self._last_turn_source,
                "last_audio_url": self._last_audio_url,
                "audio_spectrum_url": audio_spectrum_url,
                "tts_active": self._tts_active,
                "keep_orb": self._keep_orb,
                "tts_seq": self._tts_seq,
                "tts_started_at_ms": self._tts_started_at_ms,
                "tts_duration_ms": self._tts_duration_ms,
                "thinking_text": self._thinking_text,
                "thinking_stage": self._thinking_stage,
                "thinking_detail": self._thinking_detail,
                "thinking_started_at_ms": self._thinking_started_at_ms,
                "expression": self._effective_expression_locked(),
                "expression_explicit": self._explicit_expression_locked(),
                "pet_anim": pet_anim,
                "turn_complete": self._turn_complete,
                "turn_complete_reason": self._turn_complete_reason,
                "turn_cancel_seq": self._turn_cancel_seq,
                "last_stop_reason": self._last_stop_reason,
                "last_stop_at_ms": self._last_stop_at_ms,
                "listening_capture_active": bool(self._listening_capture_active),
                "state_seq": self._state_seq,
                "conversation_mode": self.config.conversation.mode,
                "wake_source": self.config.pipeline.wake_source,
                "onebot_mode": self.config.onebot.mode,
                "onebot_backend_type": infer_onebot_backend_type(self.config.onebot),
                "tts_provider": self.config.tts.provider,
                "realtime": {
                    "provider": self.config.realtime.provider,
                    "handoff_after_xiaoai_wake": bool(self.config.realtime.handoff_after_xiaoai_wake),
                    "handoff_enabled": bool(
                        self.config.conversation.mode == ConversationMode.REALTIME_VOICE.value
                        and self.config.realtime.handoff_after_xiaoai_wake
                    ),
                    "session_running": bool(self._realtime_session is not None and self._realtime_session.is_running),
                    "device_handoff": bool(self._realtime_device_handoff),
                },
                "phonebox": {
                    "enabled": self.config.phonebox.enabled,
                    "agent_url": self.config.phonebox.agent_url,
                    "orb_page_id": self.config.phonebox.orb_page_id,
                    "dsh_pet_page_id": self.config.phonebox.dsh_pet_page_id,
                    "dsh_pet_character": normalize_pet_character(self.config.phonebox.dsh_pet_character),
                    "home_page": self.config.phonebox.home_page,
                    "idle_return_seconds": self.config.phonebox.idle_return_seconds,
                    "desktop_bg_type": self.config.phonebox.desktop_bg_type,
                    "desktop_bg_color": self.config.phonebox.desktop_bg_color,
                    "desktop_bg_gradient": self.config.phonebox.desktop_bg_gradient,
                    "desktop_bg_image_url": self.config.phonebox.desktop_bg_image_url,
                },
                "display": config_to_basic_settings_dict(
                    self.config,
                    secrets_file=self.secrets_path,
                )["display"],
                "early_feedback": {
                    "enabled": bool(self.config.early_feedback.enabled),
                    "speak_filler": bool(self.config.early_feedback.speak_filler),
                    "filler_phrases": list(self.config.early_feedback.filler_phrases),
                    "min_expected_wait_ms": int(self.config.early_feedback.min_expected_wait_ms),
                    "realtime_speak_filler": bool(self.config.early_feedback.realtime_speak_filler),
                },
                "reply_router": self._reply_router_settings_dict(check_key_when_disabled=False),
                "history": list(self._history),
            }

    def run_text_turn(
        self,
        text: str,
        *,
        simulate_arbitration_lost: bool = False,
        play_on_host_speaker: bool | None = None,
    ) -> dict[str, Any]:
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("请输入测试文本。")

        cfg = self.config
        mode = ConversationMode(cfg.conversation.mode)

        if mode == ConversationMode.STOCK_XIAOAI:
            self._log("INFO", f"[模式 1 原版小爱] 透传未接管：{cleaned}")
            return {
                "handled": False,
                "conversation_mode": mode.value,
                "user_text": cleaned,
                "reply_text": "当前处于「官方原版小爱」模式，系统不会接管问答，唤醒后直接由原厂小爱响应（米家保持正常可用）。",
                "reply_source": "stock_xiaoai_passthrough",
                "audio_url": None,
                "tts_provider": "",
                "orb_state": OrbDisplayState.IDLE.value,
            }

        if mode == ConversationMode.REALTIME_VOICE:
            return self._submit_realtime_text_turn(
                cleaned,
                play_on_host_speaker=play_on_host_speaker,
            )

        # Mode 2: OneBot turn-based Q&A
        tts_cfg = cfg.tts
        if play_on_host_speaker is not None:
            tts_cfg = replace(tts_cfg, play_audio=bool(play_on_host_speaker))
        host_will_speak = bool(tts_cfg.play_audio)
        ef_enabled = bool(cfg.early_feedback.enabled)
        think_label = self._thinking_label()
        turn_started_ms = int(time.time() * 1000)
        with self._lock:
            start_cancel_seq = self._turn_cancel_seq

        def _is_turn_cancelled() -> bool:
            with self._lock:
                return self._turn_cancel_seq != start_cancel_seq

        def _on_state(p_state: PipelineState, o_state: OrbDisplayState, sub: str) -> None:
            if _is_turn_cancelled():
                return
            sync_state = o_state.value
            sync_sub = ""
            sync_stage = ""
            sync_detail = ""
            with self._lock:
                self._state_seq += 1
                if p_state == PipelineState.ARBITRATION_WON and (
                    not host_will_speak or (ef_enabled and not simulate_arbitration_lost)
                ):
                    # Caller already has final text; stay in thinking instead of flashing listening.
                    self._orb_state = OrbDisplayState.THINKING
                    self._caption_ai = ""
                    self._subtitle = think_label
                    self._thinking_stage = "waiting_agent"
                    self._thinking_detail = think_label
                    self._keep_orb = True
                    if self._thinking_started_at_ms <= 0:
                        self._thinking_started_at_ms = turn_started_ms
                    sync_state, sync_sub, sync_stage, sync_detail = (
                        "thinking",
                        self._subtitle,
                        self._thinking_stage,
                        self._thinking_detail,
                    )
                elif p_state == PipelineState.WAITING_AGENT:
                    self._orb_state = OrbDisplayState.THINKING
                    self._caption_ai = ""
                    self._subtitle = think_label
                    self._thinking_stage = "waiting_agent"
                    self._thinking_detail = think_label
                    self._keep_orb = True
                    if self._thinking_started_at_ms <= 0:
                        self._thinking_started_at_ms = turn_started_ms
                    sync_state, sync_sub, sync_stage, sync_detail = (
                        "thinking",
                        self._subtitle,
                        self._thinking_stage,
                        self._thinking_detail,
                    )
                elif p_state == PipelineState.SPEAKING and not host_will_speak:
                    # Host is only synthesizing WAV before device MediaPlayer starts.
                    # Stay in thinking(synthesizing) so Custom HTML NEVER sees a false
                    # speaking -> idle transition that prematurely fires goHome().
                    self._orb_state = OrbDisplayState.THINKING
                    self._caption_ai = ""
                    self._subtitle = "已收到回复，正在合成语音…"
                    self._thinking_stage = "synthesizing"
                    self._thinking_detail = "已收到回复，正在合成语音…"
                    self._keep_orb = True
                    if self._thinking_started_at_ms <= 0:
                        self._thinking_started_at_ms = turn_started_ms
                    sync_state, sync_sub, sync_stage, sync_detail = (
                        "thinking",
                        self._subtitle,
                        self._thinking_stage,
                        self._thinking_detail,
                    )
                else:
                    self._orb_state = o_state
                    if o_state != OrbDisplayState.THINKING:
                        self._thinking_stage = ""
                        self._thinking_detail = ""
                        self._thinking_started_at_ms = 0
                    if sub and o_state != OrbDisplayState.THINKING:
                        plain_sub = markdown_to_speaker_plain(sub)
                        self._subtitle = plain_sub
                        self._caption_ai = plain_sub
                    sync_state = o_state.value
                    sync_sub = self._subtitle
                    sync_stage = self._thinking_stage
                    sync_detail = self._thinking_detail
            self._schedule_dsh_pet_state_sync(
                sync_state,
                subtitle=sync_sub,
                thinking_stage=sync_stage,
                thinking_detail=sync_detail,
            )

        def _on_thinking(chunk: str, stage: str = "thinking_stream") -> None:
            if _is_turn_cancelled():
                return
            self.push_thinking_update(chunk, append=True, stage=stage, detail=think_label)

        def _on_turn_complete(info: dict[str, Any]) -> None:
            if _is_turn_cancelled():
                return
            self.mark_turn_complete(reason=str(info.get("reason") or "agent_done"))

        entered_early_thinking = False
        with self._lock:
            self._caption_user = cleaned
            self._last_turn_source = ""
            self._turn_complete = False
            self._turn_complete_reason = ""
            if (not host_will_speak or ef_enabled) and not simulate_arbitration_lost:
                self._orb_state = OrbDisplayState.THINKING
                self._caption_ai = ""
                self._subtitle = think_label
                self._thinking_text = ""
                self._thinking_stage = "waiting_agent"
                self._thinking_detail = think_label
                self._keep_orb = True
                if self._thinking_started_at_ms <= 0:
                    self._thinking_started_at_ms = turn_started_ms
                self._state_seq += 1
                entered_early_thinking = True
        if entered_early_thinking:
            self._schedule_dsh_pet_state_sync(
                "thinking",
                subtitle=think_label,
                thinking_stage="waiting_agent",
                thinking_detail=think_label,
            )

        cancelled = False
        record: TurnRecord | None = None
        with self._turn_lock:
            if cfg.onebot.mode == "reverse_ws":
                async def _execute_persistent() -> TurnRecord | None:
                    gateway = await self._get_persistent_reverse_ws_async(cfg)
                    gateway.set_thinking_callback(_on_thinking)
                    gateway.set_turn_complete_callback(_on_turn_complete)
                    tts = create_tts_provider(tts_cfg, secrets_file=self.secrets_path)
                    bridge = DailyManagementBridgeStub(cfg.daily_management_bridge)
                    pipeline = TurnBasedPipeline(
                        pipeline_config=cfg.pipeline,
                        onebot_config=cfg.onebot,
                        gateway=gateway,
                        tts=tts,
                        bridge=bridge,
                        bridge_config=cfg.daily_management_bridge,
                        conversation_config=cfg.conversation,
                        on_state_change=_on_state,
                        should_cancel=_is_turn_cancelled,
                    )
                    cur_loop = asyncio.get_running_loop()
                    cur_task = asyncio.current_task()
                    with self._lock:
                        self._active_turn_loop = cur_loop
                        self._active_turn_task = cur_task
                        self._active_turn_pipeline = pipeline
                        self._active_turn_tts = tts
                    try:
                        prev_connects = gateway.connect_count
                        await gateway.ensure_connected()
                        # Give AstrBot/aiocqhttp a short beat to register a brand-new WS session.
                        if gateway.connect_count != prev_connects:
                            await asyncio.sleep(0.15)
                        if _is_turn_cancelled():
                            return None
                        if simulate_arbitration_lost:
                            await pipeline.handle_event(
                                DeviceEvent(DeviceEventType.WAKE_HEARD, cfg.device.device_id)
                            )
                            return await pipeline.handle_event(
                                DeviceEvent(DeviceEventType.ASR_FINAL, cfg.device.device_id, text=cleaned)
                            )
                        return await pipeline.submit_text_turn(cleaned, device_id=cfg.device.device_id)
                    finally:
                        with self._lock:
                            if self._active_turn_task is cur_task:
                                self._active_turn_task = None
                                self._active_turn_loop = None
                            if self._active_turn_pipeline is pipeline:
                                self._active_turn_pipeline = None
                            if self._active_turn_tts is tts:
                                self._active_turn_tts = None
                        gateway.set_thinking_callback(None)
                        gateway.set_turn_complete_callback(None)

                try:
                    record = self._run_on_ws_loop(_execute_persistent())
                except asyncio.CancelledError:
                    cancelled = True
            else:
                async def _execute() -> TurnRecord | None:
                    gateway: AgentGateway = create_onebot_gateway(cfg.onebot)
                    self._wire_onebot_proactive_handlers(gateway)
                    if hasattr(gateway, "set_thinking_callback"):
                        gateway.set_thinking_callback(_on_thinking)  # type: ignore[attr-defined]
                    if hasattr(gateway, "set_turn_complete_callback"):
                        gateway.set_turn_complete_callback(_on_turn_complete)  # type: ignore[attr-defined]
                    tts = create_tts_provider(tts_cfg, secrets_file=self.secrets_path)
                    bridge = DailyManagementBridgeStub(cfg.daily_management_bridge)
                    pipeline = TurnBasedPipeline(
                        pipeline_config=cfg.pipeline,
                        onebot_config=cfg.onebot,
                        gateway=gateway,
                        tts=tts,
                        bridge=bridge,
                        bridge_config=cfg.daily_management_bridge,
                        conversation_config=cfg.conversation,
                        on_state_change=_on_state,
                        should_cancel=_is_turn_cancelled,
                    )
                    cur_loop = asyncio.get_running_loop()
                    cur_task = asyncio.current_task()
                    with self._lock:
                        self._active_turn_loop = cur_loop
                        self._active_turn_task = cur_task
                        self._active_turn_pipeline = pipeline
                        self._active_turn_tts = tts
                    await gateway.start()
                    try:
                        if _is_turn_cancelled():
                            return None
                        if simulate_arbitration_lost:
                            await pipeline.handle_event(
                                DeviceEvent(DeviceEventType.WAKE_HEARD, cfg.device.device_id)
                            )
                            return await pipeline.handle_event(
                                DeviceEvent(DeviceEventType.ASR_FINAL, cfg.device.device_id, text=cleaned)
                            )
                        return await pipeline.submit_text_turn(cleaned, device_id=cfg.device.device_id)
                    finally:
                        with self._lock:
                            if self._active_turn_task is cur_task:
                                self._active_turn_task = None
                                self._active_turn_loop = None
                            if self._active_turn_pipeline is pipeline:
                                self._active_turn_pipeline = None
                            if self._active_turn_tts is tts:
                                self._active_turn_tts = None
                        if hasattr(gateway, "set_thinking_callback"):
                            gateway.set_thinking_callback(None)  # type: ignore[attr-defined]
                        if hasattr(gateway, "set_turn_complete_callback"):
                            gateway.set_turn_complete_callback(None)  # type: ignore[attr-defined]
                        await gateway.stop()

                try:
                    record = asyncio.run(_execute())
                except asyncio.CancelledError:
                    cancelled = True

        if cancelled or _is_turn_cancelled():
            self._log("INFO", f"[回合已中断] {cleaned}")
            return {
                "handled": False,
                "cancelled": True,
                "conversation_mode": mode.value,
                "user_text": cleaned,
                "reply_text": "",
                "reply_source": "user_stopped",
                "spoken": False,
                "turn_complete": True,
                "audio_url": None,
                "tts_provider": "",
                "orb_state": OrbDisplayState.IDLE.value,
            }
        if record is None:
            self._log("INFO", f"[未获选/已忽略] {cleaned}")
            return {
                "handled": False,
                "conversation_mode": mode.value,
                "user_text": cleaned,
                "reply_text": "已模拟「仅听到唤醒但未获选」（或获选接手已关闭），状态机正确忽略，未抢答。",
                "reply_source": "ignored",
                "audio_url": None,
                "tts_provider": "",
                "orb_state": OrbDisplayState.IDLE.value,
            }

        audio_url: str | None = None
        audio_duration_ms = 0
        if record.audio_path:
            audio_name = Path(record.audio_path).name
            audio_url = f"/api/audio/{audio_name}"
            spec = self.get_audio_spectrum(audio_name)
            if spec:
                audio_duration_ms = int(spec.get("duration_ms") or 0)

        audio_segments: list[dict[str, Any]] = []
        for seg in getattr(record, "tts_segments", ()) or ():
            seg_url = None
            seg_dur = int(getattr(seg, "duration_ms", 0) or 0)
            if getattr(seg, "audio_path", None):
                seg_name = Path(seg.audio_path).name
                seg_url = f"/api/audio/{seg_name}"
                if seg_dur <= 0:
                    seg_spec = self.get_audio_spectrum(seg_name)
                    if seg_spec:
                        seg_dur = int(seg_spec.get("duration_ms") or 0)
            audio_segments.append(
                {
                    "text": getattr(seg, "text", "") or "",
                    "audio_url": seg_url,
                    "duration_ms": seg_dur,
                }
            )
        if audio_segments and audio_duration_ms <= 0:
            audio_duration_ms = sum(int(s.get("duration_ms") or 0) for s in audio_segments)

        plain_reply = markdown_to_speaker_plain(record.reply_text)
        turn_complete = bool(getattr(record, "turn_complete", True))
        item = {
            "time": _now_iso(),
            "handled": True,
            "conversation_mode": mode.value,
            "user_text": record.user_text,
            "reply_text": plain_reply,
            "reply_source": record.reply_source,
            "spoken": record.spoken,
            "turn_complete": turn_complete,
            "audio_path": record.audio_path,
            "audio_url": audio_url,
            "audio_spectrum_url": f"{audio_url}/spectrum" if audio_url else None,
            "audio_duration_ms": audio_duration_ms,
            "audio_segments": audio_segments,
            "tts_provider": record.tts_provider,
            "tts_detail": record.tts_detail,
            "tts_seg_count": len(audio_segments),
            "tts_first_seg_ms": int(getattr(record, "tts_first_segment_ms", 0) or 0),
            "tts_total_synth_ms": int(getattr(record, "tts_total_synth_ms", 0) or 0),
            "tts_concat_used": bool(getattr(record, "tts_concat_used", False)),
            "orb_state": OrbDisplayState.IDLE.value if turn_complete else OrbDisplayState.THINKING.value,
        }
        with self._lock:
            self._last_audio_url = audio_url
            self._tts_duration_ms = audio_duration_ms
            self._subtitle = plain_reply
            self._caption_user = record.user_text
            self._caption_ai = plain_reply
            self._last_turn_source = record.reply_source
            self._turn_complete = turn_complete
            if turn_complete and not self._turn_complete_reason:
                self._turn_complete_reason = "reply_complete"
            self._history.appendleft(item)
        self._log(
            "INFO",
            (
                f"[OneBot->TTS 完成] source={record.reply_source}, tts={record.tts_provider}, "
                f"audio={audio_url or 'none'}, seg={len(audio_segments)}, "
                f"first_ms={item['tts_first_seg_ms']}, synth_ms={item['tts_total_synth_ms']}, "
                f"concat={item['tts_concat_used']}"
            ),
        )
        return item

    def run_audio_turn(
        self,
        wav_bytes: bytes,
        *,
        play_on_host_speaker: bool | None = None,
    ) -> dict[str, Any]:
        """Persist & transcribe uploaded PCM WAV audio via host STT and execute a normal chat turn."""
        self.set_preview_orb_state(
            "thinking",
            "正在识别语音…",
            user_text="",
            turn_source="stt_pending",
        )
        wav_info = None
        try:
            wav_info = inspect_wav_bytes(wav_bytes, strict=False)
        except ValueError:
            wav_info = None

        saved_path = save_asr_debug_wav(wav_bytes, self.asr_debug_dir, info=wav_info)

        stt = transcribe_wav_bytes(wav_bytes, secrets_file=self.secrets_path)
        raw_recognized = stt.text.strip()
        stt_culture = os.environ.get("LX04_STT_CULTURE", "zh-CN").strip() or "zh-CN"
        recognized = filter_zh_stt_text(raw_recognized, culture=stt_culture)
        rejected_latin = raw_recognized if (raw_recognized and not recognized) else ""
        effective_info = stt.wav_info or wav_info
        peak_val = effective_info.peak if effective_info else -1
        rms_val = round(effective_info.rms, 1) if effective_info else -1.0
        zcr_val = round(effective_info.zcr_mean, 3) if effective_info else -1.0
        sr_val = effective_info.framerate if effective_info else -1
        ch_val = effective_info.nchannels if effective_info else -1
        sw_val = effective_info.sampwidth if effective_info else -1
        dur_val = effective_info.duration_ms if effective_info else -1
        saved_rel = str(saved_path) if saved_path is not None else ""

        stt_log_line = (
            f"[Host STT/{stt.provider}] {stt.elapsed_ms}ms bytes={len(wav_bytes)} "
            f"peak={peak_val} rms={rms_val} zcr={zcr_val} sr={sr_val} ch={ch_val} sw={sw_val} "
            f"dur_ms={dur_val} gain={stt.gain:.1f}x p2={int(stt.second_pass)} "
            f"detail={stt.detail or '-'} saved={saved_rel} text={recognized!r}"
        )
        if rejected_latin:
            stt_log_line += f" rejected_latin={rejected_latin!r}"
        self._log("INFO", stt_log_line)
        logger.info("%s", stt_log_line)
        print(stt_log_line, flush=True)

        if not recognized:
            self.set_preview_orb_state(
                "error",
                "没听清，请再说一次",
                user_text="",
                turn_source="stt_empty",
            )
            return {
                "time": _now_iso(),
                "handled": False,
                "conversation_mode": self.config.conversation.mode,
                "user_text": "",
                "reply_text": "没听清，请再说一次",
                "reply_source": "stt_empty",
                "spoken": False,
                "audio_path": None,
                "audio_url": None,
                "tts_provider": "",
                "tts_detail": "",
                "stt_provider": stt.provider,
                "stt_ms": stt.elapsed_ms,
                "asr_debug_path": saved_rel or None,
                "orb_state": OrbDisplayState.ERROR.value,
            }

        think_label = self._thinking_label()
        self.set_preview_orb_state(
            "thinking",
            think_label,
            user_text=recognized,
            turn_source="stt_ok",
            thinking_stage="waiting_agent",
            thinking_detail=think_label,
            keep_orb=True,
        )
        res = self.run_text_turn(recognized, play_on_host_speaker=play_on_host_speaker)
        res["stt_provider"] = stt.provider
        res["stt_ms"] = stt.elapsed_ms
        if saved_rel:
            res["asr_debug_path"] = saved_rel
        return res

    def _submit_realtime_text_turn(
        self,
        cleaned: str,
        *,
        play_on_host_speaker: bool | None = None,
    ) -> dict[str, Any]:
        cfg = self.config
        mode = ConversationMode.REALTIME_VOICE
        rt = create_realtime_backend(cfg.realtime, secrets_file=self.secrets_path)
        info = asyncio.run(rt.describe())
        if not info.implemented or not hasattr(rt, "submit_text_turn"):
            self._log("INFO", f"[模式 3 双向实时语音] 接口占位：{info.provider}")
            return {
                "handled": False,
                "conversation_mode": mode.value,
                "user_text": cleaned,
                "reply_text": (
                    f"当前为「双向实时语音后端」模式（{info.provider}），该模式对话本身不走 OneBot。"
                    "云厂商实流仍为占位；PC 可将 realtime.provider 设为 local_loopback 做文字回环联调。"
                ),
                "reply_source": f"realtime_stub:{info.provider}",
                "audio_url": None,
                "tts_provider": "",
                "orb_state": OrbDisplayState.IDLE.value,
            }

        async def _execute() -> tuple[str, str | None, str, str]:
            raw_reply = await rt.submit_text_turn(cleaned)  # type: ignore[attr-defined]
            reply = markdown_to_speaker_plain(raw_reply) or str(raw_reply or "").strip()
            tts_cfg = cfg.tts
            if play_on_host_speaker is not None:
                tts_cfg = replace(tts_cfg, play_audio=bool(play_on_host_speaker))
            tts = create_tts_provider(tts_cfg, secrets_file=self.secrets_path)
            spoken = await tts.speak(reply)
            audio_path = spoken.audio_path if spoken else None
            return reply, audio_path, (spoken.provider if spoken else ""), (spoken.detail if spoken else "")

        reply_text, audio_path, tts_provider, tts_detail = asyncio.run(_execute())
        asyncio.run(rt.close_session())
        audio_url = f"/api/audio/{Path(audio_path).name}" if audio_path else None
        item = {
            "time": _now_iso(),
            "handled": True,
            "conversation_mode": mode.value,
            "user_text": cleaned,
            "reply_text": reply_text,
            "reply_source": f"realtime:{info.provider}",
            "spoken": True,
            "audio_path": audio_path,
            "audio_url": audio_url,
            "tts_provider": tts_provider,
            "tts_detail": tts_detail,
            "orb_state": OrbDisplayState.IDLE.value,
        }
        with self._lock:
            self._last_audio_url = audio_url
            self._subtitle = reply_text
            self._caption_user = cleaned
            self._caption_ai = reply_text
            self._last_turn_source = f"realtime:{info.provider}"
            self._history.appendleft(item)
        self._log(
            "INFO",
            f"[Mode3-loopback->TTS 完成] provider={info.provider}, tts={tts_provider}, audio={audio_url or 'none'}",
        )
        return item

    def preview_tts_sample(self, text: str = "你好，小爱触屏音箱语音播报测试正常。") -> dict[str, Any]:
        plain_text = markdown_to_speaker_plain(text) or (text or "").strip()
        tts = create_tts_provider(self.config.tts, secrets_file=self.secrets_path)
        res = asyncio.run(tts.speak(plain_text))
        audio_url = f"/api/audio/{Path(res.audio_path).name}" if (res and res.audio_path) else None
        with self._lock:
            self._last_audio_url = audio_url
        self._log("INFO", f"TTS 试听完成：{res.provider if res else 'unknown'} ({audio_url})")
        return {
            "ok": True,
            "text": plain_text,
            "provider": res.provider if res else self.config.tts.provider,
            "audio_path": res.audio_path if res else None,
            "audio_url": audio_url,
            "played_locally": res.played_locally if res else False,
            "fallback_used": res.fallback_used if res else False,
            "detail": res.detail if res else "",
        }

    def get_status_dashboard_data(self) -> dict[str, Any]:
        """Load extra-capability coding/quota dashboard data (separate from Basic Settings)."""
        local_override = Path("config/status.local.json")
        configured_path = Path(self.config.web.status_data_file)
        chosen = local_override if local_override.is_file() else configured_path
        data: dict[str, Any] = {}
        if chosen.is_file():
            try:
                loaded = json.loads(chosen.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, json.JSONDecodeError) as exc:
                self._log("WARN", f"读取状态页数据失败：{exc}")

        plugins = [
            {
                "plugin_id": m.plugin_id,
                "name": m.name,
                "platform": m.platform,
                "status": m.status,
                "default_target": m.default_target.value,
                "supported_targets": [t.value for t in m.supported_targets],
                "description": m.description,
            }
            for m in load_plugin_manifests(self.plugins_dir)
        ]

        data.setdefault("schema_version", 1)
        data["loaded_from"] = str(chosen)
        data["live_bridge"] = {
            "app_version": __version__,
            "device_name": self.config.device.device_name,
            "target_model": self.config.device.expected_model,
            "firmware_target": self.config.device.firmware_target,
            "conversation_mode": self.config.conversation.mode,
            "onebot_mode": self.config.onebot.mode,
            "tts_provider": self.config.tts.provider,
            "recent_turn_count": len(self._history),
        }
        data["plugins"] = plugins
        return data

    def _get_reply_router(self) -> JevReplyRouter:
        with self._lock:
            if self._reply_router is None:
                self._reply_router = JevReplyRouter(
                    self.config.reply_router, secrets_file=self.secrets_path
                )
            elif self._reply_router.config != self.config.reply_router:
                self._reply_router.update_config(self.config.reply_router)
            return self._reply_router

    def set_reply_router(self, router: JevReplyRouter) -> None:
        """Replace reply router instance (primarily for offline/mocked testing)."""
        with self._lock:
            self._reply_router = router

    def _reply_router_settings_dict(self, *, check_key_when_disabled: bool = False) -> dict[str, Any]:
        cfg = self.config.reply_router
        router = self._get_reply_router()
        if cfg.enabled or check_key_when_disabled:
            has_key = bool(router.has_api_key())
        else:
            has_key = False
        return {
            "enabled": bool(cfg.enabled),
            "active": bool(cfg.enabled and has_key),
            "provider": cfg.provider,
            "endpoint_url": cfg.endpoint_url,
            "model": cfg.model,
            "timeout_ms": int(cfg.timeout_ms),
            "min_confidence": float(cfg.min_confidence),
            "has_api_key": has_key,
        }

    def classify_reply_route(self, user_text: str = "") -> dict[str, Any]:
        """Classify user text into fast_reply / filler_then_deep / silent_think (secret-free)."""
        router = self._get_reply_router()
        decision = router.classify(user_text)
        res = decision.to_dict()
        res["ok"] = True
        res["enabled"] = bool(router.config.enabled)
        res["active"] = bool(
            router.config.enabled and decision.degrade_reason not in {"disabled", "no_key"}
        )
        return res

    def prepare_early_filler(
        self,
        user_text: str = "",
        *,
        salt: int = 0,
        phrase: str | None = None,
    ) -> dict[str, Any]:
        """Return a cached (or lazily synthesized) short filler WAV URL without touching orb state.

        Always synthesizes with ``play_audio=False`` (disk cache only; never plays on PC speakers).
        """
        with self._lock:
            cfg = self.config
            ef = cfg.early_feedback
            tts_cfg = cfg.tts
        if not ef.enabled or not ef.speak_filler:
            return {
                "ok": True,
                "early_filler": True,
                "enabled": False,
                "phrase": "",
                "audio_url": None,
                "audio_duration_ms": 0,
                "duration_ms": 0,
                "provider": "",
                "cached": False,
                "min_expected_wait_ms": int(ef.min_expected_wait_ms),
            }
        chosen = (phrase or "").strip() or pick_filler_phrase(user_text, ef.filler_phrases, salt=salt)
        if not chosen:
            return {
                "ok": True,
                "early_filler": True,
                "enabled": False,
                "phrase": "",
                "audio_url": None,
                "audio_duration_ms": 0,
                "duration_ms": 0,
                "provider": "",
                "cached": False,
                "min_expected_wait_ms": int(ef.min_expected_wait_ms),
            }
        cache = self._get_early_filler_cache()
        clip = cache.get_or_synthesize(chosen, tts_config=tts_cfg)
        if clip is None:
            return {
                "ok": False,
                "early_filler": True,
                "enabled": True,
                "phrase": chosen,
                "audio_url": None,
                "audio_duration_ms": 0,
                "duration_ms": 0,
                "provider": "",
                "cached": False,
                "min_expected_wait_ms": int(ef.min_expected_wait_ms),
            }
        return {
            "ok": True,
            "early_filler": True,
            "enabled": True,
            "phrase": clip.phrase,
            "audio_url": clip.audio_url,
            "audio_spectrum_url": f"{clip.audio_url}/spectrum",
            "audio_path": str(clip.wav_path) if clip.wav_path else None,
            "audio_duration_ms": clip.duration_ms,
            "duration_ms": clip.duration_ms,
            "provider": clip.provider,
            "cached": clip.cached,
            "min_expected_wait_ms": int(ef.min_expected_wait_ms),
        }

    def resolve_audio_file(self, filename: str) -> Path | None:
        safe_name = Path(filename).name
        if safe_name != filename or not safe_name:
            return None
        candidate = Path(self.config.tts.output_dir) / safe_name
        if candidate.is_file():
            return candidate
        if is_early_filler_audio_url(safe_name):
            filler_candidate = Path(self.config.tts.output_dir) / "early_filler" / safe_name
            if filler_candidate.is_file():
                return filler_candidate
        return None

    # ==================== Official PhoneBox Public-API Integration ====================

    @staticmethod
    def _guess_lan_ip() -> str:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.168.1.1", 80))
                ip = s.getsockname()[0]
                if ip and not ip.startswith("127."):
                    return ip
        except OSError:
            pass
        return "127.0.0.1"

    def resolve_public_base_url(
        self,
        *,
        request_host: str | None = None,
        override_url: str | None = None,
    ) -> str:
        if override_url and override_url.strip():
            return override_url.strip().rstrip("/")
        if self.config.phonebox.public_base_url:
            return self.config.phonebox.public_base_url.rstrip("/")
        if request_host and request_host.strip():
            host = request_host.strip()
            if not host.startswith(("http://", "https://")):
                return f"http://{host}".rstrip("/")
            return host.rstrip("/")
        ip = self._guess_lan_ip()
        return f"http://{ip}:{self.config.web.port}"

    # ==================== Self-Hosted Pet Assets & Optional Legacy DSH Bridge ====================

    def _inspect_self_hosted_pet_assets(self, character: str | None = None) -> dict[str, Any]:
        from lx04_onebot.phonebox.dsh_pet import PET_CHARACTERS, normalize_pet_character

        character = normalize_pet_character(character)
        assets_dir = Path(PET_CHARACTERS[character]["assets_dir"]) / "webm"
        expected = list_self_hosted_asset_files(character)
        present: list[str] = []
        missing: list[str] = []
        total_bytes = 0
        for name in expected:
            fp = assets_dir / name
            if fp.is_file():
                present.append(name)
                total_bytes += fp.stat().st_size
            else:
                missing.append(name)
        return {
            "version": PET_CHARACTERS[character]["version"],
            "assets_ready": len(missing) == 0,
            "assets_count": len(present),
            "expected_count": len(expected),
            "assets_total_bytes": total_bytes,
            "assets_missing": missing,
        }

    def _should_sync_dsh_pet(self) -> bool:
        pb = self.config.phonebox
        if not pb.dsh_pet_bridge_enabled:
            return False
        if not (pb.dsh_pet_upstream_url or "").strip():
            return False
        return bool(pb.dsh_pet_sync_work_status)

    def sync_orb_state_to_dsh_pet(
        self,
        orb_state: str | None = None,
        *,
        subtitle: str | None = None,
        thinking_stage: str | None = None,
        thinking_detail: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Optional opt-in bridge: push an orb state onto an external local dsh-pet (OFF by default)."""
        with self._lock:
            pb = self.config.phonebox
            eff_state = orb_state if orb_state is not None else self._orb_state.value
            eff_sub = subtitle if subtitle is not None else self._subtitle
            eff_stage = thinking_stage if thinking_stage is not None else self._thinking_stage
            eff_detail = thinking_detail if thinking_detail is not None else self._thinking_detail

        if not pb.dsh_pet_bridge_enabled or not (pb.dsh_pet_upstream_url or "").strip():
            return {
                "ok": False,
                "disabled": True,
                "orb_state": eff_state,
                "error": "Optional external DSH/dsh-pet bridge is disabled by default; self-hosted pet polls /api/orb directly.",
            }

        mapped = map_orb_state_to_dsh_pet(
            eff_state,
            subtitle=eff_sub,
            thinking_stage=eff_stage,
            thinking_detail=eff_detail,
        )
        sig = (
            pb.dsh_pet_upstream_url,
            pb.dsh_pet_pet_id,
            mapped.action,
            mapped.work_status,
            mapped.task,
        )
        with self._lock:
            if not force and self._dsh_pet_last_sig == sig:
                return {**self._dsh_pet_last_sync, "skipped_duplicate": True}

        client = DshPetClient(pb.dsh_pet_upstream_url, timeout=1.5)
        res = client.sync_orb_state(
            eff_state,
            subtitle=eff_sub,
            thinking_stage=eff_stage,
            thinking_detail=eff_detail,
            pet_id=pb.dsh_pet_pet_id,
        )
        with self._lock:
            self._dsh_pet_last_sync = res
            if res.get("ok"):
                self._dsh_pet_last_sig = sig
        return res

    def _schedule_dsh_pet_state_sync(
        self,
        orb_state: str,
        *,
        subtitle: str = "",
        thinking_stage: str = "",
        thinking_detail: str = "",
    ) -> None:
        """Coalesce and asynchronously push orb states to optional external dsh-pet bridge (OFF by default)."""
        if not self._should_sync_dsh_pet():
            return
        with self._lock:
            self._dsh_pet_pending = (orb_state, subtitle, thinking_stage, thinking_detail)
            if self._dsh_pet_worker_running:
                return
            self._dsh_pet_worker_running = True

        def _worker() -> None:
            while True:
                with self._lock:
                    item = self._dsh_pet_pending
                    self._dsh_pet_pending = None
                    if item is None:
                        self._dsh_pet_worker_running = False
                        return
                st, sub, stage, detail = item
                try:
                    self.sync_orb_state_to_dsh_pet(
                        st,
                        subtitle=sub,
                        thinking_stage=stage,
                        thinking_detail=detail,
                    )
                except Exception:
                    pass

        threading.Thread(target=_worker, name="lx04-dsh-pet-sync", daemon=True).start()

    def get_dsh_pet_status(self, *, request_host: str | None = None) -> dict[str, Any]:
        pb = self.config.phonebox
        base = self.resolve_public_base_url(request_host=request_host)
        character = normalize_pet_character(pb.dsh_pet_character)
        assets = self._inspect_self_hosted_pet_assets(character)
        bridge_enabled = bool(pb.dsh_pet_bridge_enabled and (pb.dsh_pet_upstream_url or "").strip())
        if bridge_enabled:
            probe = DshPetClient(pb.dsh_pet_upstream_url, timeout=1.5).probe()
        else:
            probe = {
                "reachable": bool(assets["assets_ready"]),
                "mode": "self_hosted",
                "assets_count": assets["assets_count"],
                "expected_count": assets["expected_count"],
                "assets_total_bytes": assets["assets_total_bytes"],
                "error": "" if assets["assets_ready"] else "missing self-hosted pet clips",
            }
        with self._lock:
            last_sync = dict(self._dsh_pet_last_sync)
        from lx04_onebot.phonebox.dsh_pet import PET_CHARACTERS

        assets_prefix = str(PET_CHARACTERS[character]["static_prefix"])
        return {
            "mode": "self_hosted",
            "bridge_enabled": bridge_enabled,
            "character": character,
            "config": {
                "dsh_pet_page_id": pb.dsh_pet_page_id,
                "dsh_pet_page_title": pb.dsh_pet_page_title,
                "dsh_pet_page_icon": pb.dsh_pet_page_icon,
                "dsh_pet_character": character,
                "dsh_pet_bridge_enabled": pb.dsh_pet_bridge_enabled,
                "dsh_pet_upstream_url": pb.dsh_pet_upstream_url,
                "dsh_pet_pet_id": pb.dsh_pet_pet_id,
                "dsh_pet_sync_work_status": pb.dsh_pet_sync_work_status,
                "active_for_wake": pb.orb_page_id == pb.dsh_pet_page_id,
            },
            "assets": assets,
            "assets_base_url": f"{base}{assets_prefix}",
            "proxy_base_url": f"{base}/api/dsh-pet/proxy/dsh-pet-7340" if bridge_enabled else "",
            "preview_url": with_pet_character_query(f"{base}/phonebox/dsh-pet", character),
            "widget_url": with_pet_character_query(
                f"{base}/phonebox/dsh-pet-widget?home={pb.home_page}",
                character,
            ),
            "caption_widget_url": f"{base}/phonebox/caption-widget?home={pb.home_page}",
            "probe": probe,
            "last_sync": last_sync,
        }

    def proxy_dsh_pet(
        self,
        method: str,
        rel_path: str,
        *,
        query_string: str = "",
        body: bytes = b"",
    ) -> DshPetProxyResult:
        pb = self.config.phonebox
        if not pb.dsh_pet_bridge_enabled or not (pb.dsh_pet_upstream_url or "").strip():
            return DshPetProxyResult(
                status=404,
                body=json.dumps(
                    {
                        "ok": False,
                        "disabled": True,
                        "error": (
                            "Legacy dsh-pet reverse proxy is disabled by default; "
                            "use self-hosted /phonebox/dsh-pet and /static/dsh-pet-assets/webm/."
                        ),
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
                content_type="application/json; charset=utf-8",
                cache_control="no-store",
            )
        return proxy_dsh_pet_request(
            pb.dsh_pet_upstream_url,
            method,
            rel_path,
            query_string=query_string,
            body=body,
        )

    def get_phonebox_status(self, *, request_host: str | None = None) -> dict[str, Any]:
        pb = self.config.phonebox
        client = PhoneBoxClient(pb.agent_url, timeout=2.0)
        probe = client.probe(orb_page_id=pb.orb_page_id, dsh_pet_page_id=pb.dsh_pet_page_id)
        base = self.resolve_public_base_url(request_host=request_host)

        seen_ids: set[str] = set()
        wake_options: list[dict[str, Any]] = []
        for preset in (
            {
                "id": DEFAULT_ORB_PAGE_ID,
                "title": pb.orb_page_title or "老爱桌宠",
                "icon": pb.orb_page_icon or "⚪",
                "kind": "orb",
                "installed": bool(probe.get("default_orb_page_installed")),
            },
            {
                "id": pb.dsh_pet_page_id or DEFAULT_DSH_PET_PAGE_ID,
                "title": pb.dsh_pet_page_title or "老爱桌宠",
                "icon": pb.dsh_pet_page_icon or "🐾",
                "kind": "dsh_pet",
                "installed": bool(probe.get("dsh_pet_page_installed")),
            },
        ):
            if preset["id"] not in seen_ids:
                seen_ids.add(preset["id"])
                wake_options.append(preset)
        for item in probe.get("page_items") or []:
            pid = str(item.get("id") or "").strip()
            if not pid or pid in seen_ids or not item.get("enabled", True):
                continue
            seen_ids.add(pid)
            wake_options.append(
                {
                    "id": pid,
                    "title": str(item.get("title") or pid),
                    "icon": str(item.get("icon") or ""),
                    "kind": "phonebox",
                    "installed": True,
                }
            )

        return {
            "config": asdict(pb),
            "lx04_base_url": base,
            "orb_page_url": f"{base}/phonebox/orb?home={pb.home_page}",
            "dsh_pet_page_url": with_pet_character_query(
                f"{base}/phonebox/dsh-pet?home={pb.home_page}",
                pb.dsh_pet_character,
            ),
            "dsh_pet_widget_url": with_pet_character_query(
                f"{base}/phonebox/dsh-pet-widget?home={pb.home_page}",
                pb.dsh_pet_character,
            ),
            "dsh_pet_assets_url": f"{base}{DSH_PET_ASSETS_STATIC_PREFIX}",
            "dsh_pet_character": normalize_pet_character(pb.dsh_pet_character),
            "dsh_pet_bridge_enabled": bool(pb.dsh_pet_bridge_enabled),
            "dsh_pet_proxy_url": (
                f"{base}/api/dsh-pet/proxy/dsh-pet-7340" if pb.dsh_pet_bridge_enabled else ""
            ),
            "admin_settings_url": f"{base}/phonebox/settings",
            "phonebox_admin_url": f"{pb.agent_url}/settings",
            "web_port": self.config.web.port,
            "phonebox_reserved_port": PHONEBOX_RESERVED_PORT,
            "port_conflict": self.config.web.port == PHONEBOX_RESERVED_PORT,
            "wake_page_options": wake_options,
            "probe": probe,
        }

    def _current_aora_display_dict(self) -> dict[str, str]:
        disp = self.config.display
        return {
            "aora_character": disp.aora_character,
            "aora_style": disp.aora_style,
            "aora_variant": disp.aora_variant,
            "aora_color": disp.aora_color,
            "aora_face": disp.aora_face,
        }

    def _current_desktop_background_dict(self) -> dict[str, str]:
        pb = self.config.phonebox
        return {
            "desktop_bg_type": pb.desktop_bg_type or "solid",
            "desktop_bg_color": pb.desktop_bg_color or DEFAULT_DESKTOP_BG_COLOR,
            "desktop_bg_gradient": pb.desktop_bg_gradient or DEFAULT_DESKTOP_BG_GRADIENT,
            "desktop_bg_image_url": pb.desktop_bg_image_url or "",
        }

    def get_phonebox_page_bundle(
        self,
        *,
        request_host: str | None = None,
        public_base_url: str | None = None,
        use_url_widget: bool = False,
        page_kind: str = "orb",
    ) -> dict[str, Any]:
        pb = self.config.phonebox
        aora_disp = self._current_aora_display_dict()
        bg_cfg = self._current_desktop_background_dict()
        base = self.resolve_public_base_url(request_host=request_host, override_url=public_base_url)
        kind = (page_kind or "orb").strip().lower()
        orb_id = (
            DEFAULT_ORB_PAGE_ID
            if pb.orb_page_id == pb.dsh_pet_page_id
            else (pb.orb_page_id or DEFAULT_ORB_PAGE_ID)
        )
        dsh_id = pb.dsh_pet_page_id or DEFAULT_DSH_PET_PAGE_ID

        orb_page = build_orb_page_config(
            base,
            page_id=orb_id,
            title=pb.orb_page_title,
            icon=pb.orb_page_icon,
            home_page=pb.home_page,
            idle_return_seconds=pb.idle_return_seconds,
            use_url_widget=use_url_widget,
            display_config=aora_disp,
            background_config=bg_cfg,
        )
        pet_character = normalize_pet_character(pb.dsh_pet_character)
        dsh_page = build_dsh_pet_page_config(
            base,
            page_id=dsh_id,
            title=pb.dsh_pet_page_title,
            icon=pb.dsh_pet_page_icon,
            pet_id=pb.dsh_pet_pet_id,
            home_page=pb.home_page,
            idle_return_seconds=pb.idle_return_seconds,
            use_url_widget=use_url_widget,
            background_config=bg_cfg,
            character=pet_character,
        )

        if kind in {"dsh_pet", "dsh-pet", "pet"}:
            bundle = {"phonebox": "pages", "version": 1, "pages": [dsh_page]}
            pet_snippet = build_custom_html_dsh_pet_widget_snippet(
                base,
                pet_id=pb.dsh_pet_pet_id,
                home_page=pb.home_page,
                background_config=bg_cfg,
                character=pet_character,
            )
            caption_snippet = build_custom_html_caption_widget_snippet(
                base,
                home_page=pb.home_page,
                idle_return_seconds=pb.idle_return_seconds,
                background_config=bg_cfg,
            )
            return {
                "page_kind": "dsh_pet",
                "bundle": bundle,
                "page": dsh_page,
                "custom_html": pet_snippet,
                "caption_custom_html": caption_snippet,
                "dsh_pet_page_url": with_pet_character_query(
                    f"{base}/phonebox/dsh-pet?home={pb.home_page}",
                    pet_character,
                ),
                "dsh_pet_widget_url": with_pet_character_query(
                    f"{base}/phonebox/dsh-pet-widget?home={pb.home_page}",
                    pet_character,
                ),
                "admin_settings_url": f"{base}/phonebox/settings",
            }

        if kind == "all":
            bundle = {"phonebox": "pages", "version": 1, "pages": [orb_page, dsh_page]}
            snippet = build_custom_html_orb_snippet(
                base,
                home_page=pb.home_page,
                idle_return_seconds=pb.idle_return_seconds,
                display_config=aora_disp,
                background_config=bg_cfg,
            )
            return {
                "page_kind": "all",
                "bundle": bundle,
                "pages": [orb_page, dsh_page],
                "custom_html": snippet,
                "orb_page_url": f"{base}/phonebox/orb?home={pb.home_page}",
                "dsh_pet_page_url": with_pet_character_query(
                    f"{base}/phonebox/dsh-pet?home={pb.home_page}",
                    pet_character,
                ),
                "admin_settings_url": f"{base}/phonebox/settings",
            }

        bundle = build_exportable_pages_bundle(
            base,
            page_id=orb_id,
            title=pb.orb_page_title,
            icon=pb.orb_page_icon,
            home_page=pb.home_page,
            idle_return_seconds=pb.idle_return_seconds,
            use_url_widget=use_url_widget,
            display_config=aora_disp,
            background_config=bg_cfg,
        )
        snippet = build_custom_html_orb_snippet(
            base,
            home_page=pb.home_page,
            idle_return_seconds=pb.idle_return_seconds,
            display_config=aora_disp,
            background_config=bg_cfg,
        )
        return {
            "page_kind": "orb",
            "bundle": bundle,
            "page": orb_page,
            "custom_html": snippet,
            "orb_page_url": f"{base}/phonebox/orb?home={pb.home_page}",
            "admin_settings_url": f"{base}/phonebox/settings",
        }

    def update_phonebox_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            pb = self.config.phonebox
            new_pb = replace(
                pb,
                enabled=bool(payload.get("enabled", pb.enabled)),
                agent_url=str(payload.get("agent_url", pb.agent_url)).strip().rstrip("/") or pb.agent_url,
                orb_page_id=str(payload.get("orb_page_id", pb.orb_page_id)).strip() or pb.orb_page_id,
                orb_page_title=str(payload.get("orb_page_title", pb.orb_page_title)).strip() or pb.orb_page_title,
                orb_page_icon=str(payload.get("orb_page_icon", pb.orb_page_icon)).strip() or pb.orb_page_icon,
                home_page=str(payload.get("home_page", pb.home_page)).strip() or pb.home_page,
                idle_return_seconds=int(payload.get("idle_return_seconds", pb.idle_return_seconds)),
                public_base_url=str(payload.get("public_base_url", pb.public_base_url)).strip().rstrip("/"),
                dsh_pet_page_id=str(payload.get("dsh_pet_page_id", pb.dsh_pet_page_id)).strip()
                or pb.dsh_pet_page_id,
                dsh_pet_page_title=str(payload.get("dsh_pet_page_title", pb.dsh_pet_page_title)).strip()
                or pb.dsh_pet_page_title,
                dsh_pet_page_icon=str(payload.get("dsh_pet_page_icon", pb.dsh_pet_page_icon)).strip()
                or pb.dsh_pet_page_icon,
                dsh_pet_character=(
                    normalize_pet_character(str(payload["dsh_pet_character"]))
                    if "dsh_pet_character" in payload
                    else pb.dsh_pet_character
                ),
                dsh_pet_bridge_enabled=bool(
                    payload.get("dsh_pet_bridge_enabled", pb.dsh_pet_bridge_enabled)
                ),
                dsh_pet_upstream_url=(
                    str(payload["dsh_pet_upstream_url"]).strip().rstrip("/")
                    if "dsh_pet_upstream_url" in payload
                    else pb.dsh_pet_upstream_url
                ),
                dsh_pet_pet_id=str(payload.get("dsh_pet_pet_id", pb.dsh_pet_pet_id)).strip()
                or pb.dsh_pet_pet_id,
                dsh_pet_sync_work_status=bool(
                    payload.get("dsh_pet_sync_work_status", pb.dsh_pet_sync_work_status)
                ),
                desktop_bg_type=str(
                    payload.get("desktop_bg_type", pb.desktop_bg_type)
                ).strip().lower()
                or pb.desktop_bg_type,
                desktop_bg_color=str(
                    payload.get("desktop_bg_color", pb.desktop_bg_color)
                ).strip()
                or pb.desktop_bg_color,
                desktop_bg_gradient=str(
                    payload.get("desktop_bg_gradient", pb.desktop_bg_gradient)
                ).strip()
                or pb.desktop_bg_gradient,
                desktop_bg_image_url=(
                    str(payload["desktop_bg_image_url"]).strip()
                    if "desktop_bg_image_url" in payload
                    else pb.desktop_bg_image_url
                ),
            )
            new_cfg = replace(self.config, phonebox=new_pb)
            validate_config(new_cfg)
            save_config_toml(new_cfg, self.local_config_path)
            self.config = new_cfg
            self._phonebox_instant_switch_cache.clear()
            self._log(
                "INFO",
                f"PhoneBox 集成配置已更新（agent={new_pb.agent_url}, wake_page={new_pb.orb_page_id}, dsh_pet={new_pb.dsh_pet_page_id}, idle={new_pb.idle_return_seconds}s）",
            )
            self._schedule_device_config_sync("phonebox_updated")
            return asdict(new_pb)

    def install_phonebox_page(
        self,
        *,
        request_host: str | None = None,
        agent_url: str | None = None,
        public_base_url: str | None = None,
        page_id: str | None = None,
        title: str | None = None,
        icon: str | None = None,
        home_page: str | None = None,
        idle_return_seconds: int | None = None,
        use_url_widget: bool = False,
        include_admin_page: bool = True,
        target: str | None = None,
        include_orb_page: bool | None = None,
        include_dsh_pet_page: bool | None = None,
        dsh_pet_page_id: str | None = None,
        dsh_pet_title: str | None = None,
        dsh_pet_icon: str | None = None,
        dsh_pet_pet_id: str | None = None,
        include_dsh_pet_caption: bool = False,
        retire_other_companion_pages: bool | None = None,
    ) -> dict[str, Any]:
        pb = self.config.phonebox
        eff_agent = (agent_url or pb.agent_url).strip().rstrip("/")
        eff_base = self.resolve_public_base_url(request_host=request_host, override_url=public_base_url)
        eff_dsh_id = (dsh_pet_page_id or pb.dsh_pet_page_id).strip() or DEFAULT_DSH_PET_PAGE_ID
        # PhoneBox 用户可见标题统一为「老爱桌宠」；形象内容由 aora / dsh-pet / character 决定。
        desktop_title = (
            (title or dsh_pet_title or pb.dsh_pet_page_title or pb.orb_page_title or DEFAULT_DESKTOP_PAGE_TITLE)
            .strip()
            or DEFAULT_DESKTOP_PAGE_TITLE
        )
        eff_dsh_title = desktop_title
        eff_dsh_icon = (dsh_pet_icon or pb.dsh_pet_page_icon).strip() or pb.dsh_pet_page_icon
        eff_pet_id = (dsh_pet_pet_id or pb.dsh_pet_pet_id).strip() or pb.dsh_pet_pet_id

        norm_target = (target or "").strip().lower()
        wake_is_pet = (pb.orb_page_id or "").strip() == eff_dsh_id
        if include_orb_page is None and include_dsh_pet_page is None:
            if norm_target in {"desktop", "active", "face"}:
                # Settings「写入音箱桌面」：只写当前选中的一个形象页。
                inc_orb, inc_dsh = (False, True) if wake_is_pet else (True, False)
            elif norm_target in {"all", "both"}:
                # Product rule: one desktop face page in PhoneBox. "all" now means
                # the active wake face (legacy dual-page install is no longer the default).
                inc_orb, inc_dsh = (False, True) if wake_is_pet else (True, False)
            elif norm_target in {"dsh_pet", "dsh-pet", "pet"}:
                inc_orb, inc_dsh = False, True
            elif norm_target == "orb":
                inc_orb, inc_dsh = True, False
            elif page_id and page_id.strip() == eff_dsh_id and eff_dsh_id != DEFAULT_ORB_PAGE_ID:
                inc_orb, inc_dsh = False, True
            elif not norm_target:
                # Bare install follows the configured wake page.
                inc_orb, inc_dsh = (False, True) if wake_is_pet else (True, False)
            else:
                inc_orb, inc_dsh = True, False
        else:
            inc_orb = bool(include_orb_page)
            inc_dsh = bool(include_dsh_pet_page)

        # Never overwrite the dsh-pet page with the Aora orb page when orb_page_id currently points to dsh-pet.
        default_orb_target = (
            DEFAULT_ORB_PAGE_ID if pb.orb_page_id == eff_dsh_id else (pb.orb_page_id or DEFAULT_ORB_PAGE_ID)
        )
        eff_orb_id = (page_id or default_orb_target).strip() or DEFAULT_ORB_PAGE_ID
        if inc_orb and inc_dsh and eff_orb_id == eff_dsh_id:
            eff_orb_id = DEFAULT_ORB_PAGE_ID
        # Dual include is refused for the settings product path: keep one face only.
        if inc_orb and inc_dsh:
            if wake_is_pet:
                inc_orb, inc_dsh = False, True
            else:
                inc_orb, inc_dsh = True, False
        eff_title = desktop_title
        eff_icon = (icon or pb.orb_page_icon).strip() or pb.orb_page_icon
        if inc_dsh and not inc_orb:
            eff_icon = eff_dsh_icon
        eff_home = (home_page or pb.home_page).strip() or pb.home_page
        eff_idle = pb.idle_return_seconds if idle_return_seconds is None else int(idle_return_seconds)
        if retire_other_companion_pages is None:
            retire_other_companion_pages = True

        client = PhoneBoxClient(eff_agent, timeout=4.0)
        res = client.install_companion_pages(
            eff_base,
            include_orb_page=inc_orb,
            include_dsh_pet_page=inc_dsh,
            orb_page_id=eff_orb_id,
            orb_title=eff_title,
            orb_icon=eff_icon,
            dsh_pet_page_id=eff_dsh_id,
            dsh_pet_title=eff_dsh_title,
            dsh_pet_icon=eff_dsh_icon,
            dsh_pet_pet_id=eff_pet_id,
            dsh_pet_character=pb.dsh_pet_character,
            include_dsh_pet_caption=include_dsh_pet_caption,
            home_page=eff_home,
            idle_return_seconds=eff_idle,
            use_url_widget=use_url_widget,
            include_admin_page=include_admin_page,
            display_config=self._current_aora_display_dict(),
            background_config=self._current_desktop_background_dict(),
            retire_other_companion_pages=retire_other_companion_pages,
            extra_companion_page_ids=(pb.orb_page_id, pb.dsh_pet_page_id),
        )
        self._log("INFO", res.detail)
        data = asdict(res)
        data["installed_page_ids"] = list(res.installed_page_ids)
        data["retired_other_companion_pages"] = bool(retire_other_companion_pages)
        data["desktop_page_title"] = desktop_title
        return data

    def phonebox_goto(
        self,
        page: str,
        *,
        countdown: int = 0,
        agent_url: str | None = None,
    ) -> dict[str, Any]:
        pb = self.config.phonebox
        eff_agent = (agent_url or pb.agent_url).strip().rstrip("/")
        target = (page or pb.home_page or "1").strip()
        client = PhoneBoxClient(eff_agent, timeout=3.0)
        resp = client.goto_page(target, countdown=countdown)
        self._log("INFO", f"PhoneBox 切页：POST /api/goto/{target}?countdown={countdown}")
        return {"ok": True, "agent_url": eff_agent, "page": target, "countdown": countdown, "response": resp}

    def phonebox_device_proxy_goto(self, page: str, *, countdown: int = 0) -> dict[str, Any]:
        """PhoneBox-compatible goto on :8875, forwarding to local PhoneBox Agent (:8765)."""
        if not self.config.phonebox.enabled:
            return {"ok": False, "error": "phonebox_disabled"}
        return self.phonebox_goto(page, countdown=countdown)

    def phonebox_device_proxy_push(self, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.config.phonebox.enabled:
            return {"ok": False, "error": "phonebox_disabled"}
        pb = self.config.phonebox
        eff_agent = (pb.agent_url or "").strip().rstrip("/")
        if not eff_agent:
            return {"ok": False, "error": "phonebox_agent_url_missing"}
        client = PhoneBoxClient(eff_agent, timeout=3.0)
        resp = client.push_value(key, payload)
        return {"ok": True, "response": resp}

    def _local_agent_tool_declarations(self) -> list[dict[str, Any]]:
        la = self.config.realtime_local_agent
        if not la.enabled or not la.declare_tools:
            return []
        return [default_local_agent_tool_schema()]

    def _refresh_realtime_local_agent_executor(self) -> None:
        la = self.config.realtime_local_agent
        cfg = RealtimeLocalAgentConfig(
            enabled=bool(la.enabled),
            mode=(la.mode or "stub").strip().lower(),
            timeout_seconds=float(la.timeout_seconds),
            subprocess_argv=tuple(la.subprocess_argv),
            max_output_chars=int(la.max_output_chars),
        )
        gateway: AgentGateway | None = None
        if cfg.enabled and cfg.normalized_mode() == "onebot":
            if (self.config.onebot.mode or "").strip().lower() == "reverse_ws":
                # Reuse the persistent reverse-WS client on the runtime WS loop;
                # a fresh unstarted OneBotReverseWSClient cannot answer asks.
                gateway = _PersistentOneBotAskGateway(self)
            else:
                try:
                    gateway = create_onebot_gateway(self.config.onebot)
                except Exception:
                    gateway = None
        with self._realtime_tool_handler_lock:
            self._realtime_local_agent_executor = RealtimeLocalAgentExecutor(cfg, onebot_gateway=gateway)
            # Always install the handler so a stale device tool declaration can
            # never leave the realtime session waiting forever for a result.
            self._realtime_tool_call_handler = self._handle_realtime_tool_call
            session = self._realtime_session
        if session is not None:
            session.set_tool_call_handler(self._handle_realtime_tool_call)

    def _pop_device_pending_commands(self) -> list[dict[str, Any]]:
        with self._lock:
            out = list(self._device_pending_commands)
            self._device_pending_commands.clear()
        return out

    def _queue_device_tool_result_command(self, tool_call: RealtimeToolCall, output: str) -> None:
        cmd = {
            "type": "submit_tool_result",
            "call_id": (tool_call.call_id or "").strip(),
            "name": (tool_call.name or "").strip(),
            "output": (output or "").strip(),
            "provider": (tool_call.provider or "").strip(),
        }
        with self._lock:
            self._device_pending_commands.append(cmd)
        self._log_host_realtime_tl(
            "tool_result_queued_for_device",
            epoch=self._device_telemetry_epoch,
            tool=cmd["name"] or "-",
            callId=cmd["call_id"] or "-",
            outLen=len(cmd["output"]),
        )

    async def _submit_host_tool_result(self, tool_call: RealtimeToolCall, output: str) -> None:
        with self._lock:
            session = self._realtime_session
        if session is None:
            return
        backend = session._backend  # noqa: SLF001
        if isinstance(backend, DeviceNativeDuplexRealtimeBackend):
            self._queue_device_tool_result_command(tool_call, output)
            return
        submit = getattr(backend, "submit_tool_result", None)
        if callable(submit):
            await submit(
                call_id=(tool_call.call_id or "").strip(),
                output=output,
                name=(tool_call.name or "").strip(),
            )
            self._log_host_realtime_tl(
                "tool_result_submitted",
                epoch=self._device_telemetry_epoch,
                tool=tool_call.name or "-",
                callId=tool_call.call_id or "-",
                outLen=len((output or "").strip()),
            )

    async def _handle_realtime_tool_call(self, tool_call: RealtimeToolCall) -> None:
        executor = self._realtime_local_agent_executor
        if executor is None or not executor.enabled:
            self._log_host_realtime_tl(
                "tool_call_ignored",
                epoch=self._device_telemetry_epoch,
                tool=tool_call.name or "-",
                reason="local_agent_disabled",
            )
            if (tool_call.call_id or "").strip():
                await self._submit_host_tool_result(
                    tool_call,
                    "本地电脑 agent 未启用，请先在配置中开启 realtime_local_agent.enabled。",
                )
            return
        self._log_host_realtime_tl(
            "tool_call_start",
            epoch=self._device_telemetry_epoch,
            tool=tool_call.name or "-",
            callId=tool_call.call_id or "-",
            mode=executor._config.normalized_mode(),  # noqa: SLF001
        )
        try:
            output = await executor.execute_async(tool_call)
        except Exception as exc:
            output = f"本地 agent 执行失败（{type(exc).__name__}）。"
            self._log_host_realtime_tl(
                "tool_call_failed",
                epoch=self._device_telemetry_epoch,
                tool=tool_call.name or "-",
                errClass=type(exc).__name__,
            )
        detail = (output or "").strip()
        if detail:
            self.set_preview_orb_state(
                "thinking",
                subtitle="",
                thinking_stage="tool_result",
                thinking_detail=self._quote_truncate(detail, 120),
                keep_orb=True,
            )
        await self._submit_host_tool_result(tool_call, output)

    # ==================== Internal Host-Assist Callbacks for Speaker APK ====================
    # NOTE: These methods back /api/internal/apk/* endpoints called by the Speaker APK
    # (io.github.gundamff.lx04onebot) when fulfilling its public :8876/v1/* contract.
    # They are NOT the primary public API for AstrBot / DSH / external backends.

    def synthesize_tts_for_apk(self, text: str) -> dict[str, Any]:
        """Internal host assist: synthesize speech for Speaker APK using existing TTS config.

        Preserves the configured provider and default voice (e.g. MiMo mimo-v2.5-tts / 茉莉)
        with play_audio=False so audio is played only on the speaker's STREAM_ALARM channel.
        """
        cleaned = markdown_to_speaker_plain(text)
        if not cleaned:
            raise ValueError("缺少需要合成播报的 text 文本。")

        tts_cfg = replace(self.config.tts, play_audio=False, save_audio=True)
        tts = create_tts_provider(tts_cfg, secrets_file=self.secrets_path)
        res = asyncio.run(speak_plain_segmented(tts, cleaned, output_dir=tts_cfg.output_dir))
        if res is None or not res.audio_path:
            raise RuntimeError(
                f"TTS 合成未产出可播音频文件（provider={res.provider if res else tts_cfg.provider}）。"
            )

        audio_name = Path(res.audio_path).name
        audio_url = f"/api/audio/{audio_name}"
        audio_duration_ms = 0
        spec = self.get_audio_spectrum(audio_name)
        if spec:
            audio_duration_ms = int(spec.get("duration_ms") or 0)

        with self._lock:
            self._last_audio_url = audio_url
            self._tts_duration_ms = audio_duration_ms

        self._log(
            "INFO",
            (
                f"[APK 协助 TTS] provider={res.provider} audio={audio_url} dur_ms={audio_duration_ms} "
                f"seg={len(res.segments)} first_ms={res.first_segment_ms} "
                f"synth_ms={res.total_synth_ms} concat={res.concat_used}"
            ),
        )
        return {
            "ok": True,
            "internal_assist": True,
            "text": cleaned,
            "audio_url": audio_url,
            "audio_spectrum_url": f"{audio_url}/spectrum",
            "audio_duration_ms": audio_duration_ms,
            "tts_provider": res.provider,
            "tts_seg_count": len(res.segments),
            "tts_first_seg_ms": int(res.first_segment_ms or 0),
            "tts_total_synth_ms": int(res.total_synth_ms or 0),
            "tts_concat_used": bool(res.concat_used),
            "detail": res.detail,
        }

    def assist_apk_orb(
        self,
        *,
        state: str = "thinking",
        subtitle: str | None = None,
        user_text: str | None = None,
        turn_source: str | None = "proactive",
        keep_orb: bool = True,
        goto_orb: bool = True,
        audio_url: str | None = None,
        tts_started_at_ms: int | None = None,
        tts_duration_ms: int | None = None,
        tts_done: bool = False,
        thinking_stage: str | None = None,
        thinking_detail: str | None = None,
        thinking_text: str | None = None,
        thinking_started_at_ms: int | None = None,
        agent_url: str | None = None,
    ) -> dict[str, Any]:
        """Internal host assist: update orb snapshot and drive PhoneBox laoai-orb for Speaker APK.

        Enforces minDwellSec=0, switchCountdownSec=0, laoai-orb idleSec>=120, and preserves
        custom-html-only (never rewrites options.url).
        """
        snap = self.set_preview_orb_state(
            state,
            subtitle=subtitle,
            user_text=user_text,
            turn_source=turn_source,
            audio_url=audio_url,
            tts_started_at_ms=tts_started_at_ms,
            tts_duration_ms=tts_duration_ms,
            tts_done=tts_done,
            keep_orb=keep_orb,
            thinking_stage=thinking_stage,
            thinking_detail=thinking_detail,
            thinking_text=thinking_text,
            thinking_started_at_ms=thinking_started_at_ms,
        )

        pb = self.config.phonebox
        phonebox_goto_ok = False
        phonebox_push_ok = False
        phonebox_error = ""

        if pb.enabled:
            eff_agent = (agent_url or pb.agent_url).strip().rstrip("/")
            client = PhoneBoxClient(eff_agent, timeout=2.0)
            target_page = pb.orb_page_id or "laoai-orb"
            tts_sec = int((tts_duration_ms or 0) / 1000)
            min_idle = max(300, int(pb.idle_return_seconds or 300), min(900, tts_sec + 60))
            if goto_orb:
                cache_key = (eff_agent, target_page)
                with self._lock:
                    cached_idle = self._phonebox_instant_switch_cache.get(cache_key, 0)
                if cached_idle < min_idle:
                    try:
                        client.ensure_instant_switch(orb_page_id=target_page, min_idle_sec=min_idle)
                        with self._lock:
                            self._phonebox_instant_switch_cache[cache_key] = min_idle
                    except Exception as exc:
                        phonebox_error = str(exc)
                try:
                    client.goto_page(target_page, countdown=0)
                    phonebox_goto_ok = True
                    phonebox_error = ""
                except Exception as exc:
                    phonebox_error = str(exc)
            try:
                client.push_value("laoai", build_orb_push_payload(snap), ttl=min_idle)
                phonebox_push_ok = True
            except Exception as exc:
                if not phonebox_error:
                    phonebox_error = str(exc)

        self._log(
            "INFO",
            f"[APK 协助 Orb] state={state} keep_orb={keep_orb} goto={phonebox_goto_ok} push={phonebox_push_ok}",
        )
        return {
            "ok": True,
            "internal_assist": True,
            "phonebox_goto": phonebox_goto_ok,
            "phonebox_push": phonebox_push_ok,
            "phonebox_error": phonebox_error,
            "orb": snap,
        }

    # ==================== Mode 3 Host-Side Realtime Session Loop ====================

    def _clear_realtime_mic_preroll_locked(self) -> None:
        self._realtime_mic_arming = False
        self._realtime_mic_preroll.clear()
        self._realtime_mic_preroll_bytes = 0

    def _append_realtime_mic_preroll_locked(
        self,
        data: bytes,
        *,
        sample_rate_hz: int,
        channels: int,
        codec: str,
        is_wav: bool,
    ) -> None:
        # Keep the newest ~4s. A long handshake must not grow without bound,
        # and the tail is the speech closest to the socket opening.
        self._realtime_mic_preroll.append(
            (bytes(data), int(sample_rate_hz), int(channels), codec, bool(is_wav))
        )
        self._realtime_mic_preroll_bytes += len(data)
        while (
            self._realtime_mic_preroll
            and self._realtime_mic_preroll_bytes > _REALTIME_MIC_PREROLL_MAX_BYTES
        ):
            old = self._realtime_mic_preroll.popleft()
            self._realtime_mic_preroll_bytes -= len(old[0])

    def _reset_device_telemetry_tracking_locked(self, *, reset_orb: bool = True) -> None:
        self._device_telemetry_epoch = 0
        if reset_orb:
            self._device_telemetry_prev_orb = ""
        self._device_telemetry_prev_mic_frames = 0
        self._device_telemetry_prev_mic_bytes = 0
        self._device_telemetry_prev_audio_bytes = 0
        self._device_telemetry_prev_audio_chunks = 0
        self._device_telemetry_prev_user_speech = False
        self._device_telemetry_prev_running = None
        self._device_telemetry_prev_ready = None
        self._device_telemetry_prev_recording = None
        self._device_telemetry_prev_playing = None
        self._device_telemetry_prev_listening = None
        self._device_telemetry_prev_speaking = None
        self._device_telemetry_prev_user_text = ""
        self._device_telemetry_prev_assistant_text = ""
        self._device_telemetry_prev_error = ""
        self._device_telemetry_seen_any = False

    def _stop_realtime_host_session_quiet(self, *, preserve_mic_arming: bool = False) -> None:
        with self._lock:
            session = self._realtime_session
            loop = self._ws_loop
            self._realtime_session = None
            self._realtime_device_handoff = False
            self._realtime_playback_sink_name = ""
            self._realtime_playback_sink = None
            self._reset_device_telemetry_tracking_locked(reset_orb=False)
            if preserve_mic_arming:
                # Keep accepting early device PCM into preroll across restart.
                self._realtime_mic_arming = True
                # Do not wipe preroll mid-handoff; start() will flush/clear intentionally.
            else:
                self._clear_realtime_mic_preroll_locked()
        if session is not None and loop is not None and not loop.is_closed():
            try:
                asyncio.run_coroutine_threadsafe(session.stop(), loop).result(timeout=5.0)
            except Exception:
                pass

    def set_realtime_speaker_hooks(
        self,
        *,
        play_hook: Callable[[str, int], None] | None = None,
        stop_hook: Callable[[], None] | None = None,
        adb_runner: Callable[..., Any] | None = None,
    ) -> None:
        """Register injectable speaker playback hooks or ADB runner for Mode 3 device handoff."""
        with self._lock:
            self._realtime_speaker_play_hook = play_hook
            self._realtime_speaker_stop_hook = stop_hook
            self._realtime_adb_runner = adb_runner

    def get_realtime_speaker_stream_sink(self) -> SpeakerStreamRealtimePlaybackSink | None:
        with self._lock:
            sink = self._realtime_playback_sink
        return sink if isinstance(sink, SpeakerStreamRealtimePlaybackSink) else None

    def iter_realtime_speaker_pcm_stream(self):
        """Yield mono PCM16 @ 24 kHz for the device downlink HTTP pull."""
        sink = self.get_realtime_speaker_stream_sink()
        if sink is None:
            raise ValueError("实时下行 AudioTrack 流未启用（需要 speaker_stream sink）。")
        yield from sink.iter_stream_chunks()

    def set_realtime_tool_call_handler(
        self,
        handler: Callable[[RealtimeToolCall], Any] | None,
    ) -> None:
        """Register an optional callback hook for normalized Mode 3 tool_call events."""
        with self._lock:
            self._realtime_tool_call_handler = handler
            session = self._realtime_session
        if session is not None:
            session.set_tool_call_handler(handler)

    def build_device_duplex_bootstrap(self, *, service_origin: str = "") -> dict[str, Any]:
        """Build Doubao config for on-device duplex (contains secrets — loopback/bridge only)."""
        cfg = self.config
        if (cfg.realtime.provider or "").strip().lower() != "doubao_seeduplex":
            raise ConfigError("device duplex requires realtime.provider=doubao_seeduplex")
        api_key = cfg.realtime.resolve_api_key(secrets_file=self.secrets_path)
        if not api_key:
            raise ConfigError("Missing Doubao Seeduplex API key for device duplex.")
        endpoint = (cfg.realtime.endpoint_url or "").strip()
        if (
            not endpoint
            or "<REALTIME_BACKEND_HOST>" in endpoint.upper()
            or endpoint.lower().startswith("loopback://")
        ):
            endpoint = DEFAULT_DOUBAO_SEEDUPLEX_ENDPOINT
        model = (cfg.realtime.model or "").strip() or DEFAULT_DOUBAO_SEEDUPLEX_MODEL
        voice = (cfg.realtime.voice or "").strip()
        if not voice or voice.lower() == "default":
            voice = DEFAULT_DOUBAO_SEEDUPLEX_VOICE
        origin = (service_origin or "").strip().rstrip("/") or self.resolve_public_base_url()
        tmp = DoubaoSeeduplexRealtimeBackend(cfg.realtime, secrets_file=self.secrets_path)
        app_id, access_key, resource_id = tmp._resolve_optional_legacy_fields()  # noqa: SLF001
        session_options = RealtimeSessionOptions.from_config(cfg.realtime)
        payload: dict[str, Any] = {
            "provider": "doubao_seeduplex",
            "endpoint_url": endpoint,
            "model": model,
            "voice": voice,
            "system_prompt": session_options.system_prompt,
            "api_key": api_key,
            "telemetry_origin": origin,
        }
        if app_id:
            payload["app_id"] = app_id
        if access_key:
            payload["access_key"] = access_key
        if resource_id:
            payload["resource_id"] = resource_id
        tools = self._local_agent_tool_declarations()
        if tools:
            payload["local_tools"] = tools
        self._log_host_realtime_tl(
            "duplex_bootstrap_built",
            epoch=0,
            promptLen=len(session_options.system_prompt),
            hasSystemPrompt=bool(session_options.system_prompt),
            model=model,
            voice=voice,
        )
        return payload

    @staticmethod
    def _normalize_speaker_client_ip(raw_ip: str) -> str:
        ip = (raw_ip or "").strip()
        if ip.startswith("::ffff:"):
            ip = ip[7:]
        if not ip or ip in {"127.0.0.1", "::1", "0.0.0.0", "localhost"}:
            return ""
        return ip

    @staticmethod
    def _rewrite_loopback_url_for_device(url: str, fallback_origin: str) -> str:
        raw = (url or "").strip().rstrip("/")
        if not raw:
            return ""
        try:
            parsed = urlparse(raw)
        except Exception:
            return ""
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return ""
        host = parsed.hostname.lower()
        if host not in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}:
            return raw
        try:
            fb = urlparse((fallback_origin or "").strip())
            fb_host = (fb.hostname or "").strip()
        except Exception:
            fb_host = ""
        if not fb_host or fb_host.lower() in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}:
            return ""
        port_part = f":{parsed.port}" if parsed.port else ""
        path_part = parsed.path.rstrip("/") if parsed.path and parsed.path != "/" else ""
        return f"{parsed.scheme}://{fb_host}{port_part}{path_part}"

    def build_device_sync_config(
        self,
        *,
        service_origin: str = "",
        phonebox_agent_url: str = "",
        asr_mode: str = "",
        ui_mode: str = "",
        wake_ack_mode: str = "",
        min_settle_ms: int | None = None,
        wake_epoch_floor: int = 0,
        local_wake_enabled: bool | None = None,
    ) -> dict[str, Any]:
        """Build complete config sync payload pushed from PC to speaker :8876/v1/config/sync.

        Contains realtime Doubao credentials when configured (loopback/bridge sync only;
        never logged in plain text).
        """
        cfg = self.config
        origin = (service_origin or "").strip().rstrip("/") or self.resolve_public_base_url()
        raw_pb = (phonebox_agent_url or "").strip() or (
            cfg.phonebox.agent_url if cfg.phonebox.enabled else ""
        )
        # Prefer lx04 host :8875 PhoneBox-compatible proxy so the speaker need not reach :8765 directly.
        if cfg.phonebox.enabled and origin:
            device_pb_url = origin.rstrip("/")
        elif raw_pb:
            device_pb_url = self._rewrite_loopback_url_for_device(raw_pb, origin)
        else:
            device_pb_url = ""

        if local_wake_enabled is None:
            env_flag = os.environ.get("LX04_DEVICE_LOCAL_WAKE", "1").strip().lower()
            eff_local_wake = env_flag not in {"0", "false", "no", "off"}
        else:
            eff_local_wake = bool(local_wake_enabled)

        eff_asr_mode = (asr_mode or os.environ.get("LX04_ASR_MODE", "official_intercept")).strip().lower()
        if eff_asr_mode not in {"official_intercept", "audiorecord"}:
            eff_asr_mode = "official_intercept"
        eff_ui_mode = (ui_mode or os.environ.get("LX04_UI_MODE", "auto")).strip().lower()
        if eff_ui_mode not in {"auto", "phonebox_page", "kiosk_activity"}:
            eff_ui_mode = "auto"
        eff_wake_ack_mode = (
            wake_ack_mode or os.environ.get("LX04_OFFICIAL_WAKE_ACK_MODE", "allow_short")
        ).strip().lower()
        if eff_wake_ack_mode not in {"allow_short", "suppress"}:
            eff_wake_ack_mode = "allow_short"

        provider = (cfg.realtime.provider or "").strip().lower()
        endpoint = (cfg.realtime.endpoint_url or "").strip()
        if (
            not endpoint
            or "<REALTIME_BACKEND_HOST>" in endpoint.upper()
            or endpoint.lower().startswith("loopback://")
        ):
            endpoint = DEFAULT_DOUBAO_SEEDUPLEX_ENDPOINT
        model = (cfg.realtime.model or "").strip() or DEFAULT_DOUBAO_SEEDUPLEX_MODEL
        voice = (cfg.realtime.voice or "").strip()
        if not voice or voice.lower() == "default":
            voice = DEFAULT_DOUBAO_SEEDUPLEX_VOICE
        session_options = RealtimeSessionOptions.from_config(cfg.realtime)

        rt_payload: dict[str, Any] = {
            "provider": provider,
            "endpoint_url": "" if provider == "gemini_live" else endpoint,
            "model": model,
            "voice": voice,
            "system_prompt": session_options.system_prompt,
            "telemetry_origin": origin,
            "idle_timeout_ms": 45_000,
            "max_duration_ms": 900_000,
        }
        if min_settle_ms is not None:
            rt_payload["min_settle_ms"] = int(min_settle_ms)

        has_api_key = False
        if provider == "doubao_seeduplex":
            api_key = cfg.realtime.resolve_api_key(secrets_file=self.secrets_path)
            if api_key:
                has_api_key = True
                rt_payload["api_key"] = api_key
                tmp = DoubaoSeeduplexRealtimeBackend(cfg.realtime, secrets_file=self.secrets_path)
                app_id, access_key, resource_id = tmp._resolve_optional_legacy_fields()  # noqa: SLF001
                if app_id:
                    rt_payload["app_id"] = app_id
                if access_key:
                    rt_payload["access_key"] = access_key
                if resource_id:
                    rt_payload["resource_id"] = resource_id
            else:
                rt_payload["clear_api_key"] = True
        else:
            rt_payload["clear_api_key"] = True

        tool_decls = self._local_agent_tool_declarations()
        # Always send the field (including an empty list) so disabling the local
        # agent clears stale tool declarations persisted on the speaker.
        rt_payload["local_tools"] = tool_decls

        eff_wake_policy = (cfg.pipeline.wake_trigger_policy or "arbitration_won").strip().lower()
        realtime_ready = (
            cfg.conversation.mode == ConversationMode.REALTIME_VOICE.value
            and provider == "doubao_seeduplex"
            and bool(cfg.realtime.handoff_after_xiaoai_wake)
            and has_api_key
        )
        if (
            eff_wake_policy == "arbitration_won"
            and cfg.pipeline.single_device_fast_wake
            and realtime_ready
        ):
            eff_wake_policy = "local_vpm_single_device"

        payload: dict[str, Any] = {
            "updated_at_ms": int(time.time() * 1000),
            "conversation_mode": cfg.conversation.mode,
            "handoff_after_xiaoai_wake": bool(cfg.realtime.handoff_after_xiaoai_wake),
            "local_wake_enabled": eff_local_wake,
            "wake_trigger_policy": eff_wake_policy,
            "single_device_fast_wake": bool(cfg.pipeline.single_device_fast_wake),
            "asr_mode": eff_asr_mode,
            "ui_mode": eff_ui_mode,
            "wake_ack_mode": eff_wake_ack_mode,
            "host_origin": origin,
            "phonebox_agent_url": device_pb_url,
            "phonebox_orb_page": (cfg.phonebox.orb_page_id or DEFAULT_ORB_PAGE_ID).strip(),
            "phonebox_home_page": (cfg.phonebox.home_page or "1").strip(),
            "wake_epoch_floor": max(0, int(wake_epoch_floor or 0)),
            "realtime": rt_payload,
        }
        self._log_host_realtime_tl(
            "device_config_payload_built",
            epoch=0,
            mode=cfg.conversation.mode,
            handoff=bool(cfg.realtime.handoff_after_xiaoai_wake),
            localWake=eff_local_wake,
            wakePolicy=eff_wake_policy,
            provider=provider or "-",
            keyConfigured=has_api_key,
            promptLen=len(session_options.system_prompt),
            pbDirect=bool(device_pb_url),
            orbPage=payload["phonebox_orb_page"],
        )
        return payload

    def push_device_config_sync(self, *, reason: str = "manual") -> dict[str, Any]:
        """Push latest config to speaker via wake-bridge control server or direct LAN fallback."""
        bridge_notified = False
        direct_synced = False
        direct_error = ""
        try:
            from lx04_onebot.wake_bridge_control import request_wake_bridge_sync_config

            bridge_notified = bool(request_wake_bridge_sync_config(reason))
        except Exception:
            bridge_notified = False

        if not bridge_notified:
            with self._lock:
                speak_hint = (self.config.proactive.speak_base_url_hint or "").strip()
                last_spk_ip = self._last_speaker_client_ip
            target_url = ""
            if speak_hint.startswith(("http://", "https://")) and "<" not in speak_hint and ">" not in speak_hint:
                target_url = speak_hint
            elif last_spk_ip:
                target_url = f"http://{last_spk_ip}:8876"
            if target_url:
                try:
                    sync_payload = self.build_device_sync_config()
                    SpeakerApkClient(target_url, timeout=3.0).sync_config(sync_payload)
                    direct_synced = True
                except Exception as exc:
                    direct_error = str(exc) or exc.__class__.__name__
        self._log_host_realtime_tl(
            "device_config_sync_dispatch",
            epoch=0,
            reason=reason,
            bridgeNotified=bridge_notified,
            directSynced=direct_synced,
            directError=direct_error or None,
        )
        return {
            "ok": bridge_notified or direct_synced,
            "bridge_notified": bridge_notified,
            "direct_synced": direct_synced,
            "direct_error": direct_error,
        }

    def _schedule_device_config_sync(self, reason: str) -> None:
        if "PYTEST_CURRENT_TEST" in os.environ and not self._allow_background_device_sync_in_tests:
            return

        def _worker() -> None:
            try:
                self.push_device_config_sync(reason=reason)
            except Exception:
                pass

        threading.Thread(
            target=_worker,
            name=f"lx04-device-cfg-sync-{reason}",
            daemon=True,
        ).start()

    _HOST_TL_FORBIDDEN_KEYS = frozenset(
        {
            "api_key",
            "access_key",
            "token",
            "secret",
            "password",
            "system_prompt",
            "prompt",
            "instructions",
            "jev_key",
            "authorization",
        }
    )
    _HOST_TL_FORBIDDEN_SUBSTRINGS = (
        "api_key",
        "apikey",
        "access_key",
        "accesskey",
        "token",
        "authorization",
        "secret",
        "password",
        "bearer",
    )
    _HOST_TL_DEFAULT_LOG_PATH = (
        Path(__file__).resolve().parents[3] / "_runtime-logs" / "host-realtime-timeline.log"
    )
    _HOST_TL_LOG_MAX_BYTES = 4 * 1024 * 1024

    @classmethod
    def _is_host_tl_forbidden_key(cls, key: str) -> bool:
        lk = key.strip().lower()
        if lk in cls._HOST_TL_FORBIDDEN_KEYS:
            return True
        return any(sub in lk for sub in cls._HOST_TL_FORBIDDEN_SUBSTRINGS)

    @staticmethod
    def _quote_truncate(raw: str, max_chars: int = 60) -> str:
        cleaned = " ".join((raw or "").replace("\r", " ").replace("\n", " ").replace('"', "'").split())
        if len(cleaned) > max_chars:
            cleaned = cleaned[:max_chars] + "..."
        return f'"{cleaned}"'

    @staticmethod
    def _safe_int(val: Any) -> int:
        try:
            return int(val or 0)
        except (TypeError, ValueError):
            return 0

    def _resolve_host_tl_log_path(self) -> Path | None:
        if self._host_tl_log_path is not None:
            return self._host_tl_log_path
        explicit = os.environ.get("LX04_HOST_REALTIME_TL_LOG", "").strip()
        if explicit:
            if explicit.lower() in {"0", "off", "none", "false"}:
                return None
            return Path(explicit)
        if "PYTEST_CURRENT_TEST" in os.environ:
            return None
        return self._HOST_TL_DEFAULT_LOG_PATH

    def _append_host_tl_file(self, line: str) -> None:
        target = self._resolve_host_tl_log_path()
        if target is None or not line:
            return
        try:
            with self._host_tl_file_lock:
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and target.stat().st_size >= self._HOST_TL_LOG_MAX_BYTES:
                    rotated = target.with_name(target.name + ".1")
                    try:
                        if rotated.exists():
                            rotated.unlink()
                        target.replace(rotated)
                    except OSError:
                        pass
                with target.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        except OSError:
            pass

    def _log_host_realtime_tl(self, event: str, *, epoch: int = 0, **fields: Any) -> None:
        now = datetime.now()
        wall = f"{now:%Y-%m-%dT%H:%M:%S}.{now.microsecond // 1000:03d}"
        mono_ms = int(time.monotonic() * 1000)
        parts = [
            "host_realtime_tl",
            f"epoch={int(epoch or 0)}",
            f"event={event}",
            f"monoMs={mono_ms}",
            f"wall={wall}",
        ]
        for key, val in fields.items():
            if val is None:
                continue
            if self._is_host_tl_forbidden_key(key):
                continue
            sval = str(val).replace("\r", " ").replace("\n", " ").strip()
            if sval.lower().startswith("bearer ") or sval.lower().startswith("authorization:"):
                continue
            parts.append(f"{key}={sval}")
        line = f"[{now:%H:%M:%S}.{now.microsecond // 1000:03d}] {' '.join(parts)}"
        self._log("INFO", line)
        logger.info("%s", line)
        print(line, flush=True)
        self._append_host_tl_file(line)

    def ingest_device_native_telemetry(
        self,
        payload: dict[str, Any],
        *,
        client_ip: str = "",
    ) -> dict[str, Any]:
        norm_ip = self._normalize_speaker_client_ip(client_ip)
        if norm_ip:
            with self._lock:
                self._last_speaker_client_ip = norm_ip
        ended = bool(payload.get("ended"))
        end_reason = str(payload.get("end_reason") or "").strip()
        last_error = str(payload.get("last_error") or "").strip()
        orb = str(payload.get("orb_state") or "").strip().lower()
        if ended and orb not in {"idle", "error"}:
            orb = "error" if last_error else "idle"
        mic_epoch = self._safe_int(payload.get("mic_epoch"))
        mic_frames = self._safe_int(payload.get("mic_frames_sent"))
        mic_bytes = self._safe_int(payload.get("mic_bytes_sent"))
        audio_bytes = self._safe_int(payload.get("audio_bytes_played"))
        audio_chunks = self._safe_int(payload.get("audio_chunks_played"))
        user_speech_seen = bool(payload.get("user_speech_seen"))
        running_flag = bool(payload.get("running", False))
        ready_flag = bool(payload.get("ready", False))
        local_initiated = bool(payload.get("local_initiated", False))
        user_txt = str(payload.get("user_text") or "").strip()
        assistant_txt = str(payload.get("assistant_text") or "").strip()
        with self._lock:
            session = self._realtime_session
            can_auto_attach = (
                session is None
                and not ended
                and local_initiated
                and self.config.conversation.mode == ConversationMode.REALTIME_VOICE.value
                and (self.config.realtime.provider or "").strip().lower() == "doubao_seeduplex"
            )
        if can_auto_attach:
            try:
                self.start_realtime_host_session(
                    device_handoff=True,
                    device_native_duplex=True,
                    playback_sink_mode="device_native",
                )
                self._log_host_realtime_tl(
                    "device_local_session_attached",
                    epoch=mic_epoch,
                    orb=orb or "-",
                    clientIp=norm_ip or "-",
                )
            except Exception as exc:
                self._log_host_realtime_tl(
                    "device_local_session_attach_failed",
                    epoch=mic_epoch,
                    errClass=type(exc).__name__,
                )
            with self._lock:
                session = self._realtime_session
        if session is None:
            self._log_host_realtime_tl(
                "telemetry_dropped",
                epoch=mic_epoch,
                reason="no_active_session",
                orb=orb or "-",
                micFrames=mic_frames,
                audioBytes=audio_bytes,
                ended=ended,
                lastError=last_error or None,
            )
            return {"ok": False, "error": "no_active_session"}
        backend = session._backend  # noqa: SLF001
        if isinstance(backend, DeviceNativeDuplexRealtimeBackend):
            backend.ingest_telemetry(payload)
        session.apply_device_native_telemetry(payload)

        telemetry_events = parse_telemetry_events(payload, default_provider=backend.provider_name)
        fed_events = 0
        if telemetry_events:
            fed_events = session.ingest_external_events(telemetry_events)
        if fed_events > 0:
            self._log_host_realtime_tl(
                "telemetry_events_fed",
                epoch=mic_epoch,
                count=fed_events,
                kinds=",".join(ev.kind for ev in telemetry_events[:6]),
            )

        valid_orb = orb in {"listening", "thinking", "speaking", "idle", "error"}
        with self._lock:
            if mic_epoch > 0 and self._device_telemetry_epoch > 0 and mic_epoch != self._device_telemetry_epoch:
                self._reset_device_telemetry_tracking_locked(reset_orb=True)
            if mic_epoch > 0:
                self._device_telemetry_epoch = mic_epoch
            prev_seen_any = self._device_telemetry_seen_any
            prev_mic_frames = self._device_telemetry_prev_mic_frames
            prev_mic_bytes = self._device_telemetry_prev_mic_bytes
            prev_audio_bytes = self._device_telemetry_prev_audio_bytes
            prev_audio_chunks = self._device_telemetry_prev_audio_chunks
            prev_user_speech = self._device_telemetry_prev_user_speech
            prev_orb = self._device_telemetry_prev_orb
            prev_running = self._device_telemetry_prev_running
            prev_ready = self._device_telemetry_prev_ready
            prev_recording = self._device_telemetry_prev_recording
            prev_playing = self._device_telemetry_prev_playing
            prev_listening = self._device_telemetry_prev_listening
            prev_speaking = self._device_telemetry_prev_speaking
            prev_user_text = self._device_telemetry_prev_user_text
            prev_assistant_text = self._device_telemetry_prev_assistant_text
            prev_error = self._device_telemetry_prev_error

        listening_capture = False
        subtitle = ""
        if valid_orb:
            if orb == "speaking" and assistant_txt:
                subtitle = assistant_txt
            elif orb == "thinking":
                subtitle = assistant_txt or self._thinking_label()
            elif orb == "listening":
                if prev_orb in {"speaking"}:
                    subtitle = "等你说话"
                    listening_capture = False
                elif prev_orb in {"thinking"} or user_txt:
                    subtitle = "正在听"
                    listening_capture = True
                else:
                    subtitle = "等你说话" if prev_orb == "listening" and not user_txt else "正在听"
                    listening_capture = subtitle == "正在听"
            elif orb == "error":
                subtitle = last_error or "实时语音异常"
            else:
                subtitle = assistant_txt if ended else ""

        recording_flag = (
            bool(payload.get("recording"))
            if "recording" in payload
            else bool(running_flag and (mic_frames > prev_mic_frames or (ready_flag and mic_frames > 0)))
        )
        playing_flag = (
            bool(payload.get("playing"))
            if "playing" in payload
            else bool(orb == "speaking" or audio_bytes > prev_audio_bytes)
        )
        speaking_flag = orb == "speaking" or playing_flag

        changed_fields: list[str] = []
        if mic_frames != prev_mic_frames:
            changed_fields.append("mic_frames")
        if mic_bytes != prev_mic_bytes:
            changed_fields.append("mic_bytes")
        if audio_bytes != prev_audio_bytes:
            changed_fields.append("audio_bytes")
        if audio_chunks != prev_audio_chunks:
            changed_fields.append("audio_chunks")
        if valid_orb and orb != prev_orb:
            changed_fields.append("orb")
        if running_flag != prev_running:
            changed_fields.append("running")
        if ready_flag != prev_ready:
            changed_fields.append("ready")
        if recording_flag != prev_recording:
            changed_fields.append("recording")
        if playing_flag != prev_playing:
            changed_fields.append("playing")
        if valid_orb and listening_capture != prev_listening:
            changed_fields.append("listening")
        if speaking_flag != prev_speaking:
            changed_fields.append("speaking")
        if user_speech_seen != prev_user_speech:
            changed_fields.append("user_speech")
        if user_txt != prev_user_text:
            changed_fields.append("user_text")
        if assistant_txt != prev_assistant_text:
            changed_fields.append("assistant_text")
        if last_error != prev_error:
            changed_fields.append("error")
        if ended:
            changed_fields.append("ended")

        with self._lock:
            self._device_telemetry_seen_any = True
            self._device_telemetry_prev_mic_frames = mic_frames
            self._device_telemetry_prev_mic_bytes = mic_bytes
            self._device_telemetry_prev_audio_bytes = audio_bytes
            self._device_telemetry_prev_audio_chunks = audio_chunks
            if user_speech_seen:
                self._device_telemetry_prev_user_speech = True
            self._device_telemetry_prev_running = running_flag
            self._device_telemetry_prev_ready = ready_flag
            self._device_telemetry_prev_recording = recording_flag
            self._device_telemetry_prev_playing = playing_flag
            if valid_orb:
                self._device_telemetry_prev_orb = orb
                self._device_telemetry_prev_listening = listening_capture
            self._device_telemetry_prev_speaking = speaking_flag
            self._device_telemetry_prev_user_text = user_txt
            self._device_telemetry_prev_assistant_text = assistant_txt
            self._device_telemetry_prev_error = last_error

        if prev_mic_frames <= 0 and mic_frames > 0:
            self._log_host_realtime_tl(
                "telemetry_mic_frames_active",
                epoch=mic_epoch,
                micFrames=mic_frames,
                micBytes=mic_bytes,
                orb=orb or "-",
            )
        if not prev_user_speech and user_speech_seen:
            self._log_host_realtime_tl(
                "telemetry_user_speech_seen",
                epoch=mic_epoch,
                micFrames=mic_frames,
                orb=orb or "-",
            )
        if prev_audio_bytes <= 0 and audio_bytes > 0:
            self._log_host_realtime_tl(
                "telemetry_audio_bytes_active",
                epoch=mic_epoch,
                audioBytes=audio_bytes,
                audioChunks=audio_chunks,
                orb=orb or "-",
            )
        if (not prev_seen_any) or changed_fields:
            self._log_host_realtime_tl(
                "telemetry_update",
                epoch=mic_epoch,
                changed=",".join(changed_fields) if changed_fields else "initial",
                orb=orb or "-",
                prevOrb=prev_orb or "-",
                running=running_flag,
                ready=ready_flag,
                recording=recording_flag,
                playing=playing_flag,
                listening=listening_capture,
                speaking=speaking_flag,
                micFrames=mic_frames,
                micBytes=mic_bytes,
                audioBytes=audio_bytes,
                audioChunks=audio_chunks,
                userSpeech=user_speech_seen,
                userTextLen=len(user_txt),
                assistantTextLen=len(assistant_txt),
                userText=(
                    self._quote_truncate(user_txt, 60)
                    if ("user_text" in changed_fields and user_txt)
                    else None
                ),
                assistantText=(
                    self._quote_truncate(assistant_txt, 60)
                    if ("assistant_text" in changed_fields and assistant_txt)
                    else None
                ),
                lastError=last_error or None,
                ended=True if ended else None,
            )
        if (last_error and last_error != prev_error) or (orb == "error" and prev_orb != "error"):
            self._log_host_realtime_tl(
                "telemetry_error",
                epoch=mic_epoch,
                error=last_error or "error_orb",
                orb=orb or "-",
                micFrames=mic_frames,
                audioBytes=audio_bytes,
            )
        if ended:
            self._log_host_realtime_tl(
                "telemetry_ended",
                epoch=mic_epoch,
                reason=end_reason or "-",
                orb=orb or "-",
                micFrames=mic_frames,
                audioBytes=audio_bytes,
                lastError=last_error or None,
            )
            self._stop_realtime_host_session_quiet(preserve_mic_arming=False)
        pending_commands = self._pop_device_pending_commands()
        if not valid_orb:
            return {"ok": True, "ended": ended, "commands": pending_commands}
        if orb != prev_orb:
            self._log_host_realtime_tl(
                "telemetry_orb_changed",
                epoch=mic_epoch,
                prevOrb=prev_orb or "-",
                orb=orb,
                listening=listening_capture,
                speaking=speaking_flag,
                micFrames=mic_frames,
                audioBytes=audio_bytes,
            )
        if orb == "speaking" and prev_orb != "speaking":
            self._log_host_realtime_tl(
                "telemetry_orb_speaking",
                epoch=mic_epoch,
                prevOrb=prev_orb or "-",
                audioBytes=audio_bytes,
                audioChunks=audio_chunks,
            )
        if prev_listening is not None and listening_capture != prev_listening:
            self._log_host_realtime_tl(
                "telemetry_listening_changed",
                epoch=mic_epoch,
                listening=listening_capture,
                prevListening=prev_listening,
                orb=orb,
                prevOrb=prev_orb or "-",
            )
        with self._lock:
            if orb == "listening":
                self._listening_capture_active = bool(listening_capture)
            elif orb != "listening":
                self._listening_capture_active = False
        orb_kwargs: dict[str, Any] = {
            "keep_orb": (not ended) and orb not in {"idle", "error"},
            "tts_done": orb != "speaking",
        }
        if user_txt:
            orb_kwargs["user_text"] = user_txt
        if orb == "thinking":
            orb_kwargs["thinking_stage"] = "waiting_realtime"
            if assistant_txt:
                orb_kwargs["thinking_detail"] = assistant_txt
        if fed_events > 0:
            # APK explicit event batches drive captions/tools; orb_state may still mirror telemetry.
            pass
        self.set_preview_orb_state(orb, subtitle=subtitle, **orb_kwargs)
        return {"ok": True, "ended": ended, "commands": pending_commands}

    def realtime_host_status(self) -> dict[str, Any]:
        """Return current Mode 3 host-side realtime session status (secret-free)."""
        with self._lock:
            mode = self.config.conversation.mode
            provider = self.config.realtime.provider
            handoff_cfg = bool(self.config.realtime.handoff_after_xiaoai_wake)
            mode_active = mode == ConversationMode.REALTIME_VOICE.value
            handoff_enabled = bool(mode_active and handoff_cfg)
            session = self._realtime_session
            orb_state = self._orb_state.value
            device_handoff = bool(self._realtime_device_handoff)
            playback_sink = self._realtime_playback_sink_name
        if session is None:
            return {
                "ok": True,
                "conversation_mode": mode,
                "mode_active": mode_active,
                "handoff_after_xiaoai_wake": handoff_cfg,
                "handoff_enabled": handoff_enabled,
                "device_handoff": False,
                "playback_sink": "",
                "running": False,
                "ready": False,
                "closing": False,
                "provider": provider,
                "session_id": "",
                "orb_state": orb_state,
                "user_text": "",
                "assistant_text": "",
                "events_processed": 0,
                "turns_completed": 0,
                "interrupt_count": 0,
                "audio_chunks_played": 0,
                "audio_bytes_played": 0,
                "mic_frames_sent": 0,
                "mic_bytes_sent": 0,
                "tool_calls_count": 0,
                "recent_tool_calls": [],
                "playback_active": False,
                "last_error": "",
            }
        data = session.status_dict()
        data["ok"] = True
        data["conversation_mode"] = mode
        data["mode_active"] = mode_active
        data["handoff_after_xiaoai_wake"] = handoff_cfg
        data["handoff_enabled"] = handoff_enabled
        data["device_handoff"] = device_handoff
        data["playback_sink"] = playback_sink
        backend = session._backend  # noqa: SLF001
        if isinstance(backend, DeviceNativeDuplexRealtimeBackend):
            tsnap = backend.telemetry_snapshot()
            if "recording" in tsnap:
                data["recording"] = bool(tsnap.get("recording"))
            if "playing" in tsnap:
                data["playing"] = bool(tsnap.get("playing"))
            if "mic_epoch" in tsnap:
                data["mic_epoch"] = self._safe_int(tsnap.get("mic_epoch"))
        return data

    def start_realtime_host_session(
        self,
        *,
        backend: RealtimeVoiceBackend | None = None,
        playback_sink: RealtimePlaybackSink | None = None,
        mic_source: RealtimeMicSource | None = None,
        on_tool_call: Callable[[RealtimeToolCall], Any] | None = None,
        idle_timeout_seconds: float | None = None,
        thinking_delay_seconds: float | None = None,
        play_on_host_speaker: bool | None = None,
        device_handoff: bool = False,
        device_native_duplex: bool = False,
        playback_sink_mode: str | None = None,
        device_serial: str | None = None,
        service_origin: str | None = None,
        close_on_idle_timeout: bool | None = None,
        no_input_timeout_seconds: float | None = None,
        speaker_play_hook: Callable[[str, int], None] | None = None,
        speaker_stop_hook: Callable[[], None] | None = None,
        request_host: str | None = None,
    ) -> dict[str, Any]:
        """Start a Mode 3 host-side realtime consumption loop when realtime_voice mode is selected."""
        with self._lock:
            cfg = self.config
            if cfg.conversation.mode != ConversationMode.REALTIME_VOICE.value:
                raise ConfigError(
                    f"当前对话模式为 {cfg.conversation.mode!r}，仅在 conversation.mode='realtime_voice' 时可启动实时语音会话。"
                )
            default_tool_handler = self._realtime_tool_call_handler
            default_play_hook = self._realtime_speaker_play_hook
            default_stop_hook = self._realtime_speaker_stop_hook
            default_adb_runner = self._realtime_adb_runner

        norm_sink_mode = (playback_sink_mode or "auto").strip().lower() or "auto"
        if norm_sink_mode not in {"auto", "speaker_alarm", "speaker_stream", "wav_orb", "device_native"}:
            raise ValueError(
                f"不支持的 playback_sink 模式：{playback_sink_mode!r}"
                "（仅支持 auto / device_native / speaker_stream / speaker_alarm / wav_orb）。"
            )

        provider_norm = (cfg.realtime.provider or "").strip().lower()
        use_device_native = bool(device_native_duplex) or norm_sink_mode == "device_native"
        if use_device_native and provider_norm != "doubao_seeduplex":
            raise ConfigError("device_native_duplex 仅支持 doubao_seeduplex。")

        eff_serial = (device_serial or "").strip() or (os.environ.get("LX04_SERIAL", "").strip() or None)
        if eff_serial is not None and not _SAFE_DEVICE_SERIAL_RE.match(eff_serial):
            raise ValueError(f"无效的 device_serial：{device_serial!r}")

        handoff_origin_explicit = bool((service_origin or "").strip())
        eff_origin = (service_origin or "").strip().rstrip("/")
        if eff_origin:
            if not _SAFE_SERVICE_ORIGIN_RE.match(eff_origin):
                raise ValueError(f"无效的 service_origin：{service_origin!r}")
        else:
            eff_origin = self.resolve_public_base_url(request_host=request_host)

        if norm_sink_mode == "auto" and bool(device_handoff) and provider_norm == "doubao_seeduplex":
            if handoff_origin_explicit or eff_serial is not None:
                use_device_native = True

        # Accept early device PCM immediately. Bridge arms the mic before this
        # HTTP call returns; without arming=True those POSTs become HTTP 400.
        with self._lock:
            self._realtime_mic_arming = True

        # Cleanly stop any prior session before starting a fresh one.
        self._stop_realtime_host_session_quiet(preserve_mic_arming=True)

        if backend is not None:
            eff_backend = backend
        elif use_device_native:
            eff_backend = DeviceNativeDuplexRealtimeBackend(cfg.realtime)
        else:
            eff_backend = create_realtime_backend(cfg.realtime, secrets_file=self.secrets_path)
        eff_tool_handler = on_tool_call if on_tool_call is not None else default_tool_handler
        if eff_tool_handler is None:
            executor = self._realtime_local_agent_executor
            if executor is not None and executor.enabled:
                eff_tool_handler = self._handle_realtime_tool_call

        def _on_wav_audio_ready(audio_url: str, duration_ms: int) -> None:
            with self._lock:
                self._last_audio_url = audio_url
                self._tts_duration_ms = duration_ms
                active_sess = self._realtime_session
            if active_sess is not None and active_sess.is_running and active_sess.snapshot().orb_state == "speaking":
                self.set_preview_orb_state(
                    "speaking",
                    audio_url=audio_url,
                    tts_duration_ms=duration_ms,
                    keep_orb=True,
                )

        eff_play_hook = speaker_play_hook if speaker_play_hook is not None else default_play_hook
        eff_stop_hook = speaker_stop_hook if speaker_stop_hook is not None else default_stop_hook

        if playback_sink is not None:
            eff_sink = playback_sink
            sink_name = (
                "speaker_stream"
                if isinstance(playback_sink, SpeakerStreamRealtimePlaybackSink)
                else (
                    "speaker_alarm"
                    if isinstance(playback_sink, SpeakerAlarmRealtimePlaybackSink)
                    else (
                        "wav_orb"
                        if isinstance(playback_sink, WavOrbRealtimePlaybackSink)
                        else type(playback_sink).__name__
                    )
                )
            )
        else:
            if use_device_native:
                eff_sink = NullRealtimePlaybackSink()
                sink_name = "device_native"
            else:
                use_speaker_stream = norm_sink_mode == "speaker_stream" or (
                    norm_sink_mode == "auto"
                    and bool(device_handoff)
                    and (handoff_origin_explicit or eff_serial is not None)
                )
                use_speaker_alarm = norm_sink_mode == "speaker_alarm"
                if use_speaker_stream:
                    eff_sink = SpeakerStreamRealtimePlaybackSink(
                        output_dir=cfg.tts.output_dir,
                        on_audio_ready=_on_wav_audio_ready,
                    )
                    sink_name = "speaker_stream"
                elif use_speaker_alarm or (
                    norm_sink_mode == "auto"
                    and bool(device_handoff)
                    and (
                        eff_play_hook is not None
                        or eff_stop_hook is not None
                        or default_adb_runner is not None
                        or eff_serial is not None
                    )
                ):
                    eff_adb_path = os.environ.get("LX04_ADB", "").strip() or "adb"
                    eff_sink = SpeakerAlarmRealtimePlaybackSink(
                        output_dir=cfg.tts.output_dir,
                        on_audio_ready=_on_wav_audio_ready,
                        play_hook=eff_play_hook,
                        stop_hook=eff_stop_hook,
                        service_origin=eff_origin,
                        adb_path=eff_adb_path,
                        device_serial=eff_serial,
                        adb_runner=default_adb_runner,
                        auto_flush_ms=320,
                    )
                    sink_name = "speaker_alarm"
                else:
                    eff_sink = WavOrbRealtimePlaybackSink(
                        output_dir=cfg.tts.output_dir,
                        on_audio_ready=_on_wav_audio_ready,
                        play_locally=bool(play_on_host_speaker) if play_on_host_speaker is not None else False,
                    )
                    sink_name = "wav_orb"

        default_host_cfg = RealtimeHostConfig()
        default_think_delay = 0.0 if cfg.early_feedback.enabled else 0.25
        host_cfg = RealtimeHostConfig(
            thinking_text=self._thinking_label(),
            thinking_delay_seconds=(
                default_think_delay
                if thinking_delay_seconds is None
                else float(thinking_delay_seconds)
            ),
            idle_timeout_seconds=(
                default_host_cfg.idle_timeout_seconds
                if idle_timeout_seconds is None
                else float(idle_timeout_seconds)
            ),
            close_on_idle_timeout=(
                bool(device_handoff)
                if close_on_idle_timeout is None
                else bool(close_on_idle_timeout)
            ),
            mute_input_until_mic=bool(device_handoff),
            defer_idle_until_user_audio=bool(device_handoff),
            no_input_timeout_seconds=(
                float(no_input_timeout_seconds)
                if no_input_timeout_seconds is not None and float(no_input_timeout_seconds) > 0
                # Device handoff: keep the nobody-spoke wait short, then return to standby.
                else (_DEVICE_HANDOFF_NO_INPUT_SECONDS if device_handoff else default_host_cfg.no_input_timeout_seconds)
            ),
            early_feedback=cfg.early_feedback,
        )

        session = RealtimeHostSession(
            eff_backend,
            orb=self,
            playback_sink=eff_sink,
            mic_source=mic_source,
            on_tool_call=eff_tool_handler,
            config=host_cfg,
            filler_cache=self._get_early_filler_cache(),
            tts_config=cfg.tts,
        )

        with self._lock:
            # Keep preroll collected during sink/backend setup; ensure arming stays on.
            self._realtime_mic_arming = True
        try:
            self._run_on_ws_loop(session.start(), timeout=20.0)
        except Exception as exc:
            self._log_host_realtime_tl(
                "host_session_start_failed",
                epoch=0,
                provider=eff_backend.provider_name,
                sink=sink_name,
                deviceHandoff=bool(device_handoff),
                deviceNative=bool(use_device_native),
                errClass=type(exc).__name__,
            )
            with self._lock:
                self._clear_realtime_mic_preroll_locked()
            try:
                self._run_on_ws_loop(session.stop(), timeout=5.0)
            except Exception:
                pass
            raise

        with self._lock:
            self._realtime_session = session
            self._realtime_device_handoff = bool(device_handoff)
            self._realtime_playback_sink_name = sink_name
            self._realtime_playback_sink = eff_sink
            self._reset_device_telemetry_tracking_locked(reset_orb=True)
            pending_mic = list(self._realtime_mic_preroll)
            self._realtime_mic_preroll.clear()
            self._realtime_mic_preroll_bytes = 0

        if pending_mic:
            self._send_realtime_mic_pieces(session, pending_mic)

        self._log(
            "INFO",
            f"[Mode 3] 实时语音宿主机消费循环已启动（provider={session.provider_name}, sink={sink_name}, device_handoff={bool(device_handoff)}）",
        )
        self._log_host_realtime_tl(
            "host_session_start",
            epoch=0,
            provider=session.provider_name,
            sink=sink_name,
            deviceHandoff=bool(device_handoff),
            deviceNative=bool(use_device_native),
        )
        return self.realtime_host_status()

    def stop_realtime_host_session(self) -> dict[str, Any]:
        """Stop the active Mode 3 host-side realtime session cleanly and return orb to idle."""
        with self._lock:
            session = self._realtime_session
            sink_to_close = self._realtime_playback_sink
            prev_sink_name = self._realtime_playback_sink_name
            prev_epoch = self._device_telemetry_epoch
            self._realtime_session = None
            self._realtime_device_handoff = False
            self._realtime_playback_sink_name = ""
            self._realtime_playback_sink = None
            self._reset_device_telemetry_tracking_locked(reset_orb=True)
            self._clear_realtime_mic_preroll_locked()

        if session is not None:
            provider = session.provider_name
            self._run_on_ws_loop(session.stop(), timeout=10.0)
            self._log("INFO", f"[Mode 3] 实时语音宿主机消费循环已停止（provider={provider}）")
            self._log_host_realtime_tl(
                "host_session_stop",
                epoch=prev_epoch,
                provider=provider,
                sink=prev_sink_name or "-",
            )
        if isinstance(sink_to_close, SpeakerStreamRealtimePlaybackSink):
            sink_to_close.close()
        return self.realtime_host_status()

    def _send_realtime_mic_pieces(
        self,
        session: RealtimeHostSession,
        pieces: list[tuple[bytes, int, int, str, bool]],
    ) -> tuple[int, int]:
        if not pieces:
            return 0, 0

        async def _send() -> tuple[int, int]:
            total_frames = 0
            total_bytes = 0
            for raw, rate, chs, cod, wav in pieces:
                if not raw:
                    continue
                if wav or raw[:4] == b"RIFF":
                    chunks = pcm_chunks_from_wav_bytes(raw)
                else:
                    chunks = [
                        RealtimeAudioChunk(
                            data=raw,
                            sample_rate_hz=int(rate or 16000),
                            channels=max(1, int(chs or 1)),
                            codec=cod or "pcm16",
                        )
                    ]
                for ch in chunks:
                    total_frames += await session.push_mic_audio(ch)
                    total_bytes += len(ch.data)
            return total_frames, total_bytes

        return self._run_on_ws_loop(_send(), timeout=15.0)

    def push_realtime_mic_audio(
        self,
        data: bytes,
        *,
        sample_rate_hz: int = 16000,
        channels: int = 1,
        codec: str = "pcm16",
        is_wav: bool = False,
    ) -> dict[str, Any]:
        """Feed microphone PCM16/WAV audio bytes into the active Mode 3 realtime host session.

        While ``start_realtime_host_session`` is still opening the provider socket,
        chunks are kept (newest 4s) and flushed on the first push after the session
        is running. The device uplink is armed before that call returns.
        """
        if not data:
            raise ValueError("音频数据不能为空。")
        with self._lock:
            if self.config.conversation.mode != ConversationMode.REALTIME_VOICE.value:
                raise ConfigError("仅在 conversation.mode='realtime_voice' 模式下接受实时麦克风上行。")
            if self._realtime_playback_sink_name == "device_native":
                raise ValueError("device_native_duplex：麦克风上行在音箱本机，不接受 host /api/realtime/mic。")
            session = self._realtime_session
            arming = self._realtime_mic_arming
            if session is None or not session.is_running:
                if not arming:
                    raise ValueError("实时语音会话未启动，请先调用 start_realtime_host_session。")
                self._append_realtime_mic_preroll_locked(
                    data,
                    sample_rate_hz=sample_rate_hz,
                    channels=channels,
                    codec=codec or "pcm16",
                    is_wav=is_wav or data[:4] == b"RIFF",
                )
                buffered = True
                pending: list[tuple[bytes, int, int, str, bool]] = []
            else:
                buffered = False
                pending = list(self._realtime_mic_preroll)
                self._realtime_mic_preroll.clear()
                self._realtime_mic_preroll_bytes = 0
        if buffered:
            return {
                "ok": True,
                "frames_sent": 0,
                "bytes_sent": 0,
                "buffered": True,
                "session": self.realtime_host_status(),
            }

        pieces = list(pending)
        pieces.append(
            (data, int(sample_rate_hz or 16000), max(1, int(channels or 1)), codec or "pcm16", bool(is_wav))
        )
        assert session is not None
        frames_sent, bytes_sent = self._send_realtime_mic_pieces(session, pieces)
        return {
            "ok": True,
            "frames_sent": frames_sent,
            "bytes_sent": bytes_sent,
            "buffered": False,
            "session": self.realtime_host_status(),
        }

    def commit_realtime_input_audio(self) -> dict[str, Any]:
        """Force provider endpoint detection (input_audio_buffer.commit) on the active realtime session."""
        with self._lock:
            session = self._realtime_session
        if session is None or not session.is_running:
            raise ValueError("实时语音会话未启动。")
        committed = self._run_on_ws_loop(session.commit_input_audio(), timeout=5.0)
        status = self.realtime_host_status()
        status["committed"] = bool(committed)
        return status

    def interrupt_realtime_host_session(self) -> dict[str, Any]:
        """Trigger immediate barge-in interruption on the active Mode 3 realtime session."""
        with self._lock:
            session = self._realtime_session
            epoch = self._device_telemetry_epoch
        if session is None or not session.is_running:
            raise ValueError("实时语音会话未启动。")
        self._log_host_realtime_tl(
            "host_session_interrupt",
            epoch=epoch,
            provider=session.provider_name,
        )
        self._run_on_ws_loop(session.interrupt(), timeout=5.0)
        return self.realtime_host_status()

    def submit_realtime_host_text(self, text: str, *, emit_audio: bool = False) -> dict[str, Any]:
        """PC smoke-test helper: inject a text turn into an active local_loopback host session."""
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("请输入测试文本。")
        with self._lock:
            if self.config.conversation.mode != ConversationMode.REALTIME_VOICE.value:
                raise ConfigError("仅在 conversation.mode='realtime_voice' 模式下可用。")
            session = self._realtime_session
        if session is None or not session.is_running:
            raise ValueError("实时语音会话未启动，请先启动会话。")
        backend = session.backend
        submit_fn = getattr(backend, "submit_text_turn", None)
        if not callable(submit_fn):
            raise ValueError(f"当前 realtime provider={backend.provider_name!r} 不支持本地文本回环注入。")

        async def _submit() -> str:
            try:
                return str(await submit_fn(cleaned, emit_audio=emit_audio))
            except TypeError:
                return str(await submit_fn(cleaned))

        reply = self._run_on_ws_loop(_submit(), timeout=10.0)
        return {
            "ok": True,
            "user_text": cleaned,
            "reply_text": reply,
            "session": self.realtime_host_status(),
        }
