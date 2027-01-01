"""Tests for the 江念雪 (jiangnianxue) self-hosted desktop-pet character.

Covers:
- Character registry: default behaviour unchanged, jiangnianxue resolves to
  its own assets dir / static prefix, unknown ids fall back to default.
- Jiangnianxue catalog, state pools, expression map and trigger pools only
  reference clips that exist in the character pack.
- Preview payload carries the character's speech lines for the pet page
  bubble; the default character carries no lines.
- The pet page switches assets/catalog by ?character=jiangnianxue and only
  bubbles lines when the catalog provides them.
"""

from __future__ import annotations

from pathlib import Path

from lx04_onebot.phonebox.dsh_pet import (
    PET_CHARACTERS,
    list_self_hosted_asset_files,
    load_animation_catalog,
    normalize_pet_character,
    normalize_pet_clip_name,
    preview_mapping_payload,
    select_self_hosted_clip,
    self_hosted_boredom_clips,
    self_hosted_click_clips,
    self_hosted_double_click_clips,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
JNX_ROOT = REPO_ROOT / "src" / "lx04_onebot" / "web" / "static" / "jiangnianxue-pet-assets"
PET_PAGE = REPO_ROOT / "src" / "lx04_onebot" / "web" / "static" / "phonebox-dsh-pet.html"


def test_character_registry_and_fallback() -> None:
    assert set(PET_CHARACTERS) == {"default", "jiangnianxue"}
    assert normalize_pet_character("jiangnianxue") == "jiangnianxue"
    assert normalize_pet_character("JIANGNIANXUE") == "jiangnianxue"
    assert normalize_pet_character("nope") == "default"
    assert normalize_pet_character(None) == "default"
    assert PET_CHARACTERS["jiangnianxue"]["static_prefix"] == "/static/jiangnianxue-pet-assets/webm"


def test_jiangnianxue_pack_files_exist() -> None:
    files = list_self_hosted_asset_files("jiangnianxue")
    assert "待机呼吸.webm" in files
    assert "聆听倾听.webm" in files
    assert "抱书思考.webm" in files
    assert "抱书讲述.webm" in files
    assert "扶额叹气.webm" in files
    assert "点击回应-挥手打招呼.webm" in files
    assert (JNX_ROOT / "animation-catalog.json").is_file()
    assert (JNX_ROOT / "TRIGGER-MATRIX.md").is_file()


def test_jiangnianxue_catalog_and_pools() -> None:
    cat = load_animation_catalog("jiangnianxue")
    assert cat["character"] == "jiangnianxue"
    preview = preview_mapping_payload("jiangnianxue")
    assert preview["character"] == "jiangnianxue"
    assert preview["state_primary"]["idle"] == "待机呼吸.webm"
    assert preview["state_primary"]["speaking"] == "抱书讲述.webm"
    assert select_self_hosted_clip("thinking", character="jiangnianxue") == "抱书思考.webm"
    # Trigger pools only reference clips present in the pack.
    available = set(list_self_hosted_asset_files("jiangnianxue"))
    for clip in self_hosted_click_clips("jiangnianxue"):
        assert clip in available
    for clip in self_hosted_double_click_clips("jiangnianxue"):
        assert clip in available
    for clip in self_hosted_boredom_clips("jiangnianxue"):
        assert clip in available
    assert normalize_pet_clip_name("待机呼吸", "jiangnianxue") == "待机呼吸.webm"
    assert normalize_pet_clip_name("待机呼吸") == "待机呼吸.webm"


def test_jiangnianxue_lines_and_default_isolation() -> None:
    preview = preview_mapping_payload("jiangnianxue")
    lines = preview["lines"]
    assert lines["click"] and lines["boredom"]
    assert any("书" in line for line in lines["click"] + lines["boredom"])
    default_preview = preview_mapping_payload()
    assert default_preview["character"] == "default"
    assert not default_preview["lines"]


def test_pet_page_character_switch_and_bubble() -> None:
    html = PET_PAGE.read_text(encoding="utf-8")
    assert 'qs("character")' in html
    assert "/static/jiangnianxue-pet-assets/webm" in html
    assert "character=" in html and "/api/dsh-pet/catalog" in html
    assert 'id="petBubble"' in html
    assert 'src="/static/pet-feedback.js"' in html
    assert 'href="/static/pet-feedback.css"' in html
