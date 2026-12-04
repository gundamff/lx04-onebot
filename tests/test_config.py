"""Tests for secret-free TOML configuration loading, persistence, and LX04 safety guardrails."""

from __future__ import annotations

from pathlib import Path

import pytest

from lx04_onebot.config import (
    AppConfig,
    ConfigError,
    ConversationConfig,
    DeviceConfig,
    DisplayConfig,
    config_to_basic_settings_dict,
    load_config,
    save_config_toml,
    validate_config,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_load_example_config_succeeds() -> None:
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    assert cfg.device.expected_model == "LX04"
    assert cfg.device.firmware_target == "sp5.5"
    assert cfg.device.source_mode == "mock"
    assert cfg.conversation.mode == "onebot"
    assert cfg.realtime.provider == "local_loopback"
    assert cfg.onebot.mode == "local_echo_ws"
    assert cfg.onebot.message_type == "private"
    assert cfg.tts.provider == "auto"
    assert cfg.tts.audio_source == "device_local"
    assert cfg.display.theme == "dot-classic"
    assert cfg.display.aora_character == "dot"
    assert cfg.display.aora_style == "vector"
    assert cfg.display.aora_variant == "solid"
    assert cfg.daily_management_bridge.enabled is False
    assert cfg.daily_management_bridge.mode == "stub"


def test_reject_invalid_aora_style() -> None:
    bad_cfg = AppConfig(display=DisplayConfig(aora_style="unknown_style"))
    with pytest.raises(ConfigError, match="aora_style"):
        validate_config(bad_cfg)


def test_reject_non_lx04_model_guardrail() -> None:
    bad_cfg = AppConfig(device=DeviceConfig(expected_model="X08E"))
    with pytest.raises(ConfigError, match="LX04"):
        validate_config(bad_cfg)


def test_reject_disabling_mijia_in_stock_xiaoai_mode() -> None:
    bad_cfg = AppConfig(
        conversation=ConversationConfig(
            mode="stock_xiaoai",
            disable_mijia_in_stock_mode=True,
        )
    )
    with pytest.raises(ConfigError, match="Mi Home"):
        validate_config(bad_cfg)


def test_token_resolved_from_env_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    missing_secrets = tmp_path / "secrets.local.json"
    monkeypatch.delenv("LX04_ONEBOT_ACCESS_TOKEN", raising=False)
    assert cfg.onebot.resolve_access_token(secrets_file=missing_secrets) is None

    monkeypatch.setenv("LX04_ONEBOT_ACCESS_TOKEN", "ephemeral-test-token")
    assert cfg.onebot.resolve_access_token(secrets_file=missing_secrets) == "ephemeral-test-token"


def test_save_and_reload_config_roundtrip(tmp_path: Path) -> None:
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    out = save_config_toml(cfg, tmp_path / "config.local.toml")
    reloaded = load_config(out)
    assert reloaded == cfg


def test_basic_settings_dict_excludes_non_basic_domains() -> None:
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    basic = config_to_basic_settings_dict(cfg)
    assert set(basic.keys()) == {
        "conversation",
        "realtime",
        "connection",
        "wake",
        "playback",
        "display",
        "maintenance",
    }
    # Ensure quota dashboard, smart home, plugins, and bridge are NOT inside Basic Settings
    assert "quotas" not in basic
    assert "status_data_file" not in str(basic)
    assert "daily_management_bridge" not in basic
    assert "plugins" not in basic
