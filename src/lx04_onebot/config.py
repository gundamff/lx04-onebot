"""Configuration loading, validation, and local TOML persistence (pure stdlib, secret-free)."""

from __future__ import annotations

import json
import os
import re
import tempfile
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


SUPPORTED_DEVICE_MODEL = "LX04"
SUPPORTED_CONVERSATION_MODES = ("stock_xiaoai", "onebot", "realtime_voice")
CONVERSATION_MODE_ALIASES: dict[str, str] = {
    "turn_based": "onebot",
}
SUPPORTED_WAKE_SOURCES = ("native_xiaoai", "custom_kws")
SUPPORTED_WAKE_TRIGGER_POLICIES = ("arbitration_won", "local_vpm_single_device")
SUPPORTED_DIALOGUE_PIPELINES = ("turn", "realtime")
SUPPORTED_BACKEND_KINDS = ("stock", "onebot", "realtime_adapter")
SUPPORTED_PROACTIVE_MODES = ("turn", "realtime")
SUPPORTED_REALTIME_LOCAL_AGENT_MODES = ("stub", "onebot", "subprocess")
LIVE_COMBOS = {
    ("native_xiaoai", "turn", "onebot", "turn"),
}


def derive_axes_from_legacy(conversation_mode: str, wake_source: str) -> dict[str, str]:
    """Map legacy conversation.mode + wake_source onto four user-facing axes."""
    mode = normalize_conversation_mode(conversation_mode)
    wake = (wake_source or "native_xiaoai").strip().lower()
    if mode == "stock_xiaoai":
        dialogue, backend = "turn", "stock"
    elif mode == "realtime_voice":
        dialogue, backend = "realtime", "realtime_adapter"
    else:
        dialogue, backend = "turn", "onebot"
    if wake not in SUPPORTED_WAKE_SOURCES:
        wake = "native_xiaoai"
    return {"wake": wake, "dialogue": dialogue, "backend": backend, "proactive": "turn"}


def _normalize_dsh_pet_character(value: Any) -> str:
    """Keep phonebox.dsh_pet_character on the known pet registry; unknown -> default."""
    key = str(value or "").strip().lower()
    # Keep in sync with phonebox.dsh_pet.PET_CHARACTERS (avoid importing that module here).
    if key in {"default", "jiangnianxue"}:
        return key
    return "default"


def legacy_mode_from_axes(dialogue: str, backend: str) -> str:
    """Derive legacy conversation.mode from dialogue x backend."""
    d = (dialogue or "turn").strip().lower()
    b = (backend or "onebot").strip().lower()
    if b == "stock":
        return "stock_xiaoai"
    if d == "realtime" or b == "realtime_adapter":
        return "realtime_voice"
    return "onebot"


def is_combo_live(wake: str, dialogue: str, backend: str, proactive: str = "turn") -> bool:
    key = (
        (wake or "").strip().lower(),
        (dialogue or "").strip().lower(),
        (backend or "").strip().lower(),
        (proactive or "turn").strip().lower(),
    )
    return key in LIVE_COMBOS

DEFAULT_WEB_PORT = 8875  # Avoids PhoneBox PC admin default port 8765
PHONEBOX_RESERVED_PORT = 8765


def normalize_conversation_mode(raw: str) -> str:
    val = (raw or "").strip().lower()
    return CONVERSATION_MODE_ALIASES.get(val, val)
SUPPORTED_REALTIME_PROVIDERS = (
    "openai_realtime",
    "gemini_live",
    "doubao_seeduplex",
    "hermes",
    "local_loopback",
    "custom",
)
REALTIME_PROVIDER_ENV_VARS: dict[str, tuple[str, ...]] = {
    "gemini_live": ("LX04_GEMINI_LIVE_API_KEY", "GEMINI_API_KEY"),
    "doubao_seeduplex": ("LX04_DOUBAO_SEEDUPLEX_API_KEY", "VOLCENGINE_API_KEY"),
}
REALTIME_PROVIDER_LOCAL_SECRET_KEYS: dict[str, tuple[str, ...]] = {
    "gemini_live": ("gemini_live_api_key",),
    "doubao_seeduplex": ("doubao_seeduplex_api_key", "volcengine_api_key"),
}
_GEMINI_LIVE_WS_ROOT = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage"
DEFAULT_GEMINI_LIVE_ENDPOINT = f"{_GEMINI_LIVE_WS_ROOT}.v1beta.GenerativeService.BidiGenerateContent"
SUPPORTED_ONEBOT_MODES = ("mock", "local_echo_ws", "reverse_ws", "forward_ws")
SUPPORTED_ONEBOT_BACKEND_TYPES = (
    "",
    "astrbot",
    "dsh",
    "grok_bot",
    "hermes",
    "local_echo",
    "offline_mock",
    "custom",
)
SUPPORTED_DESKTOP_BG_TYPES = ("solid", "gradient", "image")
DEFAULT_DESKTOP_BG_COLOR = "#000000"
DEFAULT_DESKTOP_BG_GRADIENT = "linear-gradient(135deg, #070b14 0%, #0f172a 55%, #111827 100%)"
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_SAFE_GRADIENT_RE = re.compile(
    r"^(?:linear|radial)-gradient\(\s*[0-9a-zA-Z#%,.\s\-+]+\)$"
)
_SAFE_BG_IMAGE_URL_RE = re.compile(
    r"^(?:https?://[^\s\"'()<>\\;]+|/static/[^\s\"'()<>\\;]+)$"
)
SUPPORTED_TTS_AUDIO_SOURCES = ("device_local", "host_push")
SUPPORTED_TTS_PROVIDERS = (
    "auto",
    "system_tts",
    "edge_tts",
    "mimo_tts",
    "wav_fallback",
    "local_command",
    "http",
    "console_stub",
)
SUPPORTED_IDLE_MODES = ("orb", "clock", "screen_off")
SUPPORTED_AORA_STYLES = ("vector", "pixel", "kaomoji", "ascii")
DEFAULT_EARLY_FEEDBACK_PHRASES: tuple[str, ...] = ("嗯…", "好的，稍等。", "我想想。")
DEFAULT_REALTIME_SYSTEM_PROMPT = (
    "你是连接 agent 的小爱语音助手，运行在小米小爱触屏音箱 LX04 上，正在与用户进行实时语音对话。"
    "请用自然、简洁、口语化的中文回复，适合语音播报，避免输出 Markdown 或冗长列表；"
    "如遇到需要核实或超出当前对话能力范围的请求，请如实说明。"
)


class ConfigError(ValueError):
    """Raised when configuration is missing required fields or violates safety rules."""


def resolve_gemini_live_endpoint(endpoint_url: str) -> str:
    endpoint = endpoint_url.strip()
    lowered = endpoint.lower()
    if lowered in {"", "loopback://local", "wss://<realtime_backend_host>/v1/realtime"}:
        return DEFAULT_GEMINI_LIVE_ENDPOINT
    if endpoint in (
        DEFAULT_GEMINI_LIVE_ENDPOINT,
        f"{_GEMINI_LIVE_WS_ROOT}.v1alpha.GenerativeService.BidiGenerateContent",
    ):
        return endpoint
    raise ConfigError(
        "Google Live 地址请留空，或填 generativelanguage.googleapis.com 的官方 BidiGenerateContent WSS 地址"
        "（不能包含查询参数、密钥或片段）。"
    )


def _read_local_secret(secret_key: str, secrets_file: Path | None = None) -> str | None:
    """Read an optional local-only secret from gitignored config/secrets.local.json."""
    candidate = secrets_file or Path("config/secrets.local.json")
    if not candidate.is_file():
        return None
    try:
        data = json.loads(candidate.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    val = data.get(secret_key)
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def resolve_secret(env_var: str, local_key: str, secrets_file: Path | None = None) -> str | None:
    """Resolve a secret from environment variable first, then gitignored local secret file."""
    if env_var:
        env_val = os.environ.get(env_var, "").strip()
        if env_val:
            return env_val
    return _read_local_secret(local_key, secrets_file=secrets_file)


def resolve_provider_api_key(
    provider: str,
    *,
    api_key_env: str = "",
    secrets_file: Path | None = None,
) -> str | None:
    """Resolve a Mode 3 realtime provider API key without requiring a single shared key.

    Precedence:
    1. Explicit ``api_key_env`` environment variable if set and non-empty (except
       the shared default ``LX04_REALTIME_API_KEY`` for Gemini Live).
    2. Provider-specific environment variables.
    3. Provider-specific local secret keys in ``config/secrets.local.json``.
    4. Legacy fallback ``realtime_api_key`` (not used by Gemini Live).
    """
    normalized = (provider or "").strip().lower()
    uses_shared_key = normalized != "gemini_live"
    if api_key_env and (uses_shared_key or api_key_env != "LX04_REALTIME_API_KEY"):
        env_val = os.environ.get(api_key_env, "").strip()
        if env_val:
            return env_val

    for env_name in REALTIME_PROVIDER_ENV_VARS.get(normalized, ()):
        env_val = os.environ.get(env_name, "").strip()
        if env_val:
            return env_val

    for local_key in REALTIME_PROVIDER_LOCAL_SECRET_KEYS.get(normalized, ()):
        val = _read_local_secret(local_key, secrets_file=secrets_file)
        if val:
            return val

    return _read_local_secret("realtime_api_key", secrets_file=secrets_file) if uses_shared_key else None


def save_local_secrets(updates: dict[str, str | None], secrets_file: Path | None = None) -> Path:
    """Persist local-only secrets into gitignored config/secrets.local.json."""
    target = secrets_file or Path("config/secrets.local.json")
    existing: dict[str, str] = {}
    if target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = {str(k): str(v) for k, v in loaded.items() if isinstance(v, str)}
        except (OSError, json.JSONDecodeError):
            existing = {}

    for key, value in updates.items():
        if value is None:
            continue
        cleaned = value.strip()
        if cleaned:
            existing[key] = cleaned
        else:
            existing.pop(key, None)

    target.parent.mkdir(parents=True, exist_ok=True)
    # Cloud clients read this file from worker threads; never expose a partial write.
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=target.parent, prefix=".secrets-", suffix=".tmp", delete=False
    ) as stream:
        temp_path = Path(stream.name)
        try:
            stream.write(json.dumps(existing, ensure_ascii=False, indent=2) + "\n")
            stream.close()
            temp_path.replace(target)
        finally:
            temp_path.unlink(missing_ok=True)
    return target


@dataclass(frozen=True)
class LogcatPatternConfig:
    """Configurable regex patterns for logcat bypass leads (MUST verify on real SP5.5 hardware).

    NOTE: Goldloli/xiaoai-deepseek-lx04 verified its logcat path on stock 2.42.118.
    After flashing community mod SP5.5, exact log tags/paths MUST be verified on hardware.
    """

    wake_heard_regex: str = r"from\(0\)=VPM"
    arbitration_won_regex: str = r"from\(1\)=MDSPPECH.*WAKEUP_NORMAL"
    tts_card_regex: str = r"TtsCard"
    asr_final_regex: str = ""


@dataclass(frozen=True)
class DeviceConfig:
    expected_model: str = SUPPORTED_DEVICE_MODEL
    device_id: str = "lx04-desk-01"
    device_name: str = "老爱桌面"
    firmware_target: str = "sp5.5"
    source_mode: str = "mock"
    logcat_patterns: LogcatPatternConfig = field(default_factory=LogcatPatternConfig)


@dataclass(frozen=True)
class ConversationConfig:
    """Top-level conversation mode selection (Basic Settings)."""

    mode: str = "onebot"
    disable_mijia_in_stock_mode: bool = False


@dataclass(frozen=True)
class RealtimeConnectionProfile:
    """Only the connection fields are saved/restored when changing providers."""

    provider: str = "openai_realtime"
    endpoint_url: str = "wss://<REALTIME_BACKEND_HOST>/v1/realtime"
    api_key_env: str = "LX04_REALTIME_API_KEY"
    model: str = ""
    voice: str = "default"

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> RealtimeConnectionProfile:
        return cls(**{name: str(raw.get(name, default)) for name, default in asdict(cls()).items()})

    def public_endpoint(self) -> str:
        if self.provider == "gemini_live":
            try:
                resolve_gemini_live_endpoint(self.endpoint_url)
            except ConfigError:
                return ""
        return self.endpoint_url


@dataclass(frozen=True)
class RealtimeVoiceConfig(RealtimeConnectionProfile):
    """Mode 3 voice configuration; conversation audio bypasses OneBot."""

    system_prompt: str = DEFAULT_REALTIME_SYSTEM_PROMPT
    handoff_after_xiaoai_wake: bool = True
    auto_reconnect: bool = True
    standby_connection: RealtimeConnectionProfile | None = None

    def connection_profile(self) -> RealtimeConnectionProfile:
        return RealtimeConnectionProfile(self.provider, self.endpoint_url, self.api_key_env, self.model, self.voice)

    def resolve_api_key(self, secrets_file: Path | None = None) -> str | None:
        return resolve_provider_api_key(
            self.provider,
            api_key_env=self.api_key_env,
            secrets_file=secrets_file,
        )

    def resolve_system_prompt(self) -> str:
        """Return normalized provider-agnostic session system prompt (empty string disables injection)."""
        return (self.system_prompt or "").strip()


@dataclass(frozen=True)
class RealtimeLocalAgentSettings:
    """Host-side productivity agent invoked from Mode 3 tool calls (default disabled)."""

    enabled: bool = False
    mode: str = "stub"
    timeout_seconds: float = 90.0
    subprocess_argv: tuple[str, ...] = ()
    max_output_chars: int = 4000
    declare_tools: bool = True


@dataclass(frozen=True)
class PipelineConfig:
    wake_source: str = "native_xiaoai"
    wake_word: str = "小爱同学"
    takeover_on_arbitration_won: bool = True
    # Multi-device safe default: wait for MDSPPECH WAKEUP_NORMAL ("arbitration_won").
    # Opt-in "local_vpm_single_device" only when confirmed single-device room.
    wake_trigger_policy: str = "arbitration_won"
    # When true and realtime Doubao is configured, device sync may promote VPM fast wake
    # (still aborted on WAKEUP_CANCEL / msg=5009). Keep false in multi-XiaoAI homes.
    single_device_fast_wake: bool = False
    asr_timeout_seconds: float = 10.0
    agent_reply_timeout_seconds: float = 90.0
    asr_dedup_window_seconds: float = 3.0
    allow_barge_in_on_new_wake: bool = True


@dataclass(frozen=True)
class OneBotConfig:
    mode: str = "mock"
    backend_type: str = ""
    host: str = "127.0.0.1"
    port: int = 6199
    reverse_ws_url: str = "ws://127.0.0.1:6199/ws"
    forward_ws_host: str = "127.0.0.1"
    forward_ws_port: int = 8080
    access_token_env: str = "LX04_ONEBOT_ACCESS_TOKEN"
    self_id: int = 100000001
    user_id: int = 200000001
    user_nickname: str = "LX04用户"
    message_type: str = "private"
    group_id: int = 0
    auto_reconnect: bool = True
    heartbeat_interval_seconds: float = 30.0
    reconnect_interval_seconds: float = 5.0

    def resolve_access_token(self, secrets_file: Path | None = None) -> str | None:
        """Read optional access token from environment variable or local secret file only."""
        return resolve_secret(self.access_token_env, "onebot_access_token", secrets_file=secrets_file)


def infer_onebot_backend_type(onebot: OneBotConfig) -> str:
    """Resolve user-facing backend preset from explicit backend_type or legacy onebot.mode."""
    explicit = (onebot.backend_type or "").strip().lower()
    if explicit and explicit in SUPPORTED_ONEBOT_BACKEND_TYPES:
        return explicit
    mode = (onebot.mode or "").strip().lower()
    if mode == "local_echo_ws":
        return "local_echo"
    if mode == "mock":
        return "offline_mock"
    if mode == "forward_ws":
        return "custom"
    return "astrbot"


@dataclass(frozen=True)
class TTSConfig:
    audio_source: str = "device_local"
    provider: str = "auto"
    voice: str = "default"
    rate: float = 1.0
    volume: int = 85
    play_audio: bool = True
    save_audio: bool = True
    output_dir: str = "audio_cache"
    edge_tts_voice: str = "zh-CN-XiaoxiaoNeural"
    local_command: tuple[str, ...] = ()
    local_command_pass_stdin: bool = True
    http_endpoint: str = "http://127.0.0.1:5000/tts"
    http_timeout_seconds: float = 15.0
    http_voice: str = "default"
    http_api_key_env: str = "LX04_TTS_API_KEY"
    # Xiaomi MiMo Open Platform TTS (mimo-v2.5-tts). Official pricing marks TTS as 限时免费.
    mimo_base_url: str = "https://api.xiaomimimo.com/v1"
    mimo_model: str = "mimo-v2.5-tts"
    mimo_voice: str = "茉莉"
    mimo_api_key_env: str = "MIMO_API_KEY"
    mimo_timeout_seconds: float = 60.0
    mimo_style_prompt: str = (
        "用自然、清晰、温和的中文女声播报，语速适中，适合桌面助手短回复，不要额外发挥。"
    )
    mimo_audio_format: str = "wav"

    def resolve_http_api_key(self, secrets_file: Path | None = None) -> str | None:
        return resolve_secret(self.http_api_key_env, "tts_http_api_key", secrets_file=secrets_file)

    def resolve_mimo_api_key(self, secrets_file: Path | None = None) -> str | None:
        """Resolve MiMo API key: env MIMO_API_KEY / LX04_MIMO_API_KEY, then secrets.local.json."""
        for env_name in (self.mimo_api_key_env, "MIMO_API_KEY", "LX04_MIMO_API_KEY"):
            if not env_name:
                continue
            env_val = os.environ.get(env_name, "").strip()
            if env_val:
                return env_val
        for local_key in ("MIMO_API_KEY", "mimo_api_key"):
            val = _read_local_secret(local_key, secrets_file=secrets_file)
            if val:
                return val
        return None


@dataclass(frozen=True)
class DisplayConfig:
    """On-speaker Aora Bot avatar and screen settings (also previewable in PC browser)."""

    theme: str = "dot-classic"
    aora_character: str = "dot"
    aora_style: str = "vector"
    aora_variant: str = "solid"
    aora_color: str = ""
    aora_face: str = ""
    expression_pack_dir: str = "config/expression_packs"
    show_subtitles: bool = True
    subtitle_font_size: int = 20
    # Empty color = auto contrast against the desktop background.
    subtitle_text_color: str = ""
    # Empty font = page default CJK stack. Safe CSS font-family stack string.
    subtitle_font_family: str = ""
    idle_mode: str = "orb"
    brightness: int = 80
    auto_screen_off_seconds: int = 300
    idle_label: str = "待机中"
    listening_label: str = "聆听中…"
    thinking_label: str = "思考中…"
    speaking_label: str = "播报中"


@dataclass(frozen=True)
class MaintenanceConfig:
    """Device maintenance settings (PIN stays local/env, never in repo)."""

    settings_pin_enabled: bool = False
    settings_pin_env: str = "LX04_SETTINGS_PIN"
    log_level: str = "INFO"

    def resolve_settings_pin(self, secrets_file: Path | None = None) -> str | None:
        return resolve_secret(self.settings_pin_env, "settings_pin", secrets_file=secrets_file)


@dataclass(frozen=True)
class WebConfig:
    """Unified Settings + Emotion Orb + Status Preview local HTTP server config.

    Default port is 8875 so it never conflicts with PhoneBox PC admin (:8765).
    """

    host: str = "127.0.0.1"
    port: int = DEFAULT_WEB_PORT
    status_data_file: str = "config/status.sample.json"


@dataclass(frozen=True)
class PhoneBoxConfig:
    """Official PhoneBox public-API integration settings (Pages + Custom HTML + webhooks).

    Uses ONLY public PhoneBox endpoints (GET/PUT /api/settings, POST /api/goto/<page>,
    POST /api/push/<key>). Never decompiles, forks, or vendors PhoneBox APK.
    """

    enabled: bool = True
    agent_url: str = "http://127.0.0.1:8765"
    orb_page_id: str = "laoai-orb"
    # PhoneBox 侧只保留一个桌面形象页，标题统一为「老爱桌宠」（内容由所选形象决定）。
    orb_page_title: str = "老爱桌宠"
    orb_page_icon: str = "⚪"
    home_page: str = "home"
    idle_return_seconds: int = 300
    public_base_url: str = ""
    # Optional self-hosted desktop-pet PhoneBox page (served by :8875, NO DSH / NO :3080 required).
    # Character clips: default-role .webm pack from PC2005-cloud/dsh-pet (CC BY-NC-SA 4.0).
    dsh_pet_page_id: str = "laoai-dsh-pet"
    dsh_pet_page_title: str = "老爱桌宠"
    dsh_pet_page_icon: str = "🐾"
    # Self-hosted pet character id (see phonebox.dsh_pet.PET_CHARACTERS). "default" keeps
    # the upstream dsh-pet pack; "jiangnianxue" selects 江念雪. Unknown values fall back.
    dsh_pet_character: str = "default"
    # Optional future/legacy external DSH bridge (strictly OFF by default; self-hosted page never uses it).
    dsh_pet_bridge_enabled: bool = False
    dsh_pet_upstream_url: str = ""
    dsh_pet_pet_id: str = "main"
    dsh_pet_sync_work_status: bool = False
    # Configurable desktop background shared by both aora-bot and dsh-pet desktop pages.
    desktop_bg_type: str = "solid"
    desktop_bg_color: str = DEFAULT_DESKTOP_BG_COLOR
    desktop_bg_gradient: str = DEFAULT_DESKTOP_BG_GRADIENT
    desktop_bg_image_url: str = ""


@dataclass(frozen=True)
class DailyManagementBridgeConfig:
    """Placeholder contract config for future OneBot -> Daily Management bridge."""

    enabled: bool = False
    mode: str = "stub"
    upstream_base_url: str = "http://<DAILY_MGMT_HOST>:<PORT>"
    api_token_env: str = "LX04_DAILY_MGMT_TOKEN"
    route_prefixes: tuple[str, ...] = ("日程", "待办", "记一下")

    def resolve_api_token(self, secrets_file: Path | None = None) -> str | None:
        return resolve_secret(self.api_token_env, "daily_mgmt_api_token", secrets_file=secrets_file)


@dataclass(frozen=True)
class ProactiveConfig:
    """Proactive dialogue axis (LAN speak API today; realtime proactive not yet)."""

    mode: str = "turn"  # turn | realtime
    speak_base_url_hint: str = "http://<speaker-lan-ip>:8876"


@dataclass(frozen=True)
class EarlyFeedbackConfig:
    """Host-side early processing feedback (immediate thinking animation + optional short filler)."""

    enabled: bool = True
    speak_filler: bool = True
    filler_phrases: tuple[str, ...] = DEFAULT_EARLY_FEEDBACK_PHRASES
    min_expected_wait_ms: int = 400
    realtime_speak_filler: bool = False


@dataclass(frozen=True)
class ReplyRouterConfig:
    """Optional pre-reply pacing router (e.g. Jev SystemOne choice model). Default OFF.

    Active only when ``enabled=True`` AND an API key is available from env / external jev.env /
    config/secrets.local.json. Secrets are never written into TOML.
    """

    enabled: bool = False
    provider: str = "jev"
    endpoint_url: str = "https://api.typesafe.ai/v1/systemone"
    model: str = "jev-latest"
    timeout_ms: int = 300
    min_confidence: float = 0.65
    api_key_env: str = "JEV_API_KEY"
    key_file_env: str = "LX04_JEV_ENV_FILE"
    key_file_path: str = "~/.lx04-secrets/jev.env"

    def resolve_api_key(self, secrets_file: Path | None = None) -> str | None:
        from lx04_onebot.reply_router import resolve_reply_router_api_key

        return resolve_reply_router_api_key(self, secrets_file=secrets_file)


@dataclass(frozen=True)
class AppConfig:
    device: DeviceConfig = field(default_factory=DeviceConfig)
    conversation: ConversationConfig = field(default_factory=ConversationConfig)
    realtime: RealtimeVoiceConfig = field(default_factory=RealtimeVoiceConfig)
    pipeline: PipelineConfig = field(default_factory=PipelineConfig)
    onebot: OneBotConfig = field(default_factory=OneBotConfig)
    tts: TTSConfig = field(default_factory=TTSConfig)
    display: DisplayConfig = field(default_factory=DisplayConfig)
    early_feedback: EarlyFeedbackConfig = field(default_factory=EarlyFeedbackConfig)
    reply_router: ReplyRouterConfig = field(default_factory=ReplyRouterConfig)
    maintenance: MaintenanceConfig = field(default_factory=MaintenanceConfig)
    web: WebConfig = field(default_factory=WebConfig)
    phonebox: PhoneBoxConfig = field(default_factory=PhoneBoxConfig)
    proactive: ProactiveConfig = field(default_factory=ProactiveConfig)
    realtime_local_agent: RealtimeLocalAgentSettings = field(default_factory=RealtimeLocalAgentSettings)
    daily_management_bridge: DailyManagementBridgeConfig = field(
        default_factory=DailyManagementBridgeConfig
    )


def _as_dict(raw: dict[str, Any], key: str) -> dict[str, Any]:
    section = raw.get(key, {})
    if not isinstance(section, dict):
        raise ConfigError(f"Config section [{key}] must be a table.")
    return section


def validate_config(cfg: AppConfig) -> None:
    """Validate structural invariants and LX04 safety guardrails."""
    model = cfg.device.expected_model.strip().upper()
    if model != SUPPORTED_DEVICE_MODEL:
        raise ConfigError(
            f"Unsupported target device model {cfg.device.expected_model!r}. "
            "lx04-onebot only targets the Xiaomi LX04 speaker."
        )

    if cfg.device.source_mode not in {"mock", "logcat_stub"}:
        raise ConfigError(f"Unknown device.source_mode: {cfg.device.source_mode!r}")

    if cfg.conversation.mode not in SUPPORTED_CONVERSATION_MODES:
        raise ConfigError(f"Unknown conversation.mode: {cfg.conversation.mode!r}")

    if cfg.pipeline.wake_source not in SUPPORTED_WAKE_SOURCES:
        raise ConfigError(f"Unknown pipeline.wake_source: {cfg.pipeline.wake_source!r}")

    if cfg.proactive.mode not in SUPPORTED_PROACTIVE_MODES:
        raise ConfigError(f"Unknown proactive.mode: {cfg.proactive.mode!r}")

    axes = derive_axes_from_legacy(cfg.conversation.mode, cfg.pipeline.wake_source)
    axes["proactive"] = cfg.proactive.mode
    if axes["backend"] == "stock" and axes["wake"] != "native_xiaoai":
        raise ConfigError(
            "Backend 'stock' (official XiaoAI passthrough) requires wake=native_xiaoai; custom KWS is invalid."
        )
    if axes["backend"] == "stock" and axes["dialogue"] != "turn":
        raise ConfigError("Backend 'stock' only supports turn dialogue (official passthrough).")

    if cfg.conversation.mode == "stock_xiaoai" and cfg.pipeline.wake_source != "native_xiaoai":
        raise ConfigError(
            "In stock_xiaoai mode, wake_source must be 'native_xiaoai' (custom KWS is invalid for stock Xiaoai)."
        )

    if cfg.conversation.mode == "stock_xiaoai" and cfg.conversation.disable_mijia_in_stock_mode:
        raise ConfigError(
            "In stock_xiaoai mode, Mi Home (米家) MUST NOT be disabled "
            "(conversation.disable_mijia_in_stock_mode must be false)."
        )

    if cfg.realtime.provider not in SUPPORTED_REALTIME_PROVIDERS:
        raise ConfigError(f"Unknown realtime.provider: {cfg.realtime.provider!r}")
    for profile in (cfg.realtime, cfg.realtime.standby_connection):
        if profile is not None and profile.provider == "gemini_live":
            resolve_gemini_live_endpoint(profile.endpoint_url)

    if cfg.onebot.mode not in SUPPORTED_ONEBOT_MODES:
        raise ConfigError(f"Unknown onebot.mode: {cfg.onebot.mode!r}")

    if cfg.onebot.backend_type not in SUPPORTED_ONEBOT_BACKEND_TYPES:
        raise ConfigError(f"Unknown onebot.backend_type: {cfg.onebot.backend_type!r}")

    if not (1 <= cfg.onebot.port <= 65535) or not (1 <= cfg.onebot.forward_ws_port <= 65535):
        raise ConfigError("OneBot port numbers must be in range 1..65535.")

    if cfg.onebot.message_type not in {"private", "group"}:
        raise ConfigError(f"Unsupported onebot.message_type: {cfg.onebot.message_type!r}")

    if cfg.onebot.message_type == "group" and cfg.onebot.group_id <= 0:
        raise ConfigError("onebot.group_id must be a positive integer when message_type='group'.")

    if cfg.tts.audio_source not in SUPPORTED_TTS_AUDIO_SOURCES:
        raise ConfigError(f"Unknown tts.audio_source: {cfg.tts.audio_source!r}")

    if cfg.tts.provider not in SUPPORTED_TTS_PROVIDERS:
        raise ConfigError(f"Unknown tts.provider: {cfg.tts.provider!r}")

    if not (0.5 <= cfg.tts.rate <= 2.0):
        raise ConfigError("tts.rate must be between 0.5 and 2.0.")

    if not (0 <= cfg.tts.volume <= 100):
        raise ConfigError("tts.volume must be between 0 and 100.")

    if cfg.pipeline.wake_trigger_policy not in SUPPORTED_WAKE_TRIGGER_POLICIES:
        raise ConfigError(
            f"Unsupported pipeline.wake_trigger_policy: {cfg.pipeline.wake_trigger_policy!r} "
            f"(supported: {', '.join(SUPPORTED_WAKE_TRIGGER_POLICIES)})."
        )

    if cfg.pipeline.asr_timeout_seconds <= 0 or cfg.pipeline.agent_reply_timeout_seconds <= 0:
        raise ConfigError("Pipeline timeout values must be positive.")

    if cfg.display.idle_mode not in SUPPORTED_IDLE_MODES:
        raise ConfigError(f"Unknown display.idle_mode: {cfg.display.idle_mode!r}")

    if cfg.display.aora_style not in SUPPORTED_AORA_STYLES:
        raise ConfigError(f"Unknown display.aora_style: {cfg.display.aora_style!r}")

    if not (10 <= cfg.display.brightness <= 100):
        raise ConfigError("display.brightness must be between 10 and 100.")

    if not (12 <= cfg.display.subtitle_font_size <= 48):
        raise ConfigError("display.subtitle_font_size must be between 12 and 48.")

    subtitle_color = (cfg.display.subtitle_text_color or "").strip()
    if subtitle_color and not _HEX_COLOR_RE.match(subtitle_color):
        raise ConfigError("display.subtitle_text_color must be empty or a #RGB/#RRGGBB color.")

    subtitle_font = (cfg.display.subtitle_font_family or "").strip()
    if len(subtitle_font) > 160 or any(ch in subtitle_font for ch in "\\;{}<>\r\n"):
        raise ConfigError("display.subtitle_font_family contains unsafe characters.")

    if cfg.display.auto_screen_off_seconds < 0:
        raise ConfigError("display.auto_screen_off_seconds cannot be negative.")

    if cfg.early_feedback.min_expected_wait_ms < 0:
        raise ConfigError("early_feedback.min_expected_wait_ms cannot be negative.")

    if cfg.reply_router.provider not in {"jev"}:
        raise ConfigError(f"Unsupported reply_router.provider: {cfg.reply_router.provider!r}")

    if cfg.reply_router.timeout_ms <= 0 or cfg.reply_router.timeout_ms > 30000:
        raise ConfigError("reply_router.timeout_ms must be between 1 and 30000.")

    if not (0.0 <= cfg.reply_router.min_confidence <= 1.0):
        raise ConfigError("reply_router.min_confidence must be between 0.0 and 1.0.")

    if cfg.reply_router.endpoint_url and not cfg.reply_router.endpoint_url.startswith(
        ("http://", "https://")
    ):
        raise ConfigError("reply_router.endpoint_url must start with 'http://' or 'https://'.")

    if not (1 <= cfg.web.port <= 65535):
        raise ConfigError("web.port must be in range 1..65535.")

    if cfg.phonebox.idle_return_seconds < 0:
        raise ConfigError("phonebox.idle_return_seconds cannot be negative.")

    if cfg.phonebox.dsh_pet_upstream_url:
        if not cfg.phonebox.dsh_pet_upstream_url.startswith(("http://", "https://")):
            raise ConfigError(
                "phonebox.dsh_pet_upstream_url must start with 'http://' or 'https://'."
            )

    if cfg.phonebox.desktop_bg_type not in SUPPORTED_DESKTOP_BG_TYPES:
        raise ConfigError(f"Unknown phonebox.desktop_bg_type: {cfg.phonebox.desktop_bg_type!r}")

    if not _HEX_COLOR_RE.match(cfg.phonebox.desktop_bg_color):
        raise ConfigError(
            f"phonebox.desktop_bg_color must be a hex color like '#000000', got {cfg.phonebox.desktop_bg_color!r}"
        )

    if cfg.phonebox.desktop_bg_gradient and not _SAFE_GRADIENT_RE.match(cfg.phonebox.desktop_bg_gradient):
        raise ConfigError(
            "phonebox.desktop_bg_gradient must be a safe CSS linear-gradient(...) or radial-gradient(...)."
        )

    if cfg.phonebox.desktop_bg_image_url and not _SAFE_BG_IMAGE_URL_RE.match(
        cfg.phonebox.desktop_bg_image_url
    ):
        raise ConfigError(
            "phonebox.desktop_bg_image_url must be empty, '/static/...', or a valid http(s):// URL."
        )

    if cfg.daily_management_bridge.mode not in {"stub"}:
        raise ConfigError(
            f"Unsupported daily_management_bridge.mode: {cfg.daily_management_bridge.mode!r}. "
            "Only 'stub' placeholder exists before the bridge is implemented."
        )

    rla_mode = (cfg.realtime_local_agent.mode or "stub").strip().lower()
    if rla_mode not in SUPPORTED_REALTIME_LOCAL_AGENT_MODES:
        raise ConfigError(
            f"Unknown realtime_local_agent.mode: {cfg.realtime_local_agent.mode!r} "
            f"(supported: {', '.join(SUPPORTED_REALTIME_LOCAL_AGENT_MODES)})."
        )


def parse_config_dict(raw: dict[str, Any]) -> AppConfig:
    """Build and validate an AppConfig from a parsed dict."""
    dev_raw = _as_dict(raw, "device")
    pat_raw = dev_raw.get("logcat_patterns", {})
    if not isinstance(pat_raw, dict):
        raise ConfigError("Config section [device.logcat_patterns] must be a table.")

    patterns = LogcatPatternConfig(
        wake_heard_regex=str(pat_raw.get("wake_heard_regex", LogcatPatternConfig.wake_heard_regex)),
        arbitration_won_regex=str(
            pat_raw.get("arbitration_won_regex", LogcatPatternConfig.arbitration_won_regex)
        ),
        tts_card_regex=str(pat_raw.get("tts_card_regex", LogcatPatternConfig.tts_card_regex)),
        asr_final_regex=str(pat_raw.get("asr_final_regex", LogcatPatternConfig.asr_final_regex)),
    )

    device = DeviceConfig(
        expected_model=str(dev_raw.get("expected_model", SUPPORTED_DEVICE_MODEL)),
        device_id=str(dev_raw.get("device_id", DeviceConfig.device_id)),
        device_name=str(dev_raw.get("device_name", DeviceConfig.device_name)),
        firmware_target=str(dev_raw.get("firmware_target", DeviceConfig.firmware_target)),
        source_mode=str(dev_raw.get("source_mode", DeviceConfig.source_mode)),
        logcat_patterns=patterns,
    )

    conv_raw = _as_dict(raw, "conversation")
    conversation = ConversationConfig(
        mode=normalize_conversation_mode(str(conv_raw.get("mode", ConversationConfig.mode))),
        disable_mijia_in_stock_mode=bool(
            conv_raw.get("disable_mijia_in_stock_mode", ConversationConfig.disable_mijia_in_stock_mode)
        ),
    )

    rt_raw = _as_dict(raw, "realtime")
    standby_raw = _as_dict(rt_raw, "standby")
    raw_rt_prompt = rt_raw.get("system_prompt", RealtimeVoiceConfig.system_prompt)
    if not isinstance(raw_rt_prompt, str):
        raise ConfigError("realtime.system_prompt must be a string.")
    realtime = RealtimeVoiceConfig(
        provider=str(rt_raw.get("provider", RealtimeVoiceConfig.provider)),
        endpoint_url=str(rt_raw.get("endpoint_url", RealtimeVoiceConfig.endpoint_url)),
        api_key_env=str(rt_raw.get("api_key_env", RealtimeVoiceConfig.api_key_env)),
        model=str(rt_raw.get("model", RealtimeVoiceConfig.model)),
        voice=str(rt_raw.get("voice", RealtimeVoiceConfig.voice)),
        system_prompt=raw_rt_prompt,
        handoff_after_xiaoai_wake=bool(
            rt_raw.get("handoff_after_xiaoai_wake", RealtimeVoiceConfig.handoff_after_xiaoai_wake)
        ),
        auto_reconnect=bool(rt_raw.get("auto_reconnect", RealtimeVoiceConfig.auto_reconnect)),
        standby_connection=RealtimeConnectionProfile.from_mapping(standby_raw) if standby_raw else None,
    )

    pipe_raw = _as_dict(raw, "pipeline")
    pipeline = PipelineConfig(
        wake_source=str(pipe_raw.get("wake_source", PipelineConfig.wake_source)).strip().lower()
        or PipelineConfig.wake_source,
        wake_word=str(pipe_raw.get("wake_word", PipelineConfig.wake_word)),
        takeover_on_arbitration_won=bool(
            pipe_raw.get("takeover_on_arbitration_won", PipelineConfig.takeover_on_arbitration_won)
        ),
        wake_trigger_policy=str(
            pipe_raw.get("wake_trigger_policy", PipelineConfig.wake_trigger_policy)
        ).strip().lower()
        or PipelineConfig.wake_trigger_policy,
        single_device_fast_wake=bool(
            pipe_raw.get("single_device_fast_wake", PipelineConfig.single_device_fast_wake)
        ),
        asr_timeout_seconds=float(
            pipe_raw.get("asr_timeout_seconds", PipelineConfig.asr_timeout_seconds)
        ),
        agent_reply_timeout_seconds=float(
            pipe_raw.get("agent_reply_timeout_seconds", PipelineConfig.agent_reply_timeout_seconds)
        ),
        asr_dedup_window_seconds=float(
            pipe_raw.get("asr_dedup_window_seconds", PipelineConfig.asr_dedup_window_seconds)
        ),
        allow_barge_in_on_new_wake=bool(
            pipe_raw.get("allow_barge_in_on_new_wake", PipelineConfig.allow_barge_in_on_new_wake)
        ),
    )

    ob_raw = _as_dict(raw, "onebot")
    onebot = OneBotConfig(
        mode=str(ob_raw.get("mode", OneBotConfig.mode)),
        backend_type=str(ob_raw.get("backend_type", OneBotConfig.backend_type)).strip().lower(),
        host=str(ob_raw.get("host", OneBotConfig.host)),
        port=int(ob_raw.get("port", OneBotConfig.port)),
        reverse_ws_url=str(ob_raw.get("reverse_ws_url", OneBotConfig.reverse_ws_url)),
        forward_ws_host=str(ob_raw.get("forward_ws_host", OneBotConfig.forward_ws_host)),
        forward_ws_port=int(ob_raw.get("forward_ws_port", OneBotConfig.forward_ws_port)),
        access_token_env=str(ob_raw.get("access_token_env", OneBotConfig.access_token_env)),
        self_id=int(ob_raw.get("self_id", OneBotConfig.self_id)),
        user_id=int(ob_raw.get("user_id", OneBotConfig.user_id)),
        user_nickname=str(ob_raw.get("user_nickname", OneBotConfig.user_nickname)),
        message_type=str(ob_raw.get("message_type", OneBotConfig.message_type)),
        group_id=int(ob_raw.get("group_id", OneBotConfig.group_id)),
        auto_reconnect=bool(ob_raw.get("auto_reconnect", OneBotConfig.auto_reconnect)),
        heartbeat_interval_seconds=float(
            ob_raw.get("heartbeat_interval_seconds", OneBotConfig.heartbeat_interval_seconds)
        ),
        reconnect_interval_seconds=float(
            ob_raw.get("reconnect_interval_seconds", OneBotConfig.reconnect_interval_seconds)
        ),
    )

    tts_raw = _as_dict(raw, "tts")
    raw_cmd = tts_raw.get("local_command", [])
    if not isinstance(raw_cmd, list) or not all(isinstance(item, str) for item in raw_cmd):
        raise ConfigError("tts.local_command must be a list of strings.")
    tts = TTSConfig(
        audio_source=str(tts_raw.get("audio_source", TTSConfig.audio_source)),
        provider=str(tts_raw.get("provider", TTSConfig.provider)),
        voice=str(tts_raw.get("voice", TTSConfig.voice)),
        rate=float(tts_raw.get("rate", TTSConfig.rate)),
        volume=int(tts_raw.get("volume", TTSConfig.volume)),
        play_audio=bool(tts_raw.get("play_audio", TTSConfig.play_audio)),
        save_audio=bool(tts_raw.get("save_audio", TTSConfig.save_audio)),
        output_dir=str(tts_raw.get("output_dir", TTSConfig.output_dir)),
        edge_tts_voice=str(tts_raw.get("edge_tts_voice", TTSConfig.edge_tts_voice)),
        local_command=tuple(raw_cmd),
        local_command_pass_stdin=bool(
            tts_raw.get("local_command_pass_stdin", TTSConfig.local_command_pass_stdin)
        ),
        http_endpoint=str(tts_raw.get("http_endpoint", TTSConfig.http_endpoint)),
        http_timeout_seconds=float(
            tts_raw.get("http_timeout_seconds", TTSConfig.http_timeout_seconds)
        ),
        http_voice=str(tts_raw.get("http_voice", TTSConfig.http_voice)),
        http_api_key_env=str(tts_raw.get("http_api_key_env", TTSConfig.http_api_key_env)),
        mimo_base_url=str(tts_raw.get("mimo_base_url", TTSConfig.mimo_base_url)),
        mimo_model=str(tts_raw.get("mimo_model", TTSConfig.mimo_model)),
        mimo_voice=str(tts_raw.get("mimo_voice", TTSConfig.mimo_voice)),
        mimo_api_key_env=str(tts_raw.get("mimo_api_key_env", TTSConfig.mimo_api_key_env)),
        mimo_timeout_seconds=float(
            tts_raw.get("mimo_timeout_seconds", TTSConfig.mimo_timeout_seconds)
        ),
        mimo_style_prompt=str(tts_raw.get("mimo_style_prompt", TTSConfig.mimo_style_prompt)),
        mimo_audio_format=str(tts_raw.get("mimo_audio_format", TTSConfig.mimo_audio_format)),
    )

    disp_raw = _as_dict(raw, "display")
    display = DisplayConfig(
        theme=str(disp_raw.get("theme", DisplayConfig.theme)),
        aora_character=str(disp_raw.get("aora_character", DisplayConfig.aora_character)),
        aora_style=str(disp_raw.get("aora_style", DisplayConfig.aora_style)),
        aora_variant=str(disp_raw.get("aora_variant", DisplayConfig.aora_variant)),
        aora_color=str(disp_raw.get("aora_color", DisplayConfig.aora_color)),
        aora_face=str(disp_raw.get("aora_face", DisplayConfig.aora_face)),
        expression_pack_dir=str(
            disp_raw.get("expression_pack_dir", DisplayConfig.expression_pack_dir)
        ),
        show_subtitles=bool(disp_raw.get("show_subtitles", DisplayConfig.show_subtitles)),
        subtitle_font_size=int(disp_raw.get("subtitle_font_size", DisplayConfig.subtitle_font_size)),
        subtitle_text_color=str(
            disp_raw.get("subtitle_text_color", DisplayConfig.subtitle_text_color)
        ).strip(),
        subtitle_font_family=str(
            disp_raw.get("subtitle_font_family", DisplayConfig.subtitle_font_family)
        ).strip(),
        idle_mode=str(disp_raw.get("idle_mode", DisplayConfig.idle_mode)),
        brightness=int(disp_raw.get("brightness", DisplayConfig.brightness)),
        auto_screen_off_seconds=int(
            disp_raw.get("auto_screen_off_seconds", DisplayConfig.auto_screen_off_seconds)
        ),
        idle_label=str(disp_raw.get("idle_label", DisplayConfig.idle_label)),
        listening_label=str(disp_raw.get("listening_label", DisplayConfig.listening_label)),
        thinking_label=str(disp_raw.get("thinking_label", DisplayConfig.thinking_label)),
        speaking_label=str(disp_raw.get("speaking_label", DisplayConfig.speaking_label)),
    )

    ef_raw = _as_dict(raw, "early_feedback") if "early_feedback" in raw else {}
    raw_fillers = ef_raw.get("filler_phrases", list(EarlyFeedbackConfig.filler_phrases))
    if not isinstance(raw_fillers, list) or not all(isinstance(p, str) for p in raw_fillers):
        raise ConfigError("early_feedback.filler_phrases must be a list of strings.")
    cleaned_fillers = tuple(p.strip() for p in raw_fillers if p.strip())
    early_feedback = EarlyFeedbackConfig(
        enabled=bool(ef_raw.get("enabled", EarlyFeedbackConfig.enabled)),
        speak_filler=bool(ef_raw.get("speak_filler", EarlyFeedbackConfig.speak_filler)),
        filler_phrases=cleaned_fillers,
        min_expected_wait_ms=int(
            ef_raw.get("min_expected_wait_ms", EarlyFeedbackConfig.min_expected_wait_ms)
        ),
        realtime_speak_filler=bool(
            ef_raw.get("realtime_speak_filler", EarlyFeedbackConfig.realtime_speak_filler)
        ),
    )

    rr_raw = _as_dict(raw, "reply_router") if "reply_router" in raw else {}
    reply_router = ReplyRouterConfig(
        enabled=bool(rr_raw.get("enabled", ReplyRouterConfig.enabled)),
        provider=str(rr_raw.get("provider", ReplyRouterConfig.provider)).strip().lower()
        or ReplyRouterConfig.provider,
        endpoint_url=str(rr_raw.get("endpoint_url", ReplyRouterConfig.endpoint_url)).strip()
        or ReplyRouterConfig.endpoint_url,
        model=str(rr_raw.get("model", ReplyRouterConfig.model)).strip()
        or ReplyRouterConfig.model,
        timeout_ms=int(rr_raw.get("timeout_ms", ReplyRouterConfig.timeout_ms)),
        min_confidence=float(rr_raw.get("min_confidence", ReplyRouterConfig.min_confidence)),
        api_key_env=str(rr_raw.get("api_key_env", ReplyRouterConfig.api_key_env)).strip()
        or ReplyRouterConfig.api_key_env,
        key_file_env=str(rr_raw.get("key_file_env", ReplyRouterConfig.key_file_env)).strip()
        or ReplyRouterConfig.key_file_env,
        key_file_path=str(rr_raw.get("key_file_path", ReplyRouterConfig.key_file_path)).strip()
        or ReplyRouterConfig.key_file_path,
    )

    maint_raw = _as_dict(raw, "maintenance")
    maintenance = MaintenanceConfig(
        settings_pin_enabled=bool(
            maint_raw.get("settings_pin_enabled", MaintenanceConfig.settings_pin_enabled)
        ),
        settings_pin_env=str(maint_raw.get("settings_pin_env", MaintenanceConfig.settings_pin_env)),
        log_level=str(maint_raw.get("log_level", MaintenanceConfig.log_level)),
    )

    web_raw = _as_dict(raw, "web")
    web = WebConfig(
        host=str(web_raw.get("host", WebConfig.host)),
        port=int(web_raw.get("port", WebConfig.port)),
        status_data_file=str(web_raw.get("status_data_file", WebConfig.status_data_file)),
    )

    pb_raw = _as_dict(raw, "phonebox")
    phonebox = PhoneBoxConfig(
        enabled=bool(pb_raw.get("enabled", PhoneBoxConfig.enabled)),
        agent_url=str(pb_raw.get("agent_url", PhoneBoxConfig.agent_url)).strip().rstrip("/")
        or PhoneBoxConfig.agent_url,
        orb_page_id=str(pb_raw.get("orb_page_id", PhoneBoxConfig.orb_page_id)).strip()
        or PhoneBoxConfig.orb_page_id,
        orb_page_title=str(pb_raw.get("orb_page_title", PhoneBoxConfig.orb_page_title)).strip()
        or PhoneBoxConfig.orb_page_title,
        orb_page_icon=str(pb_raw.get("orb_page_icon", PhoneBoxConfig.orb_page_icon)).strip()
        or PhoneBoxConfig.orb_page_icon,
        home_page=str(pb_raw.get("home_page", PhoneBoxConfig.home_page)).strip()
        or PhoneBoxConfig.home_page,
        idle_return_seconds=int(pb_raw.get("idle_return_seconds", PhoneBoxConfig.idle_return_seconds)),
        public_base_url=str(pb_raw.get("public_base_url", PhoneBoxConfig.public_base_url)).strip().rstrip("/"),
        dsh_pet_page_id=str(pb_raw.get("dsh_pet_page_id", PhoneBoxConfig.dsh_pet_page_id)).strip()
        or PhoneBoxConfig.dsh_pet_page_id,
        dsh_pet_page_title=str(pb_raw.get("dsh_pet_page_title", PhoneBoxConfig.dsh_pet_page_title)).strip()
        or PhoneBoxConfig.dsh_pet_page_title,
        dsh_pet_page_icon=str(pb_raw.get("dsh_pet_page_icon", PhoneBoxConfig.dsh_pet_page_icon)).strip()
        or PhoneBoxConfig.dsh_pet_page_icon,
        dsh_pet_character=_normalize_dsh_pet_character(
            pb_raw.get("dsh_pet_character", PhoneBoxConfig.dsh_pet_character)
        ),
        dsh_pet_bridge_enabled=bool(
            pb_raw.get("dsh_pet_bridge_enabled", PhoneBoxConfig.dsh_pet_bridge_enabled)
        ),
        dsh_pet_upstream_url=str(
            pb_raw.get("dsh_pet_upstream_url", PhoneBoxConfig.dsh_pet_upstream_url)
        ).strip().rstrip("/"),
        dsh_pet_pet_id=str(pb_raw.get("dsh_pet_pet_id", PhoneBoxConfig.dsh_pet_pet_id)).strip()
        or PhoneBoxConfig.dsh_pet_pet_id,
        dsh_pet_sync_work_status=bool(
            pb_raw.get("dsh_pet_sync_work_status", PhoneBoxConfig.dsh_pet_sync_work_status)
        ),
        desktop_bg_type=str(
            pb_raw.get("desktop_bg_type", PhoneBoxConfig.desktop_bg_type)
        ).strip().lower()
        or PhoneBoxConfig.desktop_bg_type,
        desktop_bg_color=str(
            pb_raw.get("desktop_bg_color", PhoneBoxConfig.desktop_bg_color)
        ).strip()
        or PhoneBoxConfig.desktop_bg_color,
        desktop_bg_gradient=str(
            pb_raw.get("desktop_bg_gradient", PhoneBoxConfig.desktop_bg_gradient)
        ).strip()
        or PhoneBoxConfig.desktop_bg_gradient,
        desktop_bg_image_url=str(
            pb_raw.get("desktop_bg_image_url", PhoneBoxConfig.desktop_bg_image_url)
        ).strip(),
    )

    br_raw = _as_dict(raw, "daily_management_bridge")
    raw_prefixes = br_raw.get("route_prefixes", list(DailyManagementBridgeConfig.route_prefixes))
    if not isinstance(raw_prefixes, list) or not all(isinstance(p, str) for p in raw_prefixes):
        raise ConfigError("daily_management_bridge.route_prefixes must be a list of strings.")
    bridge = DailyManagementBridgeConfig(
        enabled=bool(br_raw.get("enabled", DailyManagementBridgeConfig.enabled)),
        mode=str(br_raw.get("mode", DailyManagementBridgeConfig.mode)),
        upstream_base_url=str(
            br_raw.get("upstream_base_url", DailyManagementBridgeConfig.upstream_base_url)
        ),
        api_token_env=str(br_raw.get("api_token_env", DailyManagementBridgeConfig.api_token_env)),
        route_prefixes=tuple(raw_prefixes),
    )


    proactive_raw = _as_dict(raw, "proactive") if "proactive" in raw else {}
    if not isinstance(proactive_raw, dict):
        raise ConfigError("Config section [proactive] must be a table.")
    proactive = ProactiveConfig(
        mode=str(proactive_raw.get("mode", ProactiveConfig.mode)).strip().lower() or "turn",
        speak_base_url_hint=str(
            proactive_raw.get("speak_base_url_hint", ProactiveConfig.speak_base_url_hint)
        ),
    )

    rla_raw = _as_dict(raw, "realtime_local_agent") if "realtime_local_agent" in raw else {}
    raw_sub_argv = rla_raw.get("subprocess_argv", [])
    if not isinstance(raw_sub_argv, list) or not all(isinstance(x, str) for x in raw_sub_argv):
        raise ConfigError("realtime_local_agent.subprocess_argv must be a list of strings.")
    realtime_local_agent = RealtimeLocalAgentSettings(
        enabled=bool(rla_raw.get("enabled", RealtimeLocalAgentSettings.enabled)),
        mode=str(rla_raw.get("mode", RealtimeLocalAgentSettings.mode)).strip().lower()
        or RealtimeLocalAgentSettings.mode,
        timeout_seconds=float(
            rla_raw.get("timeout_seconds", RealtimeLocalAgentSettings.timeout_seconds)
        ),
        subprocess_argv=tuple(raw_sub_argv),
        max_output_chars=int(
            rla_raw.get("max_output_chars", RealtimeLocalAgentSettings.max_output_chars)
        ),
        declare_tools=bool(rla_raw.get("declare_tools", RealtimeLocalAgentSettings.declare_tools)),
    )

    cfg = AppConfig(
        device=device,
        conversation=conversation,
        realtime=realtime,
        pipeline=pipeline,
        onebot=onebot,
        tts=tts,
        display=display,
        early_feedback=early_feedback,
        reply_router=reply_router,
        maintenance=maintenance,
        web=web,
        phonebox=phonebox,
        proactive=proactive,
        realtime_local_agent=realtime_local_agent,
        daily_management_bridge=bridge,
    )
    validate_config(cfg)
    return cfg


def load_config(path: str | Path) -> AppConfig:
    """Load and validate an AppConfig from a TOML file."""
    cfg_path = Path(path)
    if not cfg_path.is_file():
        raise ConfigError(f"Configuration file not found: {cfg_path}")

    with cfg_path.open("rb") as fh:
        raw = tomllib.load(fh)
    return parse_config_dict(raw)


def _toml_val(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_val(item) for item in value) + "]"
    raise TypeError(f"Unsupported TOML value type: {type(value)!r}")


def dump_config_toml(cfg: AppConfig) -> str:
    """Serialize AppConfig to a secret-free TOML string."""
    lines: list[str] = [
        "# lx04-onebot 本地运行配置（无明文密钥；令牌与 API Key 仅存环境变量或 config/secrets.local.json）",
        "",
        "[device]",
        f"expected_model = {_toml_val(cfg.device.expected_model)}",
        f"device_id = {_toml_val(cfg.device.device_id)}",
        f"device_name = {_toml_val(cfg.device.device_name)}",
        f"firmware_target = {_toml_val(cfg.device.firmware_target)}",
        f"source_mode = {_toml_val(cfg.device.source_mode)}",
        "",
        "[device.logcat_patterns]",
        f"wake_heard_regex = {_toml_val(cfg.device.logcat_patterns.wake_heard_regex)}",
        f"arbitration_won_regex = {_toml_val(cfg.device.logcat_patterns.arbitration_won_regex)}",
        f"tts_card_regex = {_toml_val(cfg.device.logcat_patterns.tts_card_regex)}",
        f"asr_final_regex = {_toml_val(cfg.device.logcat_patterns.asr_final_regex)}",
        "",
        "[conversation]",
        f"mode = {_toml_val(cfg.conversation.mode)}",
        f"disable_mijia_in_stock_mode = {_toml_val(cfg.conversation.disable_mijia_in_stock_mode)}",
        "",
        "[realtime]",
        f"provider = {_toml_val(cfg.realtime.provider)}",
        f"endpoint_url = {_toml_val(cfg.realtime.endpoint_url)}",
        f"api_key_env = {_toml_val(cfg.realtime.api_key_env)}",
        f"model = {_toml_val(cfg.realtime.model)}",
        f"voice = {_toml_val(cfg.realtime.voice)}",
        f"system_prompt = {_toml_val(cfg.realtime.system_prompt)}",
        f"handoff_after_xiaoai_wake = {_toml_val(cfg.realtime.handoff_after_xiaoai_wake)}",
        f"auto_reconnect = {_toml_val(cfg.realtime.auto_reconnect)}",
        "",
        "[realtime_local_agent]",
        f"enabled = {_toml_val(cfg.realtime_local_agent.enabled)}",
        f"mode = {_toml_val(cfg.realtime_local_agent.mode)}",
        f"timeout_seconds = {_toml_val(cfg.realtime_local_agent.timeout_seconds)}",
        f"subprocess_argv = {_toml_val(list(cfg.realtime_local_agent.subprocess_argv))}",
        f"max_output_chars = {_toml_val(cfg.realtime_local_agent.max_output_chars)}",
        f"declare_tools = {_toml_val(cfg.realtime_local_agent.declare_tools)}",
        "",
        "[pipeline]",
        f"wake_source = {_toml_val(cfg.pipeline.wake_source)}",
        f"wake_word = {_toml_val(cfg.pipeline.wake_word)}",
        f"takeover_on_arbitration_won = {_toml_val(cfg.pipeline.takeover_on_arbitration_won)}",
        f"wake_trigger_policy = {_toml_val(cfg.pipeline.wake_trigger_policy)}",
        f"single_device_fast_wake = {_toml_val(cfg.pipeline.single_device_fast_wake)}",
        f"asr_timeout_seconds = {_toml_val(cfg.pipeline.asr_timeout_seconds)}",
        f"agent_reply_timeout_seconds = {_toml_val(cfg.pipeline.agent_reply_timeout_seconds)}",
        f"asr_dedup_window_seconds = {_toml_val(cfg.pipeline.asr_dedup_window_seconds)}",
        f"allow_barge_in_on_new_wake = {_toml_val(cfg.pipeline.allow_barge_in_on_new_wake)}",
        "",
        "[onebot]",
        f"mode = {_toml_val(cfg.onebot.mode)}",
        f"backend_type = {_toml_val(cfg.onebot.backend_type)}",
        f"host = {_toml_val(cfg.onebot.host)}",
        f"port = {_toml_val(cfg.onebot.port)}",
        f"reverse_ws_url = {_toml_val(cfg.onebot.reverse_ws_url)}",
        f"forward_ws_host = {_toml_val(cfg.onebot.forward_ws_host)}",
        f"forward_ws_port = {_toml_val(cfg.onebot.forward_ws_port)}",
        f"access_token_env = {_toml_val(cfg.onebot.access_token_env)}",
        f"self_id = {_toml_val(cfg.onebot.self_id)}",
        f"user_id = {_toml_val(cfg.onebot.user_id)}",
        f"user_nickname = {_toml_val(cfg.onebot.user_nickname)}",
        f"message_type = {_toml_val(cfg.onebot.message_type)}",
        f"group_id = {_toml_val(cfg.onebot.group_id)}",
        f"auto_reconnect = {_toml_val(cfg.onebot.auto_reconnect)}",
        f"heartbeat_interval_seconds = {_toml_val(cfg.onebot.heartbeat_interval_seconds)}",
        f"reconnect_interval_seconds = {_toml_val(cfg.onebot.reconnect_interval_seconds)}",
        "",
        "[tts]",
        f"audio_source = {_toml_val(cfg.tts.audio_source)}",
        f"provider = {_toml_val(cfg.tts.provider)}",
        f"voice = {_toml_val(cfg.tts.voice)}",
        f"rate = {_toml_val(cfg.tts.rate)}",
        f"volume = {_toml_val(cfg.tts.volume)}",
        f"play_audio = {_toml_val(cfg.tts.play_audio)}",
        f"save_audio = {_toml_val(cfg.tts.save_audio)}",
        f"output_dir = {_toml_val(cfg.tts.output_dir)}",
        f"edge_tts_voice = {_toml_val(cfg.tts.edge_tts_voice)}",
        f"local_command = {_toml_val(list(cfg.tts.local_command))}",
        f"local_command_pass_stdin = {_toml_val(cfg.tts.local_command_pass_stdin)}",
        f"http_endpoint = {_toml_val(cfg.tts.http_endpoint)}",
        f"http_timeout_seconds = {_toml_val(cfg.tts.http_timeout_seconds)}",
        f"http_voice = {_toml_val(cfg.tts.http_voice)}",
        f"http_api_key_env = {_toml_val(cfg.tts.http_api_key_env)}",
        f"mimo_base_url = {_toml_val(cfg.tts.mimo_base_url)}",
        f"mimo_model = {_toml_val(cfg.tts.mimo_model)}",
        f"mimo_voice = {_toml_val(cfg.tts.mimo_voice)}",
        f"mimo_api_key_env = {_toml_val(cfg.tts.mimo_api_key_env)}",
        f"mimo_timeout_seconds = {_toml_val(cfg.tts.mimo_timeout_seconds)}",
        f"mimo_style_prompt = {_toml_val(cfg.tts.mimo_style_prompt)}",
        f"mimo_audio_format = {_toml_val(cfg.tts.mimo_audio_format)}",
        "",
        "[display]",
        f"theme = {_toml_val(cfg.display.theme)}",
        f"aora_character = {_toml_val(cfg.display.aora_character)}",
        f"aora_style = {_toml_val(cfg.display.aora_style)}",
        f"aora_variant = {_toml_val(cfg.display.aora_variant)}",
        f"aora_color = {_toml_val(cfg.display.aora_color)}",
        f"aora_face = {_toml_val(cfg.display.aora_face)}",
        f"expression_pack_dir = {_toml_val(cfg.display.expression_pack_dir)}",
        f"show_subtitles = {_toml_val(cfg.display.show_subtitles)}",
        f"subtitle_font_size = {_toml_val(cfg.display.subtitle_font_size)}",
        f"subtitle_text_color = {_toml_val(cfg.display.subtitle_text_color)}",
        f"subtitle_font_family = {_toml_val(cfg.display.subtitle_font_family)}",
        f"idle_mode = {_toml_val(cfg.display.idle_mode)}",
        f"brightness = {_toml_val(cfg.display.brightness)}",
        f"auto_screen_off_seconds = {_toml_val(cfg.display.auto_screen_off_seconds)}",
        f"idle_label = {_toml_val(cfg.display.idle_label)}",
        f"listening_label = {_toml_val(cfg.display.listening_label)}",
        f"thinking_label = {_toml_val(cfg.display.thinking_label)}",
        f"speaking_label = {_toml_val(cfg.display.speaking_label)}",
        "",
        "[early_feedback]",
        f"enabled = {_toml_val(cfg.early_feedback.enabled)}",
        f"speak_filler = {_toml_val(cfg.early_feedback.speak_filler)}",
        f"filler_phrases = {_toml_val(list(cfg.early_feedback.filler_phrases))}",
        f"min_expected_wait_ms = {_toml_val(cfg.early_feedback.min_expected_wait_ms)}",
        f"realtime_speak_filler = {_toml_val(cfg.early_feedback.realtime_speak_filler)}",
        "",
        "[reply_router]",
        f"enabled = {_toml_val(cfg.reply_router.enabled)}",
        f"provider = {_toml_val(cfg.reply_router.provider)}",
        f"endpoint_url = {_toml_val(cfg.reply_router.endpoint_url)}",
        f"model = {_toml_val(cfg.reply_router.model)}",
        f"timeout_ms = {_toml_val(cfg.reply_router.timeout_ms)}",
        f"min_confidence = {_toml_val(cfg.reply_router.min_confidence)}",
        f"api_key_env = {_toml_val(cfg.reply_router.api_key_env)}",
        f"key_file_env = {_toml_val(cfg.reply_router.key_file_env)}",
        f"key_file_path = {_toml_val(cfg.reply_router.key_file_path)}",
        "",
        "[maintenance]",
        f"settings_pin_enabled = {_toml_val(cfg.maintenance.settings_pin_enabled)}",
        f"settings_pin_env = {_toml_val(cfg.maintenance.settings_pin_env)}",
        f"log_level = {_toml_val(cfg.maintenance.log_level)}",
        "",
        "[web]",
        f"host = {_toml_val(cfg.web.host)}",
        f"port = {_toml_val(cfg.web.port)}",
        f"status_data_file = {_toml_val(cfg.web.status_data_file)}",
        "",
        "[proactive]",
        f"mode = {_toml_val(cfg.proactive.mode)}",
        f"speak_base_url_hint = {_toml_val(cfg.proactive.speak_base_url_hint)}",
        "",
        "[phonebox]",
        f"enabled = {_toml_val(cfg.phonebox.enabled)}",
        f"agent_url = {_toml_val(cfg.phonebox.agent_url)}",
        f"orb_page_id = {_toml_val(cfg.phonebox.orb_page_id)}",
        f"orb_page_title = {_toml_val(cfg.phonebox.orb_page_title)}",
        f"orb_page_icon = {_toml_val(cfg.phonebox.orb_page_icon)}",
        f"home_page = {_toml_val(cfg.phonebox.home_page)}",
        f"idle_return_seconds = {_toml_val(cfg.phonebox.idle_return_seconds)}",
        f"public_base_url = {_toml_val(cfg.phonebox.public_base_url)}",
        f"dsh_pet_page_id = {_toml_val(cfg.phonebox.dsh_pet_page_id)}",
        f"dsh_pet_page_title = {_toml_val(cfg.phonebox.dsh_pet_page_title)}",
        f"dsh_pet_page_icon = {_toml_val(cfg.phonebox.dsh_pet_page_icon)}",
        f"dsh_pet_character = {_toml_val(cfg.phonebox.dsh_pet_character)}",
        f"dsh_pet_bridge_enabled = {_toml_val(cfg.phonebox.dsh_pet_bridge_enabled)}",
        f"dsh_pet_upstream_url = {_toml_val(cfg.phonebox.dsh_pet_upstream_url)}",
        f"dsh_pet_pet_id = {_toml_val(cfg.phonebox.dsh_pet_pet_id)}",
        f"dsh_pet_sync_work_status = {_toml_val(cfg.phonebox.dsh_pet_sync_work_status)}",
        f"desktop_bg_type = {_toml_val(cfg.phonebox.desktop_bg_type)}",
        f"desktop_bg_color = {_toml_val(cfg.phonebox.desktop_bg_color)}",
        f"desktop_bg_gradient = {_toml_val(cfg.phonebox.desktop_bg_gradient)}",
        f"desktop_bg_image_url = {_toml_val(cfg.phonebox.desktop_bg_image_url)}",
        "",
        "[daily_management_bridge]",
        f"enabled = {_toml_val(cfg.daily_management_bridge.enabled)}",
        f"mode = {_toml_val(cfg.daily_management_bridge.mode)}",
        f"upstream_base_url = {_toml_val(cfg.daily_management_bridge.upstream_base_url)}",
        f"api_token_env = {_toml_val(cfg.daily_management_bridge.api_token_env)}",
        f"route_prefixes = {_toml_val(list(cfg.daily_management_bridge.route_prefixes))}",
        "",
    ]
    if cfg.realtime.standby_connection is not None:
        lines.append("[realtime.standby]")
        lines.extend(f"{name} = {_toml_val(value)}" for name, value in asdict(cfg.realtime.standby_connection).items())
        lines.append("")
    return "\n".join(lines)


def save_config_toml(cfg: AppConfig, path: str | Path) -> Path:
    """Validate and write AppConfig to a local TOML path (never writes secrets)."""
    validate_config(cfg)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dump_config_toml(cfg), encoding="utf-8")
    return target


def config_to_basic_settings_dict(
    cfg: AppConfig,
    *,
    secrets_file: Path | None = None,
) -> dict[str, Any]:
    """Export strictly the Basic Settings fields (for speaker & browser Settings UI).

    Intentionally excludes: quota dashboard config, smart home, extra platform LLM keys/models,
    and plugin-specific options. Secrets are represented as boolean presence flags only.
    """
    axes = derive_axes_from_legacy(cfg.conversation.mode, cfg.pipeline.wake_source)
    axes["proactive"] = cfg.proactive.mode
    live = is_combo_live(axes["wake"], axes["dialogue"], axes["backend"], axes["proactive"])
    standby = cfg.realtime.standby_connection
    return {
        "axes": {
            "wake": axes["wake"],
            "dialogue": axes["dialogue"],
            "backend": axes["backend"],
            "proactive": axes["proactive"],
            "live": live,
            "delivery_note": (
                "当前已交付：原生唤醒 + 轮次对话 + OneBot + 主动播报 :8876"
                if live
                else "当前组合含尚未交付能力；可先配置，但请勿期待现网已可用"
            ),
        },
        "conversation": {
            "mode": cfg.conversation.mode,
            "disable_mijia_in_stock_mode": cfg.conversation.disable_mijia_in_stock_mode,
        },
        "realtime": {
            "provider": cfg.realtime.provider,
            "endpoint_url": cfg.realtime.public_endpoint(),
            "api_key_env": cfg.realtime.api_key_env,
            "has_api_key": bool(cfg.realtime.resolve_api_key(secrets_file=secrets_file)),
            "model": cfg.realtime.model,
            "voice": cfg.realtime.voice,
            "system_prompt": cfg.realtime.system_prompt,
            "handoff_after_xiaoai_wake": cfg.realtime.handoff_after_xiaoai_wake,
            "auto_reconnect": cfg.realtime.auto_reconnect,
            "standby": {
                "provider": standby.provider,
                "endpoint_url": standby.public_endpoint(),
                "model": standby.model,
            } if standby is not None else None,
        },
        "realtime_local_agent": {
            "enabled": cfg.realtime_local_agent.enabled,
            "mode": (cfg.realtime_local_agent.mode or "stub").strip().lower(),
            "declare_tools": cfg.realtime_local_agent.declare_tools,
        },
        "connection": {
            "mode": cfg.onebot.mode,
            "backend_type": infer_onebot_backend_type(cfg.onebot),
            "host": cfg.onebot.host,
            "port": cfg.onebot.port,
            "reverse_ws_url": cfg.onebot.reverse_ws_url,
            "forward_ws_host": cfg.onebot.forward_ws_host,
            "forward_ws_port": cfg.onebot.forward_ws_port,
            "access_token_env": cfg.onebot.access_token_env,
            "has_access_token": bool(cfg.onebot.resolve_access_token(secrets_file=secrets_file)),
            "self_id": cfg.onebot.self_id,
            "user_id": cfg.onebot.user_id,
            "user_nickname": cfg.onebot.user_nickname,
            "message_type": cfg.onebot.message_type,
            "group_id": cfg.onebot.group_id,
            "auto_reconnect": cfg.onebot.auto_reconnect,
            "reconnect_interval_seconds": cfg.onebot.reconnect_interval_seconds,
        },
        "wake": {
            "wake_source": cfg.pipeline.wake_source,
            "wake_word": cfg.pipeline.wake_word,
            "takeover_on_arbitration_won": cfg.pipeline.takeover_on_arbitration_won,
            "wake_trigger_policy": cfg.pipeline.wake_trigger_policy,
            "asr_timeout_seconds": cfg.pipeline.asr_timeout_seconds,
        },
        "playback": {
            "audio_source": cfg.tts.audio_source,
            "provider": cfg.tts.provider,
            "voice": cfg.tts.voice,
            "rate": cfg.tts.rate,
            "volume": cfg.tts.volume,
            "play_audio": cfg.tts.play_audio,
            "mimo_voice": cfg.tts.mimo_voice,
            "mimo_model": cfg.tts.mimo_model,
            "has_mimo_api_key": bool(cfg.tts.resolve_mimo_api_key(secrets_file=secrets_file)),
            "allow_barge_in_on_new_wake": cfg.pipeline.allow_barge_in_on_new_wake,
        },
        "display": {
            "theme": cfg.display.theme,
            "aora_character": cfg.display.aora_character,
            "aora_style": cfg.display.aora_style,
            "aora_variant": cfg.display.aora_variant,
            "aora_color": cfg.display.aora_color,
            "aora_face": cfg.display.aora_face,
            "show_subtitles": cfg.display.show_subtitles,
            "subtitle_font_size": cfg.display.subtitle_font_size,
            "subtitle_text_color": cfg.display.subtitle_text_color,
            "subtitle_font_family": cfg.display.subtitle_font_family,
            "idle_mode": cfg.display.idle_mode,
            "brightness": cfg.display.brightness,
            "auto_screen_off_seconds": cfg.display.auto_screen_off_seconds,
            "idle_label": cfg.display.idle_label,
            "listening_label": cfg.display.listening_label,
            "thinking_label": cfg.display.thinking_label,
            "speaking_label": cfg.display.speaking_label,
        },
        "proactive": {
            "mode": cfg.proactive.mode,
            "speak_base_url_hint": cfg.proactive.speak_base_url_hint,
            "apk_port": 8876,
            "endpoints": ["/v1/health", "/v1/show-orb", "/v1/speak", "/v1/stop"],
            "live": cfg.proactive.mode == "turn",
        },
        "maintenance": {
            "expected_model": cfg.device.expected_model,
            "firmware_target": cfg.device.firmware_target,
            "device_id": cfg.device.device_id,
            "device_name": cfg.device.device_name,
            "settings_pin_enabled": cfg.maintenance.settings_pin_enabled,
            "has_settings_pin": bool(cfg.maintenance.resolve_settings_pin(secrets_file=secrets_file)),
            "log_level": cfg.maintenance.log_level,
        },
    }
