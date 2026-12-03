"""Stateful runtime backing the unified LX04/PC Settings UI, Emotion Orb, and Status Preview."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from collections import deque
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lx04_onebot import __version__
from lx04_onebot.bridge import DailyManagementBridgeStub
from lx04_onebot.config import (
    AppConfig,
    ConfigError,
    config_to_basic_settings_dict,
    load_config,
    save_config_toml,
    save_local_secrets,
    validate_config,
)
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
    create_onebot_gateway,
    test_onebot_connectivity,
)
from lx04_onebot.pipeline import TurnBasedPipeline
from lx04_onebot.plugins import load_plugin_manifests
from lx04_onebot.realtime import create_realtime_backend
from lx04_onebot.tts import create_tts_provider, list_system_voices

logger = logging.getLogger(__name__)

BUILTIN_EXPRESSION_PACKS: dict[str, dict[str, Any]] = {
    "aora-cyan": {
        "id": "aora-cyan",
        "name": "星海蓝瞳 (Aora Cyan)",
        "author": "lx04-onebot",
        "version": "1.0.0",
        "background": "#070b14",
        "glow": "#22d3ee",
        "core_primary": "#38bdf8",
        "core_secondary": "#6366f1",
        "eye_color": "#e0f2fe",
        "accent_listening": "#34d399",
        "accent_thinking": "#a78bfa",
        "accent_speaking": "#fbbf24",
        "eye_style": "rounded",
    },
    "amber-warm": {
        "id": "amber-warm",
        "name": "暖橙桌灯 (Amber Warm)",
        "author": "lx04-onebot",
        "version": "1.0.0",
        "background": "#120c07",
        "glow": "#fb923c",
        "core_primary": "#f59e0b",
        "core_secondary": "#ea580c",
        "eye_color": "#fef3c7",
        "accent_listening": "#4ade80",
        "accent_thinking": "#f472b6",
        "accent_speaking": "#fde047",
        "eye_style": "cute",
    },
    "mint-calm": {
        "id": "mint-calm",
        "name": "青柠护眼 (Mint Calm)",
        "author": "lx04-onebot",
        "version": "1.0.0",
        "background": "#06120f",
        "glow": "#2dd4bf",
        "core_primary": "#14b8a6",
        "core_secondary": "#0ea5e9",
        "eye_color": "#ccfbf1",
        "accent_listening": "#a3e635",
        "accent_thinking": "#818cf8",
        "accent_speaking": "#38bdf8",
        "eye_style": "oval",
    },
    "neon-pulse": {
        "id": "neon-pulse",
        "name": "暗夜脉冲 (Neon Pulse)",
        "author": "lx04-onebot",
        "version": "1.0.0",
        "background": "#090612",
        "glow": "#e879f9",
        "core_primary": "#c084fc",
        "core_secondary": "#ec4899",
        "eye_color": "#fae8ff",
        "accent_listening": "#22d3ee",
        "accent_thinking": "#facc15",
        "accent_speaking": "#fb7185",
        "eye_style": "visor",
    },
}

_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{2,40}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class PreviewRuntime:
    """Thread-safe controller bridging synchronous HTTP handlers with async OneBot/TTS runtime."""

    def __init__(
        self,
        *,
        example_config_path: str | Path = "config/config.example.toml",
        local_config_path: str | Path = "config/config.local.toml",
        secrets_path: str | Path = "config/secrets.local.json",
        plugins_dir: str | Path = "plugins",
    ) -> None:
        self.example_config_path = Path(example_config_path)
        self.local_config_path = Path(local_config_path)
        self.secrets_path = Path(secrets_path)
        self.plugins_dir = Path(plugins_dir)

        self._lock = threading.RLock()
        self._logs: deque[dict[str, str]] = deque(maxlen=200)
        self._history: deque[dict[str, Any]] = deque(maxlen=30)
        self._orb_state: OrbDisplayState = OrbDisplayState.IDLE
        self._subtitle: str = ""
        self._last_audio_url: str | None = None
        self._last_connection_check: dict[str, Any] = {
            "ok": None,
            "mode": "",
            "detail": "尚未执行连通测试",
            "checked_at": "",
        }
        self._voices_cache: list[dict[str, str]] | None = None

        self.config: AppConfig = self._load_initial_config()
        self._log("INFO", f"已加载配置（对话模式={self.config.conversation.mode}, OneBot={self.config.onebot.mode}, TTS={self.config.tts.provider}）")

    def _load_initial_config(self) -> AppConfig:
        if self.local_config_path.is_file():
            try:
                return load_config(self.local_config_path)
            except ConfigError as exc:
                self._log("WARN", f"本地配置校验失败，回退至示例配置：{exc}")
        if self.example_config_path.is_file():
            return load_config(self.example_config_path)
        return AppConfig()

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
        normalized = {
            "id": pack_id,
            "name": name,
            "author": str(pack_data.get("author", "custom")),
            "version": str(pack_data.get("version", "1.0.0")),
            "background": str(pack_data.get("background", "#070b14")),
            "glow": str(pack_data.get("glow", "#22d3ee")),
            "core_primary": str(pack_data.get("core_primary", "#38bdf8")),
            "core_secondary": str(pack_data.get("core_secondary", "#6366f1")),
            "eye_color": str(pack_data.get("eye_color", "#e0f2fe")),
            "accent_listening": str(pack_data.get("accent_listening", "#34d399")),
            "accent_thinking": str(pack_data.get("accent_thinking", "#a78bfa")),
            "accent_speaking": str(pack_data.get("accent_speaking", "#fbbf24")),
            "eye_style": str(pack_data.get("eye_style", "rounded")),
        }
        pack_dir = Path(self.config.display.expression_pack_dir)
        pack_dir.mkdir(parents=True, exist_ok=True)
        # Suffix with .local.json so custom imported packs stay local and gitignored
        out_file = pack_dir / f"{pack_id}.local.json"
        out_file.write_text(json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self._log("INFO", f"已导入自定义表情包：{name} ({pack_id})")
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
                "connection_status": dict(self._last_connection_check),
                "voices": self.get_voices(),
                "expression_packs": self.list_expression_packs(),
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
            conv = payload.get("conversation", {})
            rt = payload.get("realtime", {})
            conn = payload.get("connection", {})
            wake = payload.get("wake", {})
            play = payload.get("playback", {})
            disp = payload.get("display", {})
            maint = payload.get("maintenance", {})

            new_conv_mode = str(conv.get("mode", cfg.conversation.mode))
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
                    provider=str(rt.get("provider", cfg.realtime.provider)),
                    endpoint_url=str(rt.get("endpoint_url", cfg.realtime.endpoint_url)).strip(),
                    voice=str(rt.get("voice", cfg.realtime.voice)).strip() or "default",
                    handoff_after_xiaoai_wake=bool(
                        rt.get("handoff_after_xiaoai_wake", cfg.realtime.handoff_after_xiaoai_wake)
                    ),
                    auto_reconnect=bool(rt.get("auto_reconnect", cfg.realtime.auto_reconnect)),
                ),
                pipeline=replace(
                    cfg.pipeline,
                    wake_word="小爱同学",  # Fixed stock wake word
                    takeover_on_arbitration_won=bool(
                        wake.get("takeover_on_arbitration_won", cfg.pipeline.takeover_on_arbitration_won)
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
                    mode=str(conn.get("mode", cfg.onebot.mode)),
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
                ),
                display=replace(
                    cfg.display,
                    theme=str(disp.get("theme", cfg.display.theme)).strip() or "aora-cyan",
                    show_subtitles=bool(disp.get("show_subtitles", cfg.display.show_subtitles)),
                    subtitle_font_size=int(disp.get("subtitle_font_size", cfg.display.subtitle_font_size)),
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
                maintenance=replace(
                    cfg.maintenance,
                    settings_pin_enabled=bool(
                        maint.get("settings_pin_enabled", cfg.maintenance.settings_pin_enabled)
                    ),
                    log_level=str(maint.get("log_level", cfg.maintenance.log_level)),
                ),
                web=cfg.web,
                daily_management_bridge=cfg.daily_management_bridge,
            )
            validate_config(new_cfg)
            save_config_toml(new_cfg, self.local_config_path)

            # Persist any explicitly supplied local secrets into gitignored secrets.local.json
            secret_updates: dict[str, str | None] = {}
            if isinstance(conn.get("access_token"), str) and conn["access_token"].strip():
                secret_updates["onebot_access_token"] = conn["access_token"]
            if conn.get("clear_access_token") is True:
                secret_updates["onebot_access_token"] = ""
            if isinstance(rt.get("api_key"), str) and rt["api_key"].strip():
                secret_updates["realtime_api_key"] = rt["api_key"]
            if rt.get("clear_api_key") is True:
                secret_updates["realtime_api_key"] = ""
            if isinstance(maint.get("settings_pin"), str) and maint["settings_pin"].strip():
                secret_updates["settings_pin"] = maint["settings_pin"]
            if maint.get("clear_settings_pin") is True:
                secret_updates["settings_pin"] = ""
            if secret_updates:
                save_local_secrets(secret_updates, secrets_file=self.secrets_path)

            self.config = new_cfg
            self._log(
                "INFO",
                f"基础设置已保存至 {self.local_config_path}（对话模式={new_cfg.conversation.mode}, "
                f"OneBot={new_cfg.onebot.mode}, TTS={new_cfg.tts.provider}）",
            )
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
            self.config = default_cfg
            self._log("WARN", "已将基础设置恢复为默认模板值（未改动仓库示例文件）")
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
            rt = create_realtime_backend(cfg.realtime)
            info = asyncio.run(rt.describe())
            result = {
                "ok": False,
                "mode": "realtime_voice",
                "provider": info.provider,
                "endpoint": info.endpoint_url,
                "has_api_key": info.has_api_key,
                "detail": (
                    f"实时语音后端 ({info.provider}) 配置已就绪，但第一版仅预留抽象接口，尚未对接实流传输。"
                    f"（对话不走 OneBot；密钥配置状态：{'已配置' if info.has_api_key else '未配置'}）"
                ),
                "checked_at": _now_iso(),
            }
        else:
            res = asyncio.run(test_onebot_connectivity(cfg.onebot))
            result = {**res, "checked_at": _now_iso()}

        with self._lock:
            self._last_connection_check = result
        self._log("INFO" if result["ok"] else "WARN", f"连通测试：{result['detail']}")
        return result

    def set_preview_orb_state(self, state_name: str, subtitle: str | None = None) -> dict[str, Any]:
        state = OrbDisplayState(state_name)
        with self._lock:
            self._orb_state = state
            if subtitle is not None:
                self._subtitle = subtitle
        return self.get_orb_snapshot()

    def get_orb_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "orb_state": self._orb_state.value,
                "subtitle": self._subtitle,
                "last_audio_url": self._last_audio_url,
                "conversation_mode": self.config.conversation.mode,
                "onebot_mode": self.config.onebot.mode,
                "tts_provider": self.config.tts.provider,
                "display": config_to_basic_settings_dict(
                    self.config,
                    secrets_file=self.secrets_path,
                )["display"],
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
            rt = create_realtime_backend(cfg.realtime)
            info = asyncio.run(rt.describe())
            self._log("INFO", f"[模式 3 双向实时语音] 接口预留占位：{info.provider}")
            return {
                "handled": False,
                "conversation_mode": mode.value,
                "user_text": cleaned,
                "reply_text": (
                    f"当前为「双向实时语音后端」模式（{info.provider}），该模式对话本身不走 OneBot。"
                    "第一版已预留配置与接口契约，请切换回「OneBot 协议后端」体验今晚的文字→OneBot→TTS 闭环。"
                ),
                "reply_source": f"realtime_stub:{info.provider}",
                "audio_url": None,
                "tts_provider": "",
                "orb_state": OrbDisplayState.IDLE.value,
            }

        # Mode 2: OneBot turn-based Q&A
        tts_cfg = cfg.tts
        if play_on_host_speaker is not None:
            tts_cfg = replace(tts_cfg, play_audio=bool(play_on_host_speaker))

        async def _execute() -> TurnRecord | None:
            gateway: AgentGateway = create_onebot_gateway(cfg.onebot)
            tts = create_tts_provider(tts_cfg)
            bridge = DailyManagementBridgeStub(cfg.daily_management_bridge)

            def _on_state(p_state: PipelineState, o_state: OrbDisplayState, sub: str) -> None:
                with self._lock:
                    self._orb_state = o_state
                    if sub:
                        self._subtitle = sub

            pipeline = TurnBasedPipeline(
                pipeline_config=cfg.pipeline,
                onebot_config=cfg.onebot,
                gateway=gateway,
                tts=tts,
                bridge=bridge,
                bridge_config=cfg.daily_management_bridge,
                conversation_config=cfg.conversation,
                on_state_change=_on_state,
            )
            await gateway.start()
            try:
                if simulate_arbitration_lost:
                    await pipeline.handle_event(
                        DeviceEvent(DeviceEventType.WAKE_HEARD, cfg.device.device_id)
                    )
                    return await pipeline.handle_event(
                        DeviceEvent(DeviceEventType.ASR_FINAL, cfg.device.device_id, text=cleaned)
                    )
                return await pipeline.submit_text_turn(cleaned, device_id=cfg.device.device_id)
            finally:
                await gateway.stop()

        record = asyncio.run(_execute())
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
        if record.audio_path:
            audio_url = f"/api/audio/{Path(record.audio_path).name}"

        item = {
            "time": _now_iso(),
            "handled": True,
            "conversation_mode": mode.value,
            "user_text": record.user_text,
            "reply_text": record.reply_text,
            "reply_source": record.reply_source,
            "spoken": record.spoken,
            "audio_path": record.audio_path,
            "audio_url": audio_url,
            "tts_provider": record.tts_provider,
            "tts_detail": record.tts_detail,
            "orb_state": OrbDisplayState.IDLE.value,
        }
        with self._lock:
            self._last_audio_url = audio_url
            self._subtitle = record.reply_text
            self._history.appendleft(item)
        self._log(
            "INFO",
            f"[OneBot->TTS 完成] source={record.reply_source}, tts={record.tts_provider}, audio={audio_url or 'none'}",
        )
        return item

    def preview_tts_sample(self, text: str = "你好，小爱触屏音箱语音播报测试正常。") -> dict[str, Any]:
        tts = create_tts_provider(self.config.tts)
        res = asyncio.run(tts.speak(text))
        audio_url = f"/api/audio/{Path(res.audio_path).name}" if (res and res.audio_path) else None
        with self._lock:
            self._last_audio_url = audio_url
        self._log("INFO", f"TTS 试听完成：{res.provider if res else 'unknown'} ({audio_url})")
        return {
            "ok": True,
            "text": text,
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

    def resolve_audio_file(self, filename: str) -> Path | None:
        safe_name = Path(filename).name
        if safe_name != filename or not safe_name:
            return None
        candidate = Path(self.config.tts.output_dir) / safe_name
        if candidate.is_file():
            return candidate
        return None
