"""Configurable subtitle font/color and auto-contrast regression tests."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest

from lx04_onebot.config import (
    AppConfig,
    ConfigError,
    DisplayConfig,
    config_to_basic_settings_dict,
    load_config,
    save_config_toml,
    validate_config,
)
from lx04_onebot.phonebox.client import build_custom_html_orb_snippet
from lx04_onebot.phonebox.dsh_pet import (
    build_custom_html_caption_widget_snippet,
    build_custom_html_dsh_pet_widget_snippet,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = REPO_ROOT / "src" / "lx04_onebot" / "web" / "static"
_BG = {
    "desktop_bg_type": "solid",
    "desktop_bg_color": "#f6eaea",
    "desktop_bg_gradient": "",
    "desktop_bg_image_url": "",
}
_DISPLAY = {
    "aora_character": "dot",
    "aora_style": "vector",
    "aora_variant": "solid",
    "aora_color": "",
    "aora_face": "",
}


def test_subtitle_display_defaults_are_auto_and_roundtrip(tmp_path: Path) -> None:
    cfg = AppConfig()
    assert cfg.display.subtitle_text_color == ""
    assert cfg.display.subtitle_font_family == ""
    cfg = replace(
        cfg,
        display=replace(
            cfg.display,
            subtitle_text_color="#112233",
            subtitle_font_family='"Microsoft YaHei", sans-serif',
        ),
    )
    validate_config(cfg)
    path = tmp_path / "config.local.toml"
    save_config_toml(cfg, path)
    loaded = load_config(path)
    assert loaded.display.subtitle_text_color == "#112233"
    assert loaded.display.subtitle_font_family == '"Microsoft YaHei", sans-serif'
    display = config_to_basic_settings_dict(loaded)["display"]
    assert display["subtitle_text_color"] == "#112233"
    assert display["subtitle_font_family"] == '"Microsoft YaHei", sans-serif'


def test_invalid_subtitle_color_or_font_is_rejected() -> None:
    bad_color = replace(
        AppConfig(),
        display=replace(DisplayConfig(), subtitle_text_color="red"),
    )
    with pytest.raises(ConfigError):
        validate_config(bad_color)
    bad_font = replace(
        AppConfig(),
        display=replace(DisplayConfig(), subtitle_font_family='Arial; background:url(x)'),
    )
    with pytest.raises(ConfigError):
        validate_config(bad_font)


def test_phonebox_snippets_style_subtitle_font_color_and_auto_contrast() -> None:
    orb = build_custom_html_orb_snippet(
        "http://127.0.0.1:8875", display_config=_DISPLAY, background_config=_BG
    )
    caption = build_custom_html_caption_widget_snippet(
        "http://127.0.0.1:8875", background_config=_BG
    )
    pet = build_custom_html_dsh_pet_widget_snippet(
        "http://127.0.0.1:8875", background_config=_BG
    )
    for html in (orb, caption):
        assert "--subtitle-text-color" in html
        assert "--subtitle-font-family" in html
        assert "applySubtitleStyle" in html
        assert "subtitleBackgroundIsLight" in html
        assert "subtitle_text_color" in html
        assert "subtitle_font_family" in html
    assert "applySubtitleStyle" in pet or "pet-wrap" in pet
    # The embedded PhoneBox pet page applies caption display via the merged caption widget script.
    merged = pet + "\n" + caption
    assert "applySubtitleStyle(cw, s.display" in merged


def test_self_hosted_pages_and_wizard_expose_subtitle_settings() -> None:
    for name in ("phonebox-dsh-pet.html", "phonebox-orb.html"):
        html = (STATIC_DIR / name).read_text(encoding="utf-8")
        assert "--subtitle-text-color" in html
        assert "--subtitle-font-family" in html
        assert "applySubtitleStyle" in html
        assert "subtitle_text_color" in html
        assert "subtitle_font_family" in html
    wizard = (STATIC_DIR / "phonebox-settings.html").read_text(encoding="utf-8")
    assert 'id="pbSubtitleFont"' in wizard
    assert 'id="pbSubtitleColor"' in wizard
    assert 'id="pbSubtitleColorPicker"' in wizard
    assert 'id="pbSubtitleColorAuto"' in wizard
    assert "populateSubtitleControls" in wizard
    assert 'subtitle_font_family: ($("pbSubtitleFont")' in wizard
    assert "pbSubtitleColorAuto" in wizard


def test_auto_contrast_js_picks_dark_text_for_light_solid_background() -> None:
    orb = build_custom_html_orb_snippet(
        "http://127.0.0.1:8875", display_config=_DISPLAY, background_config=_BG
    )
    assert 'return subtitleBackgroundIsLight(pb) ? "#0f172a" : "#f8fafc";' in orb
    assert "if (explicit) return explicit;" in orb
    assert "subtitleHexLuminance(solid) >= 150" in orb
