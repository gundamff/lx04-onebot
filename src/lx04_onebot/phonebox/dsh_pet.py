"""Self-hosted desktop-pet PhoneBox page/widget builders and optional legacy DSH bridge helpers.

Upstream character asset source (default-role full `.webm` pack; NO dsh-pet code/runtime copied):
- Repository : https://github.com/PC2005-cloud/dsh-pet (assets pinned to npm dsh-pet@0.4.14 / catalog)
- Upstream code license : MIT (not copied into lx04-onebot)
- Default character assets license : CC BY-NC-SA 4.0 (大肥鱼社区二创; attribution, non-commercial, share-alike)

Design invariants:
- Default path is 100% self-hosted on lx04-onebot (:8875) using local static `.webm` clips
  under `/static/dsh-pet-assets/webm/` and existing `/api/orb` polling.
- Requires NO DSH backend, NO dsh-pet process, and NO `:3080` reverse proxy at runtime.
- Interaction scope: single-tap / double-tap / boredom autoplay / active `POST /api/dsh-pet/anim`
  (NO drag physics / path-following locomotion).
- Never exposes chat, whisper, todo, balance, notifications, or dsh-pet TTS as upstream features.
- Optional legacy DSH/dsh-pet upstream bridge helpers remain isolated and disabled by default.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from lx04_onebot.phonebox.client import (
    DEFAULT_ORB_IDLE_RETURN_SECONDS,
    _MD_TO_PLAIN_JS,
    _SUBTITLE_STYLE_JS,
    _clean_base_url,
    _normalize_desktop_background,
)
from lx04_onebot.text import markdown_to_speaker_plain

DSH_PET_REPO_URL = "https://github.com/PC2005-cloud/dsh-pet"
DSH_PET_ASSETS_VERSION = "0.4.14"
DSH_PET_ASSETS_STATIC_PREFIX = "/static/dsh-pet-assets/webm"
DSH_PET_ASSETS_ROOT_PREFIX = "/static/dsh-pet-assets"
DSH_PET_API_PREFIX = "/dsh-pet-7340"

DEFAULT_DSH_PET_PAGE_ID = "laoai-dsh-pet"
DEFAULT_DSH_PET_PAGE_TITLE = "老爱桌宠"
DEFAULT_DSH_PET_PAGE_ICON = "🐾"
DEFAULT_DSH_PET_UPSTREAM_URL = "http://127.0.0.1:3080"
DEFAULT_DSH_PET_ID = "main"

_STATIC_DIR = Path(__file__).resolve().parents[1] / "web" / "static"
_ASSETS_DIR = _STATIC_DIR / "dsh-pet-assets"
_CATALOG_PATH = _ASSETS_DIR / "animation-catalog.json"
_WEBM_DIR = _ASSETS_DIR / "webm"

# Self-hosted pet characters. "default" is the upstream dsh-pet role pack;
# additional characters live in their own `<name>-pet-assets` directories and
# are selected on the pet page with ?character=<id>.
JIANGNIANXUE_PET_ASSETS_STATIC_PREFIX = "/static/jiangnianxue-pet-assets/webm"
JIANGNIANXUE_PET_ASSETS_VERSION = "1.0.0"

PET_CHARACTERS: dict[str, dict[str, Any]] = {
    "default": {
        "name": "默认角色（dsh-pet）",
        "assets_dir": _ASSETS_DIR,
        "static_prefix": DSH_PET_ASSETS_STATIC_PREFIX,
        "version": DSH_PET_ASSETS_VERSION,
    },
    "jiangnianxue": {
        "name": "江念雪",
        "assets_dir": _STATIC_DIR / "jiangnianxue-pet-assets",
        "static_prefix": JIANGNIANXUE_PET_ASSETS_STATIC_PREFIX,
        "version": JIANGNIANXUE_PET_ASSETS_VERSION,
    },
}


def normalize_pet_character(character: str | None) -> str:
    """Return a known pet character id, falling back to "default"."""
    key = str(character or "").strip().lower()
    return key if key in PET_CHARACTERS else "default"


def with_pet_character_query(url: str, character: str | None) -> str:
    """Append ``character=<id>`` when the character is not the default pack."""
    char = normalize_pet_character(character)
    if char == "default":
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}character={urllib.parse.quote(char)}"


def _character_assets_dir(character: str | None) -> Path:
    return Path(PET_CHARACTERS[normalize_pet_character(character)]["assets_dir"])


def _character_webm_dir(character: str | None) -> Path:
    return _character_assets_dir(character) / "webm"


def _character_catalog_path(character: str | None) -> Path:
    return _character_assets_dir(character) / "animation-catalog.json"

# Dialogue-state primary clip (first of each pool). Pools rotate on the pet page / settings preview.
SELF_HOSTED_STATE_CLIP_POOLS: dict[str, tuple[str, ...]] = {
    "idle": (
        "待机呼吸休闲.webm",
        "悠闲哼歌.webm",
        "东张西望.webm",
        "原地漂浮踏步.webm",
        "摇扇纳凉.webm",
        "超大伸懒腰.webm",
        "哈欠连天.webm",
        "晨间刷牙.webm",
        "照镜子.webm",
        "碎碎念-发呆碎碎念.webm",
    ),
    "listening": (
        "工作状态-原地踱步张望.webm",
        "东张西望.webm",
        "原地漂浮踏步.webm",
        "螃蟹走路.webm",
    ),
    "thinking": (
        "工作状态-思考冒泡.webm",
        "工作状态-忙碌点按.webm",
        "工作状态-清点归档.webm",
        "写代码.webm",
        "轻快记录.webm",
        "深度思考碎碎念.webm",
    ),
    "synthesizing": (
        "工作状态-忙碌点按.webm",
        "工作状态-思考冒泡.webm",
        "轻快记录.webm",
    ),
    "speaking": (
        "工作状态-雀跃庆祝.webm",
        "点击回应-元气挥手.webm",
        "开心小跑.webm",
        "悠闲哼歌.webm",
    ),
    "error": (
        "工作状态-垂头叹气冒汗.webm",
        "碰撞回应-眩晕扶额.webm",
        "余额-袋空如洗.webm",
        "点击回应-傲娇生气.webm",
    ),
}
SELF_HOSTED_STATE_CLIPS: dict[str, str] = {
    key: clips[0] for key, clips in SELF_HOSTED_STATE_CLIP_POOLS.items() if clips
}

# 江念雪 (jiangnianxue) character pools — small dedicated pack, one clip per
# dialogue state plus interaction one-shots.
JIANGNIANXUE_STATE_CLIP_POOLS: dict[str, tuple[str, ...]] = {
    "idle": ("待机呼吸.webm", "无聊-闭眼哼歌.webm", "无聊-低头看书.webm"),
    "listening": ("聆听倾听.webm",),
    "thinking": ("抱书思考.webm",),
    "synthesizing": ("抱书思考.webm",),
    "speaking": ("抱书讲述.webm", "点击回应-挥手打招呼.webm"),
    "error": ("扶额叹气.webm",),
}
JIANGNIANXUE_STATE_CLIPS: dict[str, str] = {
    key: clips[0] for key, clips in JIANGNIANXUE_STATE_CLIP_POOLS.items() if clips
}
JIANGNIANXUE_EXPRESSION_CLIPS: dict[str, str] = {
    "idle": "待机呼吸.webm",
    "listening": "聆听倾听.webm",
    "thinking": "抱书思考.webm",
    "reading": "无聊-低头看书.webm",
    "dictating": "抱书讲述.webm",
    "sad": "扶额叹气.webm",
    "happy": "点击回应-挥手打招呼.webm",
    "notifying": "点击回应-挥手打招呼.webm",
    "shy": "点击回应-害羞捂脸.webm",
    "celebrate": "双击-抱书转圈.webm",
    "playful": "双击-抱书转圈.webm",
    "drowsy": "无聊-伸懒腰哈欠.webm",
    "bored": "无聊-伸懒腰哈欠.webm",
    "humming": "无聊-闭眼哼歌.webm",
}

CHARACTER_STATE_CLIP_POOLS: dict[str, dict[str, tuple[str, ...]]] = {
    "default": SELF_HOSTED_STATE_CLIP_POOLS,
    "jiangnianxue": JIANGNIANXUE_STATE_CLIP_POOLS,
}
# CHARACTER_EXPRESSION_CLIPS is defined after DSH_PET_EXPRESSION_CLIPS below.


def _clip_filename(name: str) -> str:
    raw = str(name or "").strip()
    if not raw:
        return ""
    return raw if raw.endswith(".webm") else f"{raw}.webm"


@lru_cache(maxsize=8)
def load_animation_catalog(character: str | None = None) -> dict[str, Any]:
    """Load the checked-in animation catalog + trigger matrix for a character."""
    character = normalize_pet_character(character)
    catalog_path = _character_catalog_path(character)
    if not catalog_path.is_file():
        return {
            "source": f"dsh-pet@{DSH_PET_ASSETS_VERSION}",
            "upstream_repo": DSH_PET_REPO_URL,
            "license": "CC BY-NC-SA 4.0",
            "categories": [],
            "pools": {},
            "triggers": {
                "click": [],
                "double_click": [],
                "boredom": [],
                "active": "all",
            },
            "trigger_matrix": {},
            "notes": [],
        }
    return json.loads(catalog_path.read_text(encoding="utf-8"))


def list_self_hosted_asset_files(character: str | None = None) -> tuple[str, ...]:
    """All local `.webm` filenames under the character's webm dir (sorted)."""
    webm_dir = _character_webm_dir(character)
    if not webm_dir.is_dir():
        return ()
    return tuple(sorted(p.name for p in webm_dir.glob("*.webm")))


def _trigger_clip_tuple(trigger_key: str, character: str | None = None) -> tuple[str, ...]:
    cat = load_animation_catalog(character)
    names = cat.get("triggers", {}).get(trigger_key) or []
    if not isinstance(names, list):
        return ()
    out: list[str] = []
    seen: set[str] = set()
    available = set(list_self_hosted_asset_files(character))
    for name in names:
        filename = _clip_filename(str(name))
        if not filename or filename in seen:
            continue
        if available and filename not in available:
            continue
        seen.add(filename)
        out.append(filename)
    return tuple(out)


def normalize_pet_clip_name(name: str, character: str | None = None) -> str | None:
    """Accept stem or `.webm` filename; return filename if present locally.

    With no explicit character, a clip is accepted when it exists for ANY
    known character (the pet page for that character resolves its own dir).
    """
    filename = _clip_filename(name)
    if not filename:
        return None
    if ".." in filename or "/" in filename or "\\" in filename:
        return None
    if character is not None:
        available = set(list_self_hosted_asset_files(character))
        return filename if filename in available else None
    for char_id in PET_CHARACTERS:
        if filename in set(list_self_hosted_asset_files(char_id)):
            return filename
    return None


_FALLBACK_CLICK_CLIPS: tuple[str, ...] = (
    "点击回应-开心跃动.webm",
    "点击回应-挠痒咯咯笑.webm",
    "点击回应-害羞惊讶.webm",
    "点击回应-傲娇生气.webm",
    "点击回应-元气挥手.webm",
    "被吓一跳.webm",
    "超大伸懒腰.webm",
)


def self_hosted_click_clips(character: str | None = None) -> tuple[str, ...]:
    clips = _trigger_clip_tuple("click", character)
    if clips:
        return clips
    return _FALLBACK_CLICK_CLIPS if normalize_pet_character(character) == "default" else ()


def self_hosted_double_click_clips(character: str | None = None) -> tuple[str, ...]:
    return _trigger_clip_tuple("double_click", character)


def self_hosted_boredom_clips(character: str | None = None) -> tuple[str, ...]:
    return _trigger_clip_tuple("boredom", character)


def __getattr__(name: str) -> Any:
    """Live asset tuples — never freeze a partial pack from an early import."""
    if name == "SELF_HOSTED_ASSET_FILES":
        return list_self_hosted_asset_files()
    if name == "SELF_HOSTED_CLICK_CLIPS":
        return self_hosted_click_clips()
    if name == "SELF_HOSTED_DOUBLE_CLICK_CLIPS":
        return self_hosted_double_click_clips()
    if name == "SELF_HOSTED_BOREDOM_CLIPS":
        return self_hosted_boredom_clips()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

# Rich aora expression id -> real default-role clip (NOT the old 12-clip nearest-neighbor collapse).
DSH_PET_EXPRESSION_CLIPS: dict[str, str] = {
    "idle": "待机呼吸休闲.webm",
    "sleeping": "睡觉-循环.webm",
    "drowsy": "哈欠连天.webm",
    "bored": "超大伸懒腰.webm",
    "waking": "睡觉-起来.webm",
    "powering-down": "睡觉-开始.webm",
    "listening": "工作状态-原地踱步张望.webm",
    "thinking": "工作状态-思考冒泡.webm",
    "searching": "东张西望.webm",
    "reading": "轻快记录.webm",
    "writing": "写代码.webm",
    "working": "工作状态-忙碌点按.webm",
    "loading": "工作状态-清点归档.webm",
    "progress": "原地漂浮踏步.webm",
    "radar": "照镜子.webm",
    "orbit": "小幅度原地360度旋转展示.webm",
    "dictating": "工作状态-雀跃庆祝.webm",
    "uploading": "螃蟹走路.webm",
    "sending": "开心小跑.webm",
    "receiving": "期待开饭.webm",
    "messaging": "原地敲击桌面互动.webm",
    "waiting": "碎碎念-发呆碎碎念.webm",
    "spawning": "整体换装试色.webm",
    "composing": "深度思考碎碎念.webm",
    "dragging": "被鼠标拖拽悬空反馈.webm",
    "happy": "点击回应-开心跃动.webm",
    "excited": "侧身急躁跑.webm",
    "laughing": "点击回应-挠痒咯咯笑.webm",
    "playful": "用鲸鱼尾巴拍打地面.webm",
    "proud": "女仆屈膝礼仪.webm",
    "celebrate": "拆礼物.webm",
    "bouncing": "原地重力下蹲压缩.webm",
    "shy": "点击回应-害羞惊讶.webm",
    "sad": "工作状态-垂头叹气冒汗.webm",
    "angry": "点击回应-傲娇生气.webm",
    "confused": "碰撞回应-眩晕扶额.webm",
    "suspicious": "碎碎念-对屏碎碎念.webm",
    "surprised": "被吓一跳.webm",
    "scared": "打瞌睡被惊醒.webm",
    "curious": "偷吃零食被抓住.webm",
    "humming": "悠闲哼歌.webm",
    "alerting": "玩游戏气急败坏.webm",
    "notifying": "点击回应-元气挥手.webm",
    "refusing": "余额-分文不剩.webm",
}


CHARACTER_EXPRESSION_CLIPS: dict[str, dict[str, str]] = {
    "default": DSH_PET_EXPRESSION_CLIPS,
    "jiangnianxue": JIANGNIANXUE_EXPRESSION_CLIPS,
}


def self_hosted_state_clip_pools(character: str | None = None) -> dict[str, tuple[str, ...]]:
    """Orb-state → clip pools (filtered to files that exist on disk)."""
    character = normalize_pet_character(character)
    available = set(list_self_hosted_asset_files(character))
    pools = CHARACTER_STATE_CLIP_POOLS.get(character, SELF_HOSTED_STATE_CLIP_POOLS)
    out: dict[str, tuple[str, ...]] = {}
    for key, clips in pools.items():
        kept = tuple(c for c in clips if not available or c in available)
        if kept:
            out[key] = kept
    return out


def self_hosted_expression_clips(character: str | None = None) -> dict[str, str]:
    """Expression id → clip, dropping entries whose file is missing."""
    character = normalize_pet_character(character)
    available = set(list_self_hosted_asset_files(character))
    expr_map = CHARACTER_EXPRESSION_CLIPS.get(character, DSH_PET_EXPRESSION_CLIPS)
    out: dict[str, str] = {}
    for expr, clip in expr_map.items():
        if available and clip not in available:
            continue
        out[expr] = clip
    return out


def preview_mapping_payload(character: str | None = None) -> dict[str, Any]:
    """Payload for settings preview + pet page: state pools, expression map, trigger pools."""
    character = normalize_pet_character(character)
    pools = self_hosted_state_clip_pools(character)
    return {
        "character": character,
        "state_pools": {k: list(v) for k, v in pools.items()},
        "state_primary": {k: v[0] for k, v in pools.items() if v},
        "expression_clips": self_hosted_expression_clips(character),
        "click": list(self_hosted_click_clips(character)),
        "double_click": list(self_hosted_double_click_clips(character)),
        "boredom": list(self_hosted_boredom_clips(character)),
        "lines": load_animation_catalog(character).get("lines", {}),
    }


def distinct_self_hosted_clips_for_group(group_id: str) -> tuple[str, ...]:
    """Distinct .webm clips reachable within one EXPRESSION_GROUPS bucket on dsh-pet."""
    from lx04_onebot.web.expressions import group_expression_states

    expr_map = self_hosted_expression_clips()
    out: list[str] = []
    seen: set[str] = set()
    for state in group_expression_states(group_id):
        clip = expr_map.get(state) or SELF_HOSTED_STATE_CLIPS.get(state)
        if not clip:
            continue
        if clip not in seen:
            seen.add(clip)
            out.append(clip)
    return tuple(out)


def select_self_hosted_clip(orb_state: str, *, thinking_stage: str = "", character: str | None = None) -> str:
    """Map an lx04-onebot orb state (+ optional thinking_stage) to the primary self-hosted .webm clip."""
    character = normalize_pet_character(character)
    pools = self_hosted_state_clip_pools(character)
    primary = {k: v[0] for k, v in pools.items() if v}
    st = (orb_state or "idle").strip().lower()
    stage = (thinking_stage or "").strip().lower()
    if st == "thinking" and stage == "synthesizing":
        return primary.get("synthesizing", primary.get("idle", ""))
    return primary.get(st, primary.get("idle", ""))

# Official dsh-pet work-status tiers (order matches animations.events.workStatus indices).
WORK_STATUS_STATES: tuple[str, ...] = (
    "thinking",  # index 0
    "working",   # index 1
    "result",    # index 2
    "waiting",   # index 3
    "success",   # index 4
    "error",     # index 5
)
WORK_STATUS_INDEX: dict[str, int] = {name: idx for idx, name in enumerate(WORK_STATUS_STATES)}
MAX_WORK_STATUS_TASK_CHARS = 40

_SAFE_IDENTIFIER_RE = re.compile(r"^[^/\\\x00-\x1f\x7f?#%]+$")
_ALLOWED_THUMB_EXTS = (".webm", ".mov")
_ALLOWED_PIC_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
_SENSITIVE_KEY_TOKENS = frozenset(
    {
        "apikey",
        "api_key",
        "token",
        "accesstoken",
        "access_token",
        "secret",
        "password",
        "passwd",
        "authorization",
        "cookie",
        "credential",
        "credentials",
        "privatekey",
        "private_key",
    }
)
_STRIPPED_HEADERS = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "proxy-authorization",
    }
)
_MAX_PROXY_JSON_BYTES = 2 * 1024 * 1024
_MAX_PROXY_ASSET_BYTES = 12 * 1024 * 1024


@dataclass(frozen=True)
class DshPetStateAction:
    """Mapped dsh-pet work-status/wake action for an lx04-onebot orb state."""

    orb_state: str
    action: str  # "clear_work_status" | "set_work_status"
    work_status: str | None
    task: str | None
    wake_pet: bool = False
    work_status_index: int | None = None


@dataclass(frozen=True)
class DshPetProxyResult:
    """Result of forwarding a single allowlisted request to local dsh-pet."""

    status: int
    body: bytes
    content_type: str
    cache_control: str = "no-store"


def trim_work_status_task(raw: str | None, *, max_chars: int = MAX_WORK_STATUS_TASK_CHARS) -> str | None:
    """Strip Markdown and trim task text to <= 40 Unicode codepoints for dsh-pet /work-status."""
    plain = markdown_to_speaker_plain(raw or "")
    collapsed = re.sub(r"\s+", " ", plain).strip()
    if not collapsed:
        return None
    limit = max(1, int(max_chars))
    if len(collapsed) <= limit:
        return collapsed
    if limit == 1:
        return collapsed[:1]
    return collapsed[: limit - 1].rstrip() + "…"


def map_orb_state_to_dsh_pet(
    orb_state: str,
    *,
    subtitle: str = "",
    thinking_stage: str = "",
    thinking_detail: str = "",
) -> DshPetStateAction:
    """Map lx04-onebot orb states onto dsh-pet's /work-status (+ idempotent /wake) contract.

    Never invokes dsh-pet chat/whisper/TTS endpoints so speaker audio remains single-source.
    """
    st = (orb_state or "idle").strip().lower()
    stage = (thinking_stage or "").strip().lower()

    if st == "listening":
        return DshPetStateAction(
            orb_state="listening",
            action="set_work_status",
            work_status="waiting",
            task=trim_work_status_task(subtitle or "聆听中…"),
            wake_pet=True,
            work_status_index=WORK_STATUS_INDEX["waiting"],
        )

    if st == "thinking":
        if stage == "synthesizing":
            return DshPetStateAction(
                orb_state="thinking",
                action="set_work_status",
                work_status="working",
                task=trim_work_status_task(thinking_detail or subtitle or "正在合成语音…"),
                wake_pet=True,
                work_status_index=WORK_STATUS_INDEX["working"],
            )
        return DshPetStateAction(
            orb_state="thinking",
            action="set_work_status",
            work_status="thinking",
            task=trim_work_status_task(thinking_detail or subtitle or "思考中…"),
            wake_pet=True,
            work_status_index=WORK_STATUS_INDEX["thinking"],
        )

    if st == "speaking":
        return DshPetStateAction(
            orb_state="speaking",
            action="set_work_status",
            work_status="success",
            task=trim_work_status_task(subtitle or "播报中"),
            wake_pet=False,
            work_status_index=WORK_STATUS_INDEX["success"],
        )

    if st == "error":
        return DshPetStateAction(
            orb_state="error",
            action="set_work_status",
            work_status="error",
            task=trim_work_status_task(subtitle or "出错了"),
            wake_pet=False,
            work_status_index=WORK_STATUS_INDEX["error"],
        )

    # idle (and any unrecognized state) clears the external work-status slot so the pet returns to idle.
    return DshPetStateAction(
        orb_state="idle",
        action="clear_work_status",
        work_status=None,
        task=None,
        wake_pet=False,
        work_status_index=None,
    )


def _validate_upstream_url(upstream_url: str) -> str:
    cleaned = _clean_base_url(upstream_url, DEFAULT_DSH_PET_UPSTREAM_URL)
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid dsh-pet upstream URL: {upstream_url!r}")
    return cleaned


def _is_safe_segment(seg: str) -> bool:
    if not seg or seg in {".", ".."}:
        return False
    if ".." in seg or "\\" in seg or "/" in seg:
        return False
    return bool(_SAFE_IDENTIFIER_RE.match(seg))


def sanitize_dsh_pet_payload(obj: Any) -> Any:
    """Recursively remove any credential-like keys from proxied JSON responses."""
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            norm = re.sub(r"[^a-z0-9_]", "", str(k).lower())
            if norm in _SENSITIVE_KEY_TOKENS:
                continue
            cleaned[k] = sanitize_dsh_pet_payload(v)
        return cleaned
    if isinstance(obj, list):
        return [sanitize_dsh_pet_payload(item) for item in obj]
    return obj


def is_allowed_dsh_pet_proxy_path(method: str, rel_path: str) -> tuple[bool, str]:
    """Check whether (method, rel_path) is on the strict dsh-pet speaker proxy allowlist.

    Explicitly blocks admin, shutdown, config mutation, chat/whisper/todo/balance, and voice/TTS routes.
    """
    m = (method or "GET").strip().upper()
    raw = (rel_path or "").strip()
    if not raw.startswith("/"):
        raw = "/" + raw
    if "\\" in raw or "\x00" in raw:
        return False, "invalid path characters"

    decoded_segments = [urllib.parse.unquote(seg) for seg in raw.split("/") if seg != ""]
    if any(seg in {".", ".."} or ".." in seg or "\\" in seg or "/" in seg for seg in decoded_segments):
        return False, "path traversal blocked"

    norm = "/" + "/".join(decoded_segments)

    if m == "GET":
        if norm in {"/health", f"{DSH_PET_API_PREFIX}/state", f"{DSH_PET_API_PREFIX}/config"}:
            return True, ""
        if norm in {f"{DSH_PET_API_PREFIX}/logo", f"{DSH_PET_API_PREFIX}/character"}:
            return True, ""
        if (
            len(decoded_segments) == 4
            and decoded_segments[0] == "dsh-pet-7340"
            and decoded_segments[1] == "thumb"
        ):
            pet_id, filename = decoded_segments[2], decoded_segments[3]
            if not _is_safe_segment(pet_id) or not _is_safe_segment(filename):
                return False, "invalid thumb segment"
            if not filename.lower().endswith(_ALLOWED_THUMB_EXTS):
                return False, "unsupported animation extension"
            return True, ""
        if (
            len(decoded_segments) >= 3
            and decoded_segments[0] == "dsh-pet-7340"
            and decoded_segments[1] == "pic"
        ):
            tail = decoded_segments[2:]
            if not all(_is_safe_segment(seg) for seg in tail):
                return False, "invalid pic segment"
            if not tail[-1].lower().endswith(_ALLOWED_PIC_EXTS):
                return False, "unsupported pic extension"
            return True, ""
        return False, f"route not allowlisted for GET: {norm}"

    if m == "POST":
        if norm in {
            f"{DSH_PET_API_PREFIX}/work-status",
            f"{DSH_PET_API_PREFIX}/wake",
            f"{DSH_PET_API_PREFIX}/sleep",
            f"{DSH_PET_API_PREFIX}/anim",
        }:
            return True, ""
        return False, f"route not allowlisted for POST: {norm}"

    if m == "DELETE":
        if norm == f"{DSH_PET_API_PREFIX}/work-status":
            return True, ""
        return False, f"route not allowlisted for DELETE: {norm}"

    return False, f"method not allowlisted: {m}"


def _filter_query_for_proxy(norm_path: str, query_string: str) -> str:
    parsed = urllib.parse.parse_qs(query_string, keep_blank_values=False)
    out: dict[str, str] = {}
    if norm_path == f"{DSH_PET_API_PREFIX}/state":
        if "since" in parsed:
            try:
                since_val = max(0, int(parsed["since"][0]))
                out["since"] = str(since_val)
            except ValueError:
                pass
        if "timeout" in parsed:
            try:
                timeout_val = max(0, min(10000, int(parsed["timeout"][0])))
                out["timeout"] = str(timeout_val)
            except ValueError:
                pass
        if ("since" in out) != ("timeout" in out):
            out.clear()
    elif norm_path in {f"{DSH_PET_API_PREFIX}/logo", f"{DSH_PET_API_PREFIX}/character"}:
        root = (parsed.get("root") or [""])[0].strip()
        if root and _is_safe_segment(root):
            out["root"] = root
    elif norm_path in {
        f"{DSH_PET_API_PREFIX}/wake",
        f"{DSH_PET_API_PREFIX}/sleep",
        f"{DSH_PET_API_PREFIX}/anim",
    }:
        pet = (parsed.get("pet") or [""])[0].strip()
        if pet and _is_safe_segment(pet):
            out["pet"] = pet
        if norm_path == f"{DSH_PET_API_PREFIX}/anim":
            lock_id = (parsed.get("lock") or [""])[0].strip()
            if lock_id and _is_safe_segment(lock_id):
                out["lock"] = lock_id
            surface = (parsed.get("surface") or [""])[0].strip().lower()
            if surface in {"web", "desktop", "both"}:
                out["surface"] = surface
    return urllib.parse.urlencode(out)


def _validate_and_normalize_proxy_body(norm_path: str, method: str, raw_body: bytes) -> tuple[bool, bytes | str]:
    if method != "POST":
        return True, b""
    if norm_path in {f"{DSH_PET_API_PREFIX}/wake", f"{DSH_PET_API_PREFIX}/sleep"}:
        return True, b""
    if not raw_body:
        return False, "JSON body required"
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return False, f"invalid JSON body: {exc}"
    if not isinstance(parsed, dict):
        return False, "JSON body must be an object"

    if norm_path == f"{DSH_PET_API_PREFIX}/work-status":
        state = str(parsed.get("state") or "").strip()
        if state not in WORK_STATUS_STATES:
            return False, f"unsupported work-status state: {state!r}"
        payload: dict[str, Any] = {"state": state}
        if "task" in parsed:
            raw_task = parsed["task"]
            if raw_task is None:
                payload["task"] = None
            elif isinstance(raw_task, str):
                payload["task"] = trim_work_status_task(raw_task)
            else:
                return False, "work-status task must be string or null"
        return True, json.dumps(payload, ensure_ascii=False).encode("utf-8")

    if norm_path == f"{DSH_PET_API_PREFIX}/anim":
        if "url" in parsed:
            return False, "external animation url is blocked on LAN proxy; use animation name"
        name = str(parsed.get("name") or "").strip()
        if not name or len(name) > 120:
            return False, "valid animation name is required"
        payload = {"name": name}
        if "facing" in parsed and parsed["facing"] is not None:
            facing = str(parsed["facing"]).strip()
            if facing not in {"left", "right"}:
                return False, "facing must be 'left' or 'right'"
            payload["facing"] = facing
        return True, json.dumps(payload, ensure_ascii=False).encode("utf-8")

    return False, f"unexpected POST route: {norm_path}"


def proxy_dsh_pet_request(
    upstream_url: str,
    method: str,
    rel_path: str,
    *,
    query_string: str = "",
    body: bytes = b"",
    timeout: float = 5.0,
) -> DshPetProxyResult:
    """Forward an allowlisted request from the LAN WebView to local dsh-pet (never leaks secrets)."""
    try:
        base = _validate_upstream_url(upstream_url)
    except ValueError as exc:
        return DshPetProxyResult(
            status=400,
            body=json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8"),
            content_type="application/json; charset=utf-8",
        )

    m = (method or "GET").strip().upper()
    allowed, reason = is_allowed_dsh_pet_proxy_path(m, rel_path)
    if not allowed:
        return DshPetProxyResult(
            status=403,
            body=json.dumps(
                {"ok": False, "error": f"dsh-pet proxy blocked: {reason}"},
                ensure_ascii=False,
            ).encode("utf-8"),
            content_type="application/json; charset=utf-8",
        )

    decoded_segments = [urllib.parse.unquote(seg) for seg in rel_path.split("/") if seg != ""]
    norm_path = "/" + "/".join(decoded_segments)
    encoded_path = "/" + "/".join(urllib.parse.quote(seg, safe="") for seg in decoded_segments)
    filtered_qs = _filter_query_for_proxy(norm_path, query_string)
    target_url = f"{base}{encoded_path}" + (f"?{filtered_qs}" if filtered_qs else "")

    ok_body, normalized_body = _validate_and_normalize_proxy_body(norm_path, m, body)
    if not ok_body:
        return DshPetProxyResult(
            status=400,
            body=json.dumps({"ok": False, "error": str(normalized_body)}, ensure_ascii=False).encode("utf-8"),
            content_type="application/json; charset=utf-8",
        )
    send_body = normalized_body if isinstance(normalized_body, bytes) and normalized_body else None

    headers: dict[str, str] = {"Accept": "*/*"}
    if send_body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"

    # Cap timeout generously for long-poll /state (<= 10s) and fast for normal requests.
    eff_timeout = float(timeout)
    if norm_path == f"{DSH_PET_API_PREFIX}/state" and "timeout=" in filtered_qs:
        eff_timeout = max(eff_timeout, 12.0)

    is_static_asset = (
        norm_path.startswith(f"{DSH_PET_API_PREFIX}/thumb/")
        or norm_path.startswith(f"{DSH_PET_API_PREFIX}/pic/")
        or norm_path in {f"{DSH_PET_API_PREFIX}/logo", f"{DSH_PET_API_PREFIX}/character"}
    )
    max_resp_bytes = _MAX_PROXY_ASSET_BYTES if is_static_asset else _MAX_PROXY_JSON_BYTES
    cache_control = "public, max-age=300" if is_static_asset else "no-store"

    req = urllib.request.Request(target_url, data=send_body, headers=headers, method=m)
    try:
        with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
            resp_status = int(resp.status)
            resp_ct = resp.headers.get("Content-Type") or "application/octet-stream"
            data = resp.read(max_resp_bytes + 1)
            if len(data) > max_resp_bytes:
                return DshPetProxyResult(
                    status=502,
                    body=json.dumps(
                        {"ok": False, "error": "dsh-pet upstream response exceeded size limit"},
                        ensure_ascii=False,
                    ).encode("utf-8"),
                    content_type="application/json; charset=utf-8",
                )
    except urllib.error.HTTPError as exc:
        err_ct = exc.headers.get("Content-Type") if exc.headers else "application/json; charset=utf-8"
        raw_err = exc.read(_MAX_PROXY_JSON_BYTES)
        if "application/json" in (err_ct or "").lower():
            try:
                sanitized = sanitize_dsh_pet_payload(json.loads(raw_err.decode("utf-8")))
                raw_err = json.dumps(sanitized, ensure_ascii=False).encode("utf-8")
            except Exception:
                pass
        return DshPetProxyResult(
            status=int(exc.code),
            body=raw_err,
            content_type=err_ct or "application/json; charset=utf-8",
            cache_control="no-store",
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason_str = str(getattr(exc, "reason", exc) or exc)
        return DshPetProxyResult(
            status=502,
            body=json.dumps(
                {
                    "ok": False,
                    "error": "dsh-pet upstream unreachable",
                    "upstream_url": base,
                    "detail": reason_str,
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            content_type="application/json; charset=utf-8",
            cache_control="no-store",
        )

    # Recursively sanitize proxied JSON payloads (especially GET /config) so secrets never leak.
    if norm_path == f"{DSH_PET_API_PREFIX}/config" or "application/json" in resp_ct.lower():
        if data:
            try:
                parsed_json = json.loads(data.decode("utf-8"))
                sanitized = sanitize_dsh_pet_payload(parsed_json)
                data = json.dumps(sanitized, ensure_ascii=False).encode("utf-8")
                resp_ct = "application/json; charset=utf-8"
            except Exception:
                pass

    return DshPetProxyResult(
        status=resp_status,
        body=data,
        content_type=resp_ct,
        cache_control=cache_control,
    )


class DshPetClient:
    """Thin stdlib HTTP client for a local PC2005-cloud/dsh-pet server (default 127.0.0.1:3080)."""

    def __init__(
        self,
        upstream_url: str = DEFAULT_DSH_PET_UPSTREAM_URL,
        *,
        timeout: float = 1.5,
    ) -> None:
        self.upstream_url = _validate_upstream_url(upstream_url)
        self.timeout = float(timeout)

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        url = f"{self.upstream_url}{path}"
        data: bytes | None = None
        headers: dict[str, str] = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read(_MAX_PROXY_JSON_BYTES).decode("utf-8", errors="replace").strip()
                if not raw:
                    return int(resp.status), {"ok": True}
                try:
                    return int(resp.status), json.loads(raw)
                except json.JSONDecodeError:
                    return int(resp.status), {"ok": True, "raw": raw}
        except urllib.error.HTTPError as exc:
            body = exc.read(_MAX_PROXY_JSON_BYTES).decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"dsh-pet HTTP {exc.code} on {method} {path}: {body or exc}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(f"dsh-pet unreachable at {self.upstream_url}: {getattr(exc, 'reason', exc)}") from exc

    def probe(self) -> dict[str, Any]:
        """Probe local dsh-pet reachability (works in both standalone mode and DSH plugin mode)."""
        mode = "unreachable"
        health_info: dict[str, Any] | None = None
        try:
            st, body = self._request("GET", "/health")
            if st == 200 and isinstance(body, dict):
                health_info = sanitize_dsh_pet_payload(body)
                mode = "standalone"
        except Exception:
            health_info = None

        try:
            st, state_body = self._request("GET", f"{DSH_PET_API_PREFIX}/state")
            if st == 200 and isinstance(state_body, dict):
                if mode == "unreachable":
                    mode = "dsh_plugin"
                pets_map = state_body.get("pets") if isinstance(state_body.get("pets"), dict) else {}
                sections = state_body.get("sections") if isinstance(state_body.get("sections"), dict) else {}
                ws_leaf = sections.get("workStatus") if isinstance(sections.get("workStatus"), dict) else {}
                return {
                    "reachable": True,
                    "upstream_url": self.upstream_url,
                    "mode": mode,
                    "counter": int(state_body.get("counter") or 0),
                    "pets": list(pets_map.keys()),
                    "work_status": ws_leaf.get("data") if isinstance(ws_leaf, dict) else None,
                    "health": health_info,
                    "error": "",
                }
        except Exception as exc:
            return {
                "reachable": False,
                "upstream_url": self.upstream_url,
                "mode": "unreachable",
                "counter": 0,
                "pets": [],
                "work_status": None,
                "health": health_info,
                "error": str(exc),
            }

        return {
            "reachable": False,
            "upstream_url": self.upstream_url,
            "mode": "unreachable",
            "counter": 0,
            "pets": [],
            "work_status": None,
            "health": health_info,
            "error": "Unexpected response from /dsh-pet-7340/state",
        }

    def wake_pet(self, pet_id: str = DEFAULT_DSH_PET_ID) -> dict[str, Any]:
        safe_pet = urllib.parse.quote((pet_id or DEFAULT_DSH_PET_ID).strip() or DEFAULT_DSH_PET_ID, safe="")
        _, body = self._request("POST", f"{DSH_PET_API_PREFIX}/wake?pet={safe_pet}")
        return body if isinstance(body, dict) else {"ok": True}

    def set_work_status(self, state: str, *, task: str | None = None) -> dict[str, Any]:
        if state not in WORK_STATUS_STATES:
            raise ValueError(f"Unsupported dsh-pet work-status state: {state!r}")
        payload: dict[str, Any] = {"state": state, "task": trim_work_status_task(task)}
        _, body = self._request("POST", f"{DSH_PET_API_PREFIX}/work-status", payload)
        return body if isinstance(body, dict) else {"ok": True}

    def clear_work_status(self) -> dict[str, Any]:
        _, body = self._request("DELETE", f"{DSH_PET_API_PREFIX}/work-status")
        return body if isinstance(body, dict) else {"ok": True}

    def sync_orb_state(
        self,
        orb_state: str,
        *,
        subtitle: str = "",
        thinking_stage: str = "",
        thinking_detail: str = "",
        pet_id: str = DEFAULT_DSH_PET_ID,
    ) -> dict[str, Any]:
        """Push mapped lx04-onebot orb state to dsh-pet /work-status (+ idempotent /wake)."""
        mapped = map_orb_state_to_dsh_pet(
            orb_state,
            subtitle=subtitle,
            thinking_stage=thinking_stage,
            thinking_detail=thinking_detail,
        )
        woke = False
        try:
            if mapped.wake_pet:
                try:
                    self.wake_pet(pet_id=pet_id)
                    woke = True
                except Exception:
                    woke = False
            if mapped.action == "clear_work_status":
                resp = self.clear_work_status()
            else:
                assert mapped.work_status is not None
                resp = self.set_work_status(mapped.work_status, task=mapped.task)
            return {
                "ok": True,
                "orb_state": mapped.orb_state,
                "action": mapped.action,
                "work_status": mapped.work_status,
                "task": mapped.task,
                "woke": woke,
                "response": resp,
                "error": "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "orb_state": mapped.orb_state,
                "action": mapped.action,
                "work_status": mapped.work_status,
                "task": mapped.task,
                "woke": woke,
                "response": None,
                "error": str(exc),
            }


# =============================================================================
# PhoneBox 12x6 Resizable Custom HTML Widgets for laoai-dsh-pet
# =============================================================================


def build_custom_html_dsh_pet_widget_snippet(
    lx04_base_url: str,
    *,
    pet_id: str = DEFAULT_DSH_PET_ID,
    home_page: str = "home",
    background_config: dict[str, Any] | None = None,
    character: str | None = None,
) -> str:
    """Build a self-hosted resizable PhoneBox Custom HTML desktop-pet widget served from :8875.

    - Serves the selected character `.webm` pack (default: `{base}/static/dsh-pet-assets/webm/`).
    - Videos stay muted; idle taps can play a short Web Audio cue separate from speaker TTS.
    - Polls `{base}/api/orb` (and accepts PhoneBox push updates) to map idle/listening/thinking/
      synthesizing/speaking/error states to clips.
    - Local interaction: single-tap / double-tap / boredom autoplay + active `pet_anim` push.
      NO drag physics.
    - Requires NO DSH process and NO `:3080` upstream proxy.
    - Falls back cleanly to a CSS orb placeholder if `<video>` playback fails on a target WebView.
    """
    _ = pet_id  # Reserved for API compatibility; self-hosted path uses local static assets.
    char = normalize_pet_character(character)
    info = PET_CHARACTERS[char]
    assets_root_prefix = f"/static/{Path(info['assets_dir']).name}"
    state_clips = {
        key: clips[0]
        for key, clips in self_hosted_state_clip_pools(char).items()
        if clips
    }
    base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
    base_js = json.dumps(base)
    home_js = json.dumps((home_page or "home").strip() or "home")
    assets_prefix_js = json.dumps(str(info["static_prefix"]))
    catalog_url_js = json.dumps(f"{assets_root_prefix}/animation-catalog.json")
    state_clips_js = json.dumps(state_clips, ensure_ascii=False)
    state_pools_js = json.dumps(
        {k: list(v) for k, v in self_hosted_state_clip_pools(char).items()},
        ensure_ascii=False,
    )
    expression_clips_js = json.dumps(self_hosted_expression_clips(char), ensure_ascii=False)
    click_clips_js = json.dumps(list(self_hosted_click_clips(char)), ensure_ascii=False)
    double_clips_js = json.dumps(list(self_hosted_double_click_clips(char)), ensure_ascii=False)
    boredom_clips_js = json.dumps(list(self_hosted_boredom_clips(char)), ensure_ascii=False)
    lines_js = json.dumps(load_animation_catalog(char).get("lines") or {}).replace("<", "\\u003c")
    # PhoneBox stores the HTML in its page config, so keep feedback and lines inline.
    feedback_css = (_STATIC_DIR / "pet-feedback.css").read_text(encoding="utf-8")
    feedback_js = (_STATIC_DIR / "pet-feedback.js").read_text(encoding="utf-8")
    bg_init_js = json.dumps(_normalize_desktop_background(background_config), ensure_ascii=False)
    from lx04_onebot.web.expressions import EXPRESSION_GROUPS

    expression_groups_js = json.dumps(
        {gid: list(g["states"]) for gid, g in EXPRESSION_GROUPS.items()},  # type: ignore[arg-type,union-attr]
        ensure_ascii=False,
    )
    return f"""<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: 100%; height: 100%; background: #000; color: #f4f6fb; overflow: hidden; font-family: "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", system-ui, sans-serif; -webkit-tap-highlight-color: transparent; user-select: none; touch-action: manipulation; }}
  .pet-wrap {{ position: relative; width: 100%; height: 100%; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 4px; background: #000; transition: background .25s ease; }}
  .pet-wrap.st-listening {{ background: radial-gradient(circle at 50% 50%, rgba(52,211,153,.20) 0%, #000 70%); }}
  .pet-wrap.st-thinking {{ background: radial-gradient(circle at 50% 50%, rgba(167,139,250,.22) 0%, #000 70%); }}
  .pet-wrap.st-speaking {{ background: radial-gradient(circle at 50% 50%, rgba(56,189,248,.22) 0%, #000 70%); }}
  .pet-wrap.st-error {{ background: radial-gradient(circle at 50% 50%, rgba(251,113,133,.22) 0%, #000 70%); }}
  .pet-wrap.has-custom-bg .pet-video, .pet-wrap.has-custom-bg .pet-shield {{ background: transparent; }}
  .pet-stage {{ position: relative; width: 100%; height: 100%; flex: 1 1 auto; min-height: 0; display: flex; align-items: center; justify-content: center; cursor: pointer; overflow: hidden; }}
  .pet-actor {{ position: relative; width: min(90%, 380px); height: min(94%, 360px); display: flex; align-items: center; justify-content: center; transform-origin: 50% 82%; will-change: transform; overflow: hidden; }}
  .pet-actor.is-squashing {{ animation: petSquash .36s cubic-bezier(.22,1,.36,1); }}
  .pet-video {{ position: absolute; left: 50%; top: 46%; width: 100%; height: 100%; max-width: none; max-height: none; object-fit: cover; object-position: center 40%; transform: translate(-50%, -50%) scale(1.42); background: #000; opacity: 0; z-index: 1; pointer-events: none; will-change: opacity; transition: none; }}
  .pet-video.is-loading {{ z-index: 1; opacity: 0.001; transition: none; }}
  .pet-video.is-prev {{ z-index: 2; opacity: 1; transition: none; }}
  .pet-video.is-active.is-ready {{ z-index: 3; opacity: 1; transition: opacity .09s ease-out; }}
  .pet-video::-webkit-media-controls, .pet-video::-webkit-media-controls-enclosure, .pet-video::-webkit-media-controls-panel, .pet-video::-webkit-media-controls-overlay-play-button, .pet-video::-webkit-media-controls-start-playback-button {{ display: none !important; -webkit-appearance: none; opacity: 0 !important; width: 0 !important; height: 0 !important; pointer-events: none; }}
  .pet-shield {{ position: absolute; inset: 0; z-index: 4; background: #000; pointer-events: none; }}
  .pet-actor.is-ready .pet-shield, .pet-wrap.is-fallback .pet-shield {{ display: none; }}
  .pet-badge {{ position: absolute; left: 12px; top: 8px; z-index: 7; display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px; border-radius: 999px; font-size: 11px; line-height: 1.3; background: rgba(15,23,42,.72); border: 1px solid rgba(148,163,184,.24); color: #cbd5e1; max-width: calc(100% - 16px); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; pointer-events: none; }}
  .pet-dot {{ width: 6.5px; height: 6.5px; border-radius: 50%; flex: 0 0 auto; background: #94a3b8; }}
  .pet-wrap.st-listening .pet-dot {{ background: #34d399; }}
  .pet-wrap.st-thinking .pet-dot {{ background: #a78bfa; }}
  .pet-wrap.st-speaking .pet-dot {{ background: #38bdf8; }}
  .pet-wrap.st-error .pet-dot {{ background: #fb7185; }}
  .pet-fallback {{ display: none; flex-direction: column; align-items: center; justify-content: center; text-align: center; padding: 10px; gap: 8px; width: 100%; height: 100%; pointer-events: none; }}
  .pet-wrap.is-fallback .pet-video {{ display: none; }}
  .pet-wrap.is-fallback .pet-fallback {{ display: flex; }}
  .pet-fb-orb {{ position: relative; width: 108px; height: 108px; border-radius: 50%; background: radial-gradient(circle at 36% 30%, #ffffff 0%, #e2e8f0 70%, #cbd5e1 100%); box-shadow: 0 0 24px rgba(56,189,248,.22); animation: petBreathe 3s ease-in-out infinite; }}
  .pet-wrap.st-listening .pet-fb-orb {{ box-shadow: 0 0 0 2px rgba(52,211,153,.45), 0 0 28px rgba(52,211,153,.28); }}
  .pet-wrap.st-thinking .pet-fb-orb {{ box-shadow: 0 0 0 2px rgba(167,139,250,.45), 0 0 28px rgba(167,139,250,.28); }}
  .pet-wrap.st-speaking .pet-fb-orb {{ box-shadow: 0 0 0 2px rgba(56,189,248,.48), 0 0 28px rgba(56,189,248,.30); }}
  .pet-wrap.st-error .pet-fb-orb {{ box-shadow: 0 0 0 2px rgba(251,113,133,.5), 0 0 24px rgba(251,113,133,.28); }}
  .pet-fb-eye {{ position: absolute; top: 35%; width: 12%; height: 18%; border-radius: 999px; background: #0f172a; }}
  .pet-fb-eye.l {{ left: 30%; }}
  .pet-fb-eye.r {{ right: 30%; }}
  .pet-fb-mouth {{ position: absolute; left: 50%; top: 60%; width: 18%; height: 8%; margin-left: -9%; border-bottom: 3px solid #0f172a; border-radius: 0 0 999px 999px; }}
  .pet-fb-hint {{ font-size: 11px; color: #94a3b8; }}
  @keyframes petSquash {{
    0% {{ transform: scale(1, 1); }}
    26% {{ transform: scale(1.16, 0.84); }}
    58% {{ transform: scale(0.93, 1.08); }}
    82% {{ transform: scale(1.04, 0.97); }}
    100% {{ transform: scale(1, 1); }}
  }}
  @keyframes petBreathe {{ 0%, 100% {{ transform: scale(1); }} 50% {{ transform: scale(1.03); }} }}
{feedback_css}
</style>
<div class="pet-wrap st-idle" id="petWrap" data-orb-state="idle" data-pet-mode="self-hosted" data-pet-fallback="false">
  <div class="pet-stage" id="petStage" role="button" tabindex="0" aria-label="老爱桌宠（点按互动）">
    <div class="pet-actor" id="petActor">
      <div class="pet-shield" id="petShield" aria-hidden="true"></div>
      <video class="pet-video" id="petVideo" data-slot="a" muted playsinline webkit-playsinline autoplay loop preload="auto" disablepictureinpicture disableremoteplayback controlslist="nodownload nofullscreen noremoteplayback" poster="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="></video>
      <video class="pet-video" id="petVideoB" data-slot="b" muted playsinline webkit-playsinline preload="auto" disablepictureinpicture disableremoteplayback controlslist="nodownload nofullscreen noremoteplayback" poster="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="></video>
      <div class="pet-fallback" id="petFallback" aria-hidden="true">
        <div class="pet-fb-orb">
          <div class="pet-fb-eye l"></div>
          <div class="pet-fb-eye r"></div>
          <div class="pet-fb-mouth"></div>
        </div>
        <div class="pet-fb-hint" id="petFallbackHint">WebView 视频降级占位</div>
      </div>
    </div>
    <div class="pet-bubble" id="petBubble" role="status" hidden></div>
  </div>
  <div class="pet-badge" id="petBadge"><span class="pet-dot"></span><span id="petStatusText">待机中</span></div>
</div>
<script>
{feedback_js}
(function () {{
  "use strict";
  var BASE = {base_js};
  var HOME = {home_js};
  var ASSETS_PREFIX = {assets_prefix_js};
  var CATALOG_URL = BASE + {catalog_url_js};
  var BOREDOM_MS = 45000;
  var STATE_CLIPS = {state_clips_js};
  var STATE_CLIP_POOLS = {state_pools_js};
  var CLICK_CLIPS = {click_clips_js};
  var DOUBLE_CLICK_CLIPS = {double_clips_js};
  var BOREDOM_CLIPS = {boredom_clips_js};
  var EXPRESSION_GROUP_MEMBERS = {expression_groups_js};
  var STATE_LABELS = {{ idle: "待机中", listening: "聆听中…", thinking: "思考中…", speaking: "播报中", error: "出错了" }};
  var bgCfg = {bg_init_js};
  var hasCustomBg = false;
  var ttsActive = false;
  var lastStatePoolIdx = {{}};
  var statePoolRotateTimer = null;
  var STATE_POOL_ROTATE_MS = 6500;

  var wrap = document.getElementById("petWrap");
  var stage = document.getElementById("petStage");
  var actor = document.getElementById("petActor");
  var videoA = document.getElementById("petVideo");
  var videoB = document.getElementById("petVideoB");
  var videos = [videoA, videoB].filter(Boolean);
  var statusText = document.getElementById("petStatusText");

  var curOrbState = "idle";
  var curThinkStage = "";
  var activeIdx = 0;
  var hasFirstFrame = false;
  var activeClipFile = "";
  var activeClipLoop = true;
  var desiredClipFile = "";
  var desiredClipLoop = true;
  var swapToken = 0;
  var pendingSwap = false;
  var pendingVid = null;
  var cancelPendingWait = null;
  var retireTimer = null;
  var oneShotPlaying = false;
  var oneShotTimer = null;
  var lastClickIdx = -1;
  var lastDoubleClickIdx = -1;
  var lastBoredomIdx = -1;
  var lastPetAnimSeq = 0;
  var boredomTimer = null;
  var lastInteractAt = Date.now();
  var lastSeq = 0;

  function getActiveVideo() {{
    return videos[activeIdx] || videos[0] || null;
  }}

  videos.forEach(function (vid) {{
    vid.muted = true;
    vid.volume = 0;
    vid.controls = false;
    vid.setAttribute("playsinline", "");
    vid.setAttribute("webkit-playsinline", "");
  }});

  function setFallback(on) {{
    if (!wrap) return;
    wrap.classList.toggle("is-fallback", !!on);
    wrap.setAttribute("data-pet-fallback", on ? "true" : "false");
  }}

  function triggerSquash() {{
    if (!actor) return;
    actor.classList.remove("is-squashing");
    void actor.offsetWidth;
    actor.classList.add("is-squashing");
  }}

  /* Each aora expression id maps to a distinct default-role clip (full pack, not 12-clip collapse). */
  var EXPRESSION_CLIPS = {expression_clips_js};
  var curExpression = "";
  var curExpressionExplicit = "";
  var lastGroupClip = "";
  var exprClipRotateTimer = null;
  var EXPR_CLIP_ROTATE_MS = 8500;

  function expressionGroupId(expr) {{
    var ex = String(expr || "").toLowerCase();
    if (!ex) return "";
    for (var gid in EXPRESSION_GROUP_MEMBERS) {{
      if (!Object.prototype.hasOwnProperty.call(EXPRESSION_GROUP_MEMBERS, gid)) continue;
      var members = EXPRESSION_GROUP_MEMBERS[gid];
      for (var i = 0; i < members.length; i++) {{
        if (members[i] === ex) return gid;
      }}
    }}
    return "";
  }}

  function clipForExpressionId(expr) {{
    var ex = String(expr || "").toLowerCase();
    if (ex && EXPRESSION_CLIPS[ex]) return EXPRESSION_CLIPS[ex];
    if (ex === "idle") return STATE_CLIPS.idle;
    return "";
  }}

  function poolForState(orbState, thinkingStage) {{
    var st = String(orbState || "idle").toLowerCase();
    var tg = String(thinkingStage || "").toLowerCase();
    if (st === "thinking" && tg === "synthesizing" && STATE_CLIP_POOLS.synthesizing) {{
      return STATE_CLIP_POOLS.synthesizing;
    }}
    return STATE_CLIP_POOLS[st] || STATE_CLIP_POOLS.idle || [];
  }}

  function pickFromStatePool(orbState, thinkingStage, advance) {{
    var pool = poolForState(orbState, thinkingStage);
    if (!pool || !pool.length) return STATE_CLIPS[orbState] || STATE_CLIPS.idle;
    var key = String(orbState || "idle").toLowerCase();
    if (String(thinkingStage || "").toLowerCase() === "synthesizing" && key === "thinking") key = "synthesizing";
    var idx = typeof lastStatePoolIdx[key] === "number" ? lastStatePoolIdx[key] : -1;
    if (advance || idx < 0) {{
      idx = (idx + 1) % pool.length;
      lastStatePoolIdx[key] = idx;
    }} else if (idx >= pool.length) {{
      idx = 0;
      lastStatePoolIdx[key] = 0;
    }}
    return pool[idx];
  }}

  function distinctClipsForGroup(groupId) {{
    var ids = EXPRESSION_GROUP_MEMBERS[groupId] || [];
    var seen = {{}}, out = [];
    for (var i = 0; i < ids.length; i++) {{
      var clip = clipForExpressionId(ids[i]);
      if (clip && !seen[clip]) {{ seen[clip] = 1; out.push(clip); }}
    }}
    return out;
  }}

  function pickRandomDistinctGroupClip(groupId) {{
    var clips = distinctClipsForGroup(groupId);
    if (!clips.length) return "";
    var idx = Math.floor(Math.random() * clips.length);
    if (clips.length > 1 && clips[idx] === lastGroupClip) idx = (idx + 1) % clips.length;
    lastGroupClip = clips[idx];
    return clips[idx];
  }}

  function restartStatePoolRotateTimer() {{
    if (statePoolRotateTimer && typeof clearInterval === "function") clearInterval(statePoolRotateTimer);
    statePoolRotateTimer = null;
    if (typeof setInterval !== "function") return;
    statePoolRotateTimer = setInterval(function () {{
      // Auto host expression must NOT block standby/state pools; only explicit wins.
      if (oneShotPlaying || curExpressionExplicit) return;
      var pool = poolForState(curOrbState, curThinkStage);
      if (!pool || pool.length < 2) return;
      var clip = pickFromStatePool(curOrbState, curThinkStage, true);
      if (clip) playClip(clip, {{ loop: true, force: true }});
    }}, STATE_POOL_ROTATE_MS);
  }}

  function restartClipRotateTimer() {{
    if (exprClipRotateTimer && typeof clearInterval === "function") clearInterval(exprClipRotateTimer);
    exprClipRotateTimer = null;
    // Non-explicit resting rotation is owned by STATE_CLIP_POOLS, not host auto-expression.
    restartStatePoolRotateTimer();
  }}

  function pickClipForState(orbState, thinkingStage, expression, expressionExplicit) {{
    var explicit = String(expressionExplicit || "").toLowerCase();
    if (explicit) {{
      var c = clipForExpressionId(explicit);
      if (c) return c;
    }}
    // Ignore automatic snapshot.expression — otherwise idle never reaches the state pool.
    return pickFromStatePool(orbState, thinkingStage, false);
  }}

  function clipUrl(filename) {{
    return BASE + ASSETS_PREFIX + "/" + encodeURIComponent(filename);
  }}

  function clearPendingWait() {{
    if (cancelPendingWait) {{
      var fn = cancelPendingWait;
      cancelPendingWait = null;
      fn();
    }}
  }}

  function commitSwap(targetVid, targetIdx, filename, loop, token) {{
    if (token !== swapToken || !targetVid) return;
    var prevVid = hasFirstFrame ? getActiveVideo() : null;
    if (retireTimer) {{
      clearTimeout(retireTimer);
      retireTimer = null;
    }}
    if (prevVid && prevVid !== targetVid) {{
      prevVid.classList.remove("is-active", "is-ready", "is-loading");
      prevVid.classList.add("is-prev");
    }}
    targetVid.classList.remove("is-loading", "is-prev");
    targetVid.classList.add("is-active", "is-ready");
    activeIdx = targetIdx;
    activeClipFile = filename;
    activeClipLoop = loop;
    pendingSwap = false;
    pendingVid = null;
    if (!hasFirstFrame) {{
      hasFirstFrame = true;
      if (actor) actor.classList.add("is-ready");
    }}
    setFallback(false);
    if (prevVid && prevVid !== targetVid) {{
      var retired = prevVid;
      retireTimer = setTimeout(function () {{
        retireTimer = null;
        if (retired !== getActiveVideo()) {{
          retired.classList.remove("is-prev", "is-active", "is-ready");
          try {{ retired.pause(); }} catch (_) {{}}
        }}
      }}, 120);
    }}
  }}

  function waitAndCommit(targetVid, targetIdx, filename, loop, token, isColdStart) {{
    var settled = false;
    var frameScheduled = false;
    var fallbackTimer = null;

    function cleanup() {{
      if (fallbackTimer) {{
        clearTimeout(fallbackTimer);
        fallbackTimer = null;
      }}
      targetVid.removeEventListener("playing", onPlaying);
      targetVid.removeEventListener("canplay", onCanPlay);
      targetVid.removeEventListener("loadeddata", onCanPlay);
    }}

    function commitNow() {{
      if (settled) return;
      settled = true;
      cleanup();
      if (token !== swapToken) return;
      commitSwap(targetVid, targetIdx, filename, loop, token);
    }}

    function scheduleFrameCommit() {{
      if (settled || frameScheduled || token !== swapToken) {{
        if (token !== swapToken) cleanup();
        return;
      }}
      frameScheduled = true;
      if (typeof targetVid.requestVideoFrameCallback === "function") {{
        var vfcDone = false;
        var vfcGuard = setTimeout(function () {{
          if (!vfcDone) {{
            vfcDone = true;
            commitNow();
          }}
        }}, 80);
        try {{
          targetVid.requestVideoFrameCallback(function () {{
            if (!vfcDone) {{
              vfcDone = true;
              clearTimeout(vfcGuard);
              commitNow();
            }}
          }});
          return;
        }} catch (_) {{
          clearTimeout(vfcGuard);
        }}
      }}
      requestAnimationFrame(function () {{
        requestAnimationFrame(commitNow);
      }});
    }}

    function onPlaying() {{
      if (token !== swapToken) {{ cleanup(); return; }}
      if (targetVid.readyState >= 2) scheduleFrameCommit();
    }}

    function onCanPlay() {{
      if (token !== swapToken) {{ cleanup(); return; }}
      if (targetVid.readyState >= 2) {{
        if (!targetVid.paused) {{
          scheduleFrameCommit();
        }} else if (!fallbackTimer) {{
          fallbackTimer = setTimeout(function () {{
            fallbackTimer = null;
            if (token === swapToken && targetVid.readyState >= 2) commitNow();
          }}, isColdStart ? 180 : 120);
        }}
      }}
    }}

    targetVid.addEventListener("playing", onPlaying);
    targetVid.addEventListener("canplay", onCanPlay);
    targetVid.addEventListener("loadeddata", onCanPlay);

    cancelPendingWait = function () {{
      settled = true;
      cleanup();
    }};

    var p = targetVid.play();
    if (p && typeof p.then === "function") {{
      p.then(function () {{
        if (token === swapToken && targetVid.readyState >= 2) scheduleFrameCommit();
      }}).catch(function () {{
        if (token === swapToken && targetVid.readyState >= 2) commitNow();
      }});
    }}
    if (!targetVid.paused && targetVid.readyState >= 2) {{
      scheduleFrameCommit();
    }}
  }}

  function playClip(filename, opts) {{
    if (!videos.length || !filename) return;
    opts = opts || {{}};
    var loop = opts.loop !== false;
    var force = !!opts.force;
    if (!force && desiredClipFile === filename && desiredClipLoop === loop) return;

    desiredClipFile = filename;
    desiredClipLoop = loop;
    var src = clipUrl(filename);
    var activeVid = getActiveVideo();

    if (hasFirstFrame && !pendingSwap && activeVid && activeClipFile === filename) {{
      activeVid.muted = true;
      activeVid.volume = 0;
      activeVid.loop = loop;
      activeClipLoop = loop;
      if (!loop || activeVid.ended || force) {{
        try {{ activeVid.currentTime = 0; }} catch (_) {{}}
      }}
      var pSame = activeVid.play();
      if (pSame && typeof pSame.catch === "function") pSame.catch(function () {{}});
      return;
    }}

    clearPendingWait();
    if (retireTimer) {{
      clearTimeout(retireTimer);
      retireTimer = null;
    }}

    var targetIdx = (hasFirstFrame && videos.length > 1) ? (1 - activeIdx) : activeIdx;
    var targetVid = videos[targetIdx];
    var token = ++swapToken;
    pendingSwap = true;
    pendingVid = targetVid;

    targetVid.muted = true;
    targetVid.volume = 0;
    targetVid.loop = loop;
    targetVid.classList.remove("is-prev", "is-active", "is-ready");
    targetVid.classList.add("is-loading");

    var canReuseBuffered = targetVid.getAttribute("data-src") === src && targetVid.readyState >= 2;
    if (canReuseBuffered) {{
      if (!loop || targetVid.ended) {{
        try {{ targetVid.currentTime = 0; }} catch (_) {{}}
      }}
    }} else {{
      targetVid.setAttribute("data-src", src);
      targetVid.src = src;
    }}

    waitAndCommit(targetVid, targetIdx, filename, loop, token, !hasFirstFrame);
  }}

  function finishOneShot() {{
    if (oneShotTimer) {{
      clearTimeout(oneShotTimer);
      oneShotTimer = null;
    }}
    if (!oneShotPlaying) return;
    oneShotPlaying = false;
    playClip(pickClipForState(curOrbState, curThinkStage, curExpression, curExpressionExplicit), {{ loop: true }});
  }}

  videos.forEach(function (vid) {{
    vid.addEventListener("ended", function () {{
      if (vid !== getActiveVideo()) return;
      if (pendingSwap) return;
      finishOneShot();
    }});
    vid.addEventListener("error", function () {{
      if (!hasFirstFrame) {{
        pendingSwap = false;
        pendingVid = null;
        setFallback(true);
        return;
      }}
      if (vid === pendingVid && pendingSwap) {{
        clearPendingWait();
        pendingSwap = false;
        pendingVid = null;
        desiredClipFile = activeClipFile;
        desiredClipLoop = activeClipLoop;
        vid.classList.remove("is-loading", "is-prev", "is-active", "is-ready");
        var curVid = getActiveVideo();
        if (oneShotPlaying && curVid && curVid.ended) finishOneShot();
        return;
      }}
      if (vid === getActiveVideo() && vid.readyState === 0) setFallback(true);
    }});
  }});

  function syncWrapClasses() {{
    if (!wrap) return;
    var fb = wrap.classList.contains("is-fallback");
    wrap.className = "pet-wrap st-" + curOrbState + (fb ? " is-fallback" : "") + (hasCustomBg ? " has-custom-bg" : "");
    wrap.setAttribute("data-orb-state", curOrbState);
  }}

  function applyBackground(pb) {{
    if (!wrap || !pb || typeof pb !== "object") return;
    var t = String(pb.desktop_bg_type || bgCfg.desktop_bg_type || "solid").toLowerCase();
    var c = String(pb.desktop_bg_color || bgCfg.desktop_bg_color || "#000000");
    var g = String(pb.desktop_bg_gradient || bgCfg.desktop_bg_gradient || "");
    var img = String(pb.desktop_bg_image_url != null ? pb.desktop_bg_image_url : (bgCfg.desktop_bg_image_url || ""));
    bgCfg = {{ desktop_bg_type: t, desktop_bg_color: c, desktop_bg_gradient: g, desktop_bg_image_url: img }};
    if (t === "gradient" && g) {{
      wrap.style.background = g;
      hasCustomBg = true;
    }} else if (t === "image" && img) {{
      var u = img.indexOf("/static/") === 0 ? (BASE + img) : img;
      wrap.style.background = c + ' url("' + u + '") center center / cover no-repeat';
      hasCustomBg = true;
    }} else if (c.toLowerCase() !== "#000000" && c.toLowerCase() !== "#000") {{
      wrap.style.background = c;
      hasCustomBg = true;
    }} else {{
      wrap.style.background = "";
      hasCustomBg = false;
    }}
    syncWrapClasses();
  }}

  function isProcessing() {{
    return curOrbState === "listening" || curOrbState === "thinking" || curOrbState === "speaking" || !!ttsActive;
  }}

  function stopTurn(reason) {{
    return fetch(BASE + "/api/orb/stop", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ reason: reason || "double_tap", push_phonebox: true, stop_speaker: true }})
    }}).then(function (r) {{ return r && r.ok ? r.json() : null; }}).then(function (d) {{
      if (d && d.orb) applyOrbSnap(d.orb);
      return d;
    }}).catch(function () {{ return null; }});
  }}

  function applyOrbSnap(s) {{
    if (!s || typeof s !== "object") return;
    var seq = Number(s.state_seq) || 0;
    if (seq > 0 && lastSeq > 0 && seq < lastSeq && (lastSeq - seq) < 50) return;
    if (seq > 0) lastSeq = seq;
    if (s.phonebox && typeof s.phonebox === "object") {{
      if (s.phonebox.home_page) HOME = String(s.phonebox.home_page);
      applyBackground(s.phonebox);
    }}

    var st = String(s.orb_state || "idle").toLowerCase();
    var tg = String(s.thinking_stage || "").toLowerCase();
    curExpressionExplicit = String(s.expression_explicit || "").toLowerCase();
    curExpression = String(s.expression || "").toLowerCase();
    curOrbState = st;
    curThinkStage = tg;
    ttsActive = !!s.tts_active;

    syncWrapClasses();
    if (statusText) {{
      var lbl = STATE_LABELS[st] || st;
      if (st === "thinking" && tg === "synthesizing") lbl = "合成语音…";
      statusText.textContent = lbl;
    }}
    var petAnim = (s.pet_anim && typeof s.pet_anim === "object") ? s.pet_anim : null;
    var petSeq = petAnim ? (Number(petAnim.seq) || 0) : 0;
    var petClip = petAnim ? String(petAnim.clip || "") : "";
    if (petSeq > 0 && petSeq !== lastPetAnimSeq && petClip) {{
      lastPetAnimSeq = petSeq;
      markInteracted();
      triggerSquash();
      playNamedOneShot(petClip);
    }} else if (!oneShotPlaying) {{
      playClip(pickClipForState(st, tg, curExpression, curExpressionExplicit), {{ loop: true, force: !!curExpressionExplicit }});
    }}
    restartClipRotateTimer();
  }}

  function toClipFile(name) {{
    var n = String(name || "").replace(/^\\s+|\\s+$/g, "");
    if (!n) return "";
    return n.indexOf(".webm", n.length - 5) >= 0 ? n : (n + ".webm");
  }}

  function markInteracted() {{
    lastInteractAt = Date.now();
    scheduleBoredom();
  }}

  function playOneShotFromPool(pool, kind) {{
    if (!pool || !pool.length) return false;
    var idx = Math.floor(Math.random() * pool.length);
    var lastIdx = kind === "double" ? lastDoubleClickIdx : (kind === "boredom" ? lastBoredomIdx : lastClickIdx);
    if (pool.length > 1 && idx === lastIdx) idx = (idx + 1) % pool.length;
    if (kind === "double") lastDoubleClickIdx = idx;
    else if (kind === "boredom") lastBoredomIdx = idx;
    else lastClickIdx = idx;
    var clip = pool[idx];
    if (!clip) return false;
    oneShotPlaying = true;
    if (oneShotTimer) clearTimeout(oneShotTimer);
    oneShotTimer = setTimeout(finishOneShot, 12000);
    playClip(clip, {{ loop: false, force: true }});
    return true;
  }}

  function playNamedOneShot(clipName) {{
    var clip = toClipFile(clipName);
    if (!clip) return false;
    oneShotPlaying = true;
    if (oneShotTimer) clearTimeout(oneShotTimer);
    oneShotTimer = setTimeout(finishOneShot, 16000);
    playClip(clip, {{ loop: false, force: true }});
    return true;
  }}

  function handlePoke() {{
    markInteracted();
    triggerSquash();
    playOneShotFromPool(CLICK_CLIPS, "click");
    feedback.tap(false, "click");
  }}

  function handleDoublePoke() {{
    markInteracted();
    triggerSquash();
    var hasDoubleClip = playOneShotFromPool(DOUBLE_CLICK_CLIPS, "double");
    if (!hasDoubleClip) playOneShotFromPool(CLICK_CLIPS, "click");
    feedback.tap(true, hasDoubleClip ? "double_click" : "click");
  }}

  function scheduleBoredom() {{
    if (boredomTimer) clearTimeout(boredomTimer);
    boredomTimer = setTimeout(function () {{
      boredomTimer = null;
      if (isProcessing() || curOrbState !== "idle" || oneShotPlaying) {{
        scheduleBoredom();
        return;
      }}
      if ((Date.now() - lastInteractAt) < (BOREDOM_MS - 500)) {{
        scheduleBoredom();
        return;
      }}
      if (playOneShotFromPool(BOREDOM_CLIPS, "boredom")) {{
        feedback.showLine("boredom");
        markInteracted();
      }}
      scheduleBoredom();
    }}, BOREDOM_MS);
  }}

  var feedback = window.Lx04PetFeedback.create(stage, document.getElementById("petBubble"), function () {{
    return curOrbState === "idle" && !isProcessing();
  }});
  feedback.setLines({lines_js});
  if (stage) {{
    var _lastTapAt = 0, _tapTimer = null;
    stage.addEventListener("click", function () {{
      var now = Date.now();
      if (_lastTapAt > 0 && (now - _lastTapAt) <= 320) {{
        _lastTapAt = 0;
        clearTimeout(_tapTimer);
        if (isProcessing()) stopTurn("double_tap");
        else handleDoublePoke();
        return;
      }}
      _lastTapAt = now;
      clearTimeout(_tapTimer);
      _tapTimer = setTimeout(function () {{ _lastTapAt = 0; handlePoke(); }}, 320);
    }});
    stage.addEventListener("keydown", function (ev) {{
      if (ev.key === "Enter" || ev.key === " ") {{
        ev.preventDefault();
        handlePoke();
      }} else if (ev.key === "Escape" && isProcessing()) {{
        stopTurn("escape_key");
      }}
    }});
  }}

  function pollOrb() {{
    fetch(BASE + "/api/orb")
      .then(function (r) {{ return r.ok ? r.json() : null; }})
      .then(applyOrbSnap)
      .catch(function () {{}});
  }}

  window.Lx04DshPetWidget = {{
    pluginId: "dsh-pet",
    applyOrbSnap: applyOrbSnap,
    pickClipForState: pickClipForState,
    handlePoke: handlePoke,
    handleDoublePoke: handleDoublePoke,
    stopTurn: stopTurn,
    stateClips: STATE_CLIPS,
    stateClipPools: STATE_CLIP_POOLS,
    expressionClips: EXPRESSION_CLIPS,
    clickClips: CLICK_CLIPS,
    doubleClickClips: DOUBLE_CLICK_CLIPS,
    boredomClips: BOREDOM_CLIPS
  }};

  applyBackground(bgCfg);

  if (window.phonebox && typeof window.phonebox.on === "function") {{
    window.phonebox.on("push", function (p) {{ if (p && p.laoai) applyOrbSnap(p.laoai); }});
  }}

  fetch(CATALOG_URL).then(function (r) {{ return r && r.ok ? r.json() : null; }}).then(function (cat) {{
    if (!cat || !cat.triggers) return;
    function mapPool(arr, fallback) {{
      var out = [], seen = {{}}, src = Array.isArray(arr) ? arr : [];
      for (var i = 0; i < src.length; i++) {{
        var f = toClipFile(src[i]);
        if (!f || seen[f]) continue;
        seen[f] = true;
        out.push(f);
      }}
      return out.length ? out : (fallback || []);
    }}
    CLICK_CLIPS = mapPool(cat.triggers.click, CLICK_CLIPS);
    DOUBLE_CLICK_CLIPS = mapPool(cat.triggers.double_click, DOUBLE_CLICK_CLIPS);
    BOREDOM_CLIPS = mapPool(cat.triggers.boredom, BOREDOM_CLIPS);
  }}).catch(function () {{}});

  playClip(pickClipForState(curOrbState, curThinkStage, curExpression, curExpressionExplicit), {{ loop: true, force: true }});
  restartClipRotateTimer();
  scheduleBoredom();
  pollOrb();
  setInterval(pollOrb, 450);
}})();
</script>"""



_OVERLAY_ACTIONS_HTML = (
    '<div class="pet-actions" id="petActions">'
    '<button class="cap-stop" id="cstop" type="button" hidden aria-hidden="true">停止</button>'
    '<button class="cap-home" id="chome" type="button">待机</button>'
    '</div>'
)

_OVERLAY_CSS = """<style>
  /* Unified single-widget desktop-pet page: caption dock overlaid at the bottom (same as laoai-orb),
     "待机"/"停止" pills at the top-right.  Removes the PhoneBox 6px grid gap (white line) that appeared
     between the separate pet (h=5) and caption (h=1) widgets. */
  .pet-actions { position: absolute; top: 8px; right: 14px; z-index: 20; display: inline-flex; align-items: center; gap: 6px; }
  .pet-actions .cap-stop { padding: 2px 10px; line-height: 1.35; }
  .pet-actions .cap-home { padding: 2px 10px; line-height: 1.35; }
  .pet-wrap > .cap-wrap { position: absolute; left: 22px; right: 22px; bottom: 6px; z-index: 6; width: auto; height: auto; max-height: 64px; padding: 2px 6px 0; background: linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(0,0,0,.65) 45%, rgba(0,0,0,.88) 100%); border-radius: 8px 8px 0 0; }
  .pet-wrap.has-custom-bg > .cap-wrap { background: linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(7,11,20,.78) 38%, rgba(7,11,20,.92) 100%); }
  .pet-wrap > .cap-wrap .cap-top { display: none; }
  .cap-q { padding: 0 8px; }
</style>"""


def embed_caption_overlay_into_pet_widget(pet_html: str, caption_html: str) -> str:
    """Merge the companion caption widget into the pet widget as a bottom overlay dock.

    The result is one self-contained Custom HTML document: pet stage + status pill + top-right
    待机/停止 buttons + bottom caption dock, matching the single-widget laoai-orb layout.
    """
    style_start = caption_html.find("<style>")
    style_end = caption_html.find("</style>")
    if style_start < 0 or style_end < 0:
        return pet_html
    cap_style = caption_html[style_start:style_end + len("</style>")]
    # Drop the caption widget's own page-level resets that would fight the pet page.
    cap_style = cap_style.replace(
        'html, body { width: 100%; height: 100%; background: #000; color: #f4f6fb; overflow: hidden; font-family: "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", system-ui, sans-serif; -webkit-tap-highlight-color: transparent; user-select: none; }',
        "",
    )
    cap_style = cap_style.replace("  * { box-sizing: border-box; margin: 0; padding: 0; }\n", "")
    rest = caption_html[style_end + len("</style>"):]
    body_start = rest.find('<div class="cap-wrap')
    script_start = rest.find("<script>")
    if body_start < 0 or script_start < 0:
        return pet_html
    cap_body = rest[body_start:script_start]
    cap_script = rest[script_start:]
    # Move the 待机 / 停止 buttons out of the bottom strip into a top-right actions group.
    btn_stop = '<button class="cap-stop" id="cstop" type="button" hidden aria-hidden="true">停止</button>'
    btn_home = '<button class="cap-home" id="chome" type="button">待机</button>'
    cap_body = cap_body.replace(btn_stop, "").replace(btn_home, "")

    pet_style_end = pet_html.find("</style>")
    if pet_style_end < 0:
        return pet_html
    insert_at = pet_style_end + len("</style>")
    merged = pet_html[:insert_at] + "\n" + cap_style + "\n" + _OVERLAY_CSS + pet_html[insert_at:]

    badge_marker = '<div class="pet-badge" id="petBadge">'
    idx = merged.find(badge_marker)
    if idx < 0:
        return pet_html
    badge_close = merged.find("</div>", idx) + len("</div>")
    close_idx = merged.rfind("</div>", 0, merged.find("<script>", badge_close))  # closing </div> of .pet-wrap
    merged = merged[:close_idx] + "\n  " + _OVERLAY_ACTIONS_HTML + "\n  " + cap_body.strip() + merged[close_idx:]
    merged = merged.rstrip() + "\n" + cap_script.strip() + "\n"
    return merged

def build_custom_html_caption_widget_snippet(
    lx04_base_url: str,
    *,
    home_page: str = "home",
    idle_return_seconds: int = DEFAULT_ORB_IDLE_RETURN_SECONDS,
    background_config: dict[str, Any] | None = None,
) -> str:
    """Build a resizable PhoneBox Custom HTML caption + 5-band PCM spectrum + home-return widget.

    Paired with the dsh-pet stage widget in PhoneBox's 12x6 grid (movable/resizable by the user).
    Uses the same Markdown stripping, centered scrolling caption dock, and keep_orb/tts_active safe
    goHome() guards as laoai-orb.
    """
    base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
    base_js = json.dumps(base)
    home_js = json.dumps((home_page or "home").strip() or "home")
    idle_ms = (
        max(3000, int(idle_return_seconds) * 1000)
        if idle_return_seconds > 0
        else DEFAULT_ORB_IDLE_RETURN_SECONDS * 1000
    )
    bg_init_js = json.dumps(_normalize_desktop_background(background_config), ensure_ascii=False)
    return f"""<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: 100%; height: 100%; background: #000; color: #f4f6fb; overflow: hidden; font-family: "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", system-ui, sans-serif; -webkit-tap-highlight-color: transparent; user-select: none; }}
  .cap-wrap {{ position: relative; width: 100%; height: 100%; display: flex; flex-direction: column; align-items: center; justify-content: flex-start; padding: 2px 16px 4px; background: #000; --subtitle-text-color: #f8fafc; --subtitle-font-family: "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", system-ui, sans-serif; font-family: var(--subtitle-font-family); border: none; border-radius: 0; overflow: hidden; }}
  .cap-top {{ position: absolute; top: 2px; right: 10px; z-index: 6; display: flex; align-items: center; justify-content: flex-end; gap: 6px; pointer-events: none; }}
  .cap-pill {{ display: none; }}
  .cap-dot {{ width: 7px; height: 7px; border-radius: 50%; background: #94a3b8; }}
  .cap-wrap.st-listening .cap-dot {{ background: #34d399; }}
  .cap-wrap.st-thinking .cap-dot {{ background: #a78bfa; }}
  .cap-wrap.st-speaking .cap-dot {{ background: #38bdf8; }}
  .cap-wrap.st-error .cap-dot {{ background: #fb7185; }}
  .cap-top-right {{ display: flex; align-items: center; gap: 6px; }}
  .cap-wave {{ display: flex; align-items: center; height: 16px; gap: 2.5px; opacity: 0; transition: opacity .15s ease; pointer-events: none; }}
  .cap-wave.is-active {{ opacity: 1; }}
  .cwbar {{ display: block; width: 3.5px; height: 14px; border-radius: 999px; background: linear-gradient(180deg, #38bdf8, #4ade80); transform-origin: center center; transform: scaleY(0.18); }}
  .cap-stop {{ display: none; border: 1px solid rgba(251,113,133,.56); background: rgba(136,19,55,.72); color: #ffe4e6; border-radius: 999px; padding: 1px 8px; font-size: 10.5px; cursor: pointer; pointer-events: auto; }}
  .cap-stop.is-visible {{ display: inline-flex; align-items: center; }}
  .cap-home {{ border: 1px solid rgba(148,163,184,.24); background: rgba(15,23,42,.66); color: rgba(226,232,240,.86); border-radius: 999px; padding: 1px 8px; font-size: 10.5px; cursor: pointer; pointer-events: auto; }}
  .cap-q {{ flex: 0 0 auto; max-width: 100%; font-size: 12px; line-height: 1.35; text-align: center; color: var(--subtitle-text-color); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; padding: 0 56px; margin-bottom: 3px; max-height: 20px; opacity: 1; }}
  .cap-q.collapsed, .cap-q.is-collapsed, .cap-q[hidden] {{ opacity: 0; max-height: 0 !important; margin: 0 !important; padding: 0 !important; overflow: hidden; transition: opacity .28s ease, max-height .28s ease, margin .28s ease; }}
  .cap-think {{ display: none; width: 100%; flex: 1 1 auto; min-height: 0; flex-direction: column; align-items: center; }}
  .cap-wrap.st-thinking .cap-think {{ display: flex; }}
  .cap-wrap.st-thinking .cap-a-box {{ display: none; }}
  .cap-think-head {{ flex: 0 0 auto; width: 100%; display: flex; align-items: center; justify-content: center; font-size: 12px; line-height: 1.2; color: var(--subtitle-text-color); margin-bottom: 3px; }}
  .cap-tdot {{ display: inline-block; width: 6px; height: 6px; border-radius: 50%; background: #38bdf8; margin-right: 6px; animation: capDotPulse 1.1s ease-in-out infinite; }}
  .cap-tlabel {{ color: var(--subtitle-text-color); font-weight: 500; }}
  .cap-telapsed {{ margin-left: 8px; font-size: 11px; color: var(--subtitle-text-color); opacity: .72; font-variant-numeric: tabular-nums; }}
  .cap-tbar {{ flex: 0 0 auto; position: relative; width: 72%; max-width: 280px; height: 2.5px; border-radius: 999px; background: rgba(148,163,184,.2); overflow: hidden; margin-bottom: 3px; }}
  .cap-tfill {{ position: absolute; top: 0; left: 0; height: 100%; width: 36%; border-radius: 999px; background: linear-gradient(90deg, #a78bfa, #38bdf8, #34d399); animation: ctbar 1.5s ease-in-out infinite; transition: width .35s ease; }}
  .cap-tbar.stage-synth .cap-tfill {{ animation: none; width: 84%; left: 0; background: linear-gradient(90deg, #38bdf8, #34d399); }}
  .cap-tscroll {{ flex: 1 1 auto; min-height: 0; width: 100%; overflow-y: auto; overflow-x: hidden; -webkit-overflow-scrolling: touch; padding: 0 8px 2px; font-size: 11.5px; line-height: 1.35; text-align: center; color: var(--subtitle-text-color); white-space: pre-wrap; word-break: break-word; }}
  .cap-tscroll.has-stream {{ text-align: left; color: var(--subtitle-text-color); }}
  .cap-a-box {{ flex: 1 1 auto; min-height: 0; width: 100%; overflow-y: auto; overflow-x: hidden; -webkit-overflow-scrolling: touch; padding: 1px 10px 4px; text-align: center; scrollbar-width: thin; scrollbar-color: rgba(148,163,184,.28) transparent; }}
  .cap-a-box.is-scrollable {{ text-align: left; }}
  .cap-a {{ font-size: 14.5px; line-height: 1.38; color: var(--subtitle-text-color); white-space: pre-wrap; word-break: break-word; }}
  .cap-a-box::-webkit-scrollbar, .cap-tscroll::-webkit-scrollbar {{ width: 3px; }}
  .cap-a-box::-webkit-scrollbar-thumb, .cap-tscroll::-webkit-scrollbar-thumb {{ background: rgba(148,163,184,.28); border-radius: 999px; }}
  @media (max-height: 180px) {{
    .cap-wrap {{ padding: 2px 12px 3px; }}
    .cap-a {{ font-size: 13.5px; line-height: 1.36; }}
  }}
  @keyframes capDotPulse {{ 0%, 100% {{ opacity: .35; transform: scale(.85); }} 50% {{ opacity: 1; transform: scale(1.15); }} }}
  @keyframes ctbar {{ 0% {{ left: -36%; }} 100% {{ left: 100%; }} }}
</style>
<div class="cap-wrap st-idle" id="cw" data-orb-state="idle">
  <div class="cap-top">
    <span class="cap-pill"><span class="cap-dot"></span><span id="cstate">待机中</span><span id="celapsed" style="color:#94a3b8;font-weight:400;"></span></span>
    <div class="cap-top-right">
      <div class="cap-wave" id="cwave" data-wave-active="false" aria-hidden="true">
        <span class="cwbar"></span><span class="cwbar"></span><span class="cwbar"></span><span class="cwbar"></span><span class="cwbar"></span>
      </div>
      <button class="cap-stop" id="cstop" type="button" hidden aria-hidden="true">停止</button>
      <button class="cap-home" id="chome" type="button">待机</button>
    </div>
  </div>
  <div class="cap-q collapsed is-collapsed" id="cq" hidden></div>
  <div class="cap-think" id="cthink">
    <div class="cap-think-head"><span class="cap-tdot"></span><span class="cap-tlabel" id="ctlabel">思考中…</span><span class="cap-telapsed" id="ctelapsed"></span></div>
    <div class="cap-tbar" id="ctbar"><div class="cap-tfill"></div></div>
    <div class="cap-tscroll" id="ctscroll">已收到问题，正在等待助手回复…</div>
  </div>
  <div class="cap-a-box" id="cabox"><div class="cap-a" id="ca"></div></div>
</div>
<script>
(function () {{
  "use strict";
  var BASE = {base_js};
  var HOME = {home_js};
  var IDLE_MS = {idle_ms};
  var LABELS = {{ idle: "待机中", listening: "聆听中…", thinking: "思考中…", speaking: "播报中", error: "出错了" }};
  var bgCfg = {bg_init_js};
{_SUBTITLE_STYLE_JS}

  var cw = document.getElementById("cw"), cstate = document.getElementById("cstate"), celapsed = document.getElementById("celapsed");
  var cstop = document.getElementById("cstop");
  var cwave = document.getElementById("cwave"), bars = cwave ? cwave.querySelectorAll(".cwbar") : [];
  var cq = document.getElementById("cq"), ctlabel = document.getElementById("ctlabel"), ctelapsed = document.getElementById("ctelapsed");
  var ctbar = document.getElementById("ctbar"), ctscroll = document.getElementById("ctscroll");
  var cabox = document.getElementById("cabox"), ca = document.getElementById("ca");

  var lastAi = "", lastUser = "", lastThink = "", lastAudio = "", spec = null, specStart = 0, ttsDurMs = 0, lastTtsSeq = -1;
  var ttsActive = false, keepOrbActive = false, thinkStage = "", thinkDetail = "", thinkStartMs = 0;
  var lastSeq = 0, lastState = "idle", smoothed = [0, 0, 0, 0, 0];
  var questionTimer = null, returnTimer = null, userScrollUntil = 0, thinkScrollUntil = 0;
  var scrollStartAt = 0, scrollLastTick = 0, scrollPos = 0;

{_MD_TO_PLAIN_JS}

  function goHome() {{
    clearTimeout(returnTimer);
    returnTimer = null;
    try {{ if (window.phonebox && typeof window.phonebox.goto === "function") {{ window.phonebox.goto(HOME); return; }} }} catch (_) {{}}
    fetch(BASE + "/api/phonebox/goto", {{ method: "POST", headers: {{ "Content-Type": "application/json" }}, body: JSON.stringify({{ page: HOME, countdown: 0 }}) }}).catch(function () {{}});
  }}
  function scheduleAutoReturnHome(delayMs) {{
    clearTimeout(returnTimer);
    returnTimer = setTimeout(function () {{
      if (lastState !== "idle" || ttsActive || keepOrbActive) return;
      if (Date.now() < userScrollUntil) {{ scheduleAutoReturnHome(2500); return; }}
      goHome();
    }}, delayMs || Math.min(2500, IDLE_MS));
  }}
  function applyCapBackground(pb) {{
    if (!cw || !pb || typeof pb !== "object") return;
    var t = String(pb.desktop_bg_type || bgCfg.desktop_bg_type || "solid").toLowerCase();
    var c = String(pb.desktop_bg_color || bgCfg.desktop_bg_color || "#000000");
    var g = String(pb.desktop_bg_gradient || bgCfg.desktop_bg_gradient || "");
    bgCfg = {{ desktop_bg_type: t, desktop_bg_color: c, desktop_bg_gradient: g, desktop_bg_image_url: String(pb.desktop_bg_image_url || "") }};
    if (t === "gradient" && g) cw.style.background = g;
    else if (t === "image") cw.style.background = "linear-gradient(180deg, rgba(7,11,20,.82) 0%, rgba(7,11,20,.95) 100%)";
    else cw.style.background = c;
  }}

  function stopTurn(reason) {{
    clearTimeout(returnTimer);
    returnTimer = null;
    return fetch(BASE + "/api/orb/stop", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ reason: reason || "stop_btn", push_phonebox: true, stop_speaker: true }})
    }}).then(function (r) {{ return r && r.ok ? r.json() : null; }}).then(function (d) {{
      if (d && d.orb) applySnap(d.orb);
      return d;
    }}).catch(function () {{ return null; }});
  }}

  document.getElementById("chome").addEventListener("click", goHome);
  if (cstop) cstop.addEventListener("click", function () {{ stopTurn("stop_btn"); }});
  ["touchstart", "wheel", "pointerdown"].forEach(function (ev) {{
    cabox.addEventListener(ev, function () {{ userScrollUntil = Date.now() + 8000; scrollLastTick = 0; }}, {{ passive: true }});
    ctscroll.addEventListener(ev, function () {{ thinkScrollUntil = Date.now() + 8000; }}, {{ passive: true }});
  }});

  function setBars(vals, active) {{
    if (cwave) {{
      cwave.className = "cap-wave" + (active ? " is-active" : "");
      cwave.setAttribute("data-wave-active", active ? "true" : "false");
    }}
    for (var i = 0; i < 5; i++) {{
      var v = Math.max(0, Math.min(1, Number(vals[i]) || 0));
      if (bars[i]) bars[i].style.transform = "scaleY(" + (0.18 + 0.82 * v).toFixed(3) + ")";
    }}
  }}

  function resetBars() {{
    smoothed = [0, 0, 0, 0, 0];
    setBars(smoothed, false);
  }}

  function loadSpectrum(url, startedMs, ttsSeq) {{
    if (!url) return;
    specStart = startedMs || Date.now();
    if (url === lastAudio && spec && ttsSeq === lastTtsSeq) return;
    lastAudio = url;
    lastTtsSeq = ttsSeq;
    spec = null;
    fetch(BASE + url).then(function (r) {{ return r.ok ? r.json() : null; }}).then(function (d) {{
      if (d && d.frames && lastAudio === url) {{
        spec = d;
        if (d.duration_ms && !ttsDurMs) ttsDurMs = d.duration_ms;
      }}
    }}).catch(function () {{}});
  }}

  function updateScrollableClass() {{
    if (!cabox) return;
    var overflow = cabox.scrollHeight > cabox.clientHeight + 3;
    cabox.classList.toggle("is-scrollable", overflow);
  }}

  function renderThinkingProgress(nowMs) {{
    if (lastState !== "thinking") return;
    var sec = thinkStartMs > 0 ? Math.max(0, Math.floor((nowMs - thinkStartMs) / 1000)) : 0;
    var secText = sec > 0 ? (sec + "s") : "";
    if (ctelapsed) ctelapsed.textContent = secText;
    if (celapsed) celapsed.textContent = sec > 0 ? (" " + secText) : "";
    var isSynth = thinkStage === "synthesizing";
    if (ctbar) ctbar.classList.toggle("stage-synth", isSynth);
    var lbl = thinkDetail || "思考中…";
    if (isSynth) {{
      lbl = thinkDetail || "已收到回复，正在合成语音…";
    }} else if (!lastThink) {{
      if (sec >= 12) lbl = "回复较长，请稍候…";
      else if (sec >= 5) lbl = "模型深度思考中…";
      else lbl = thinkDetail || "思考中…";
    }}
    if (ctlabel) ctlabel.textContent = lbl;
    if (cstate) cstate.textContent = lbl;
    if (!lastThink && ctscroll) {{
      ctscroll.classList.remove("has-stream");
      ctscroll.textContent = isSynth
        ? "文本已就绪，正在生成自然语音播报…"
        : (sec >= 10 ? "对话耗时稍长，正在整理完整回答…" : "已收到问题，正在等待助手思考回复…");
    }}
  }}

  function tick() {{
    var nowMs = Date.now();
    if (lastState === "speaking" && spec && spec.frames && spec.frames.length) {{
      var idx = Math.floor((nowMs - specStart) / (spec.frame_ms || 50));
      if (idx >= 0 && idx < spec.frames.length) {{
        var row = spec.frames[idx], maxV = 0;
        for (var i = 0; i < 5; i++) {{
          var tv = Number(row[i]) || 0;
          var nv = smoothed[i] + (tv - smoothed[i]) * (tv > smoothed[i] ? 0.55 : 0.26);
          if (nv < 0.005) nv = 0;
          smoothed[i] = nv;
          if (nv > maxV) maxV = nv;
        }}
        setBars(smoothed, maxV > 0.01);
      }} else {{
        resetBars();
      }}
    }} else if (cwave && cwave.getAttribute("data-wave-active") === "true") {{
      resetBars();
    }}

    if (lastState === "thinking") {{
      renderThinkingProgress(nowMs);
      if (ctscroll && lastThink && nowMs >= thinkScrollUntil) {{
        var tMax = ctscroll.scrollHeight - ctscroll.clientHeight;
        if (tMax > 2 && ctscroll.scrollTop < tMax) {{
          ctscroll.scrollTop = Math.min(tMax, ctscroll.scrollTop + 0.65);
        }}
      }}
    }} else {{
      if (celapsed && celapsed.textContent) celapsed.textContent = "";
      if (ctelapsed && ctelapsed.textContent) ctelapsed.textContent = "";
      if (cabox && lastAi && nowMs >= scrollStartAt && nowMs >= userScrollUntil) {{
        var maxScroll = cabox.scrollHeight - cabox.clientHeight;
        if (maxScroll > 3) {{
          cabox.classList.add("is-scrollable");
          if (scrollLastTick <= 0) {{
            scrollPos = cabox.scrollTop;
          }} else if (cabox.scrollTop < maxScroll) {{
            var dt = Math.min(0.1, (nowMs - scrollLastTick) / 1000);
            var speed = 28;
            if (ttsDurMs > 2500) {{
              speed = Math.max(18, Math.min(68, maxScroll / Math.max(2.0, (ttsDurMs - 1400) / 1000)));
            }}
            scrollPos = Math.min(maxScroll, scrollPos + speed * dt);
            cabox.scrollTop = scrollPos;
          }}
          scrollLastTick = nowMs;
        }} else {{
          cabox.classList.remove("is-scrollable");
        }}
      }}
    }}
    requestAnimationFrame(tick);
  }}
  requestAnimationFrame(tick);

  function applySnap(s) {{
    if (!s || typeof s !== "object") return;
    var seq = Number(s.state_seq) || 0;
    if (seq > 0 && lastSeq > 0 && seq < lastSeq && (lastSeq - seq) < 50) return;
    if (seq > 0) lastSeq = seq;

    var st = s.orb_state || "idle";
    var prev = lastState;
    lastState = st;
    ttsActive = !!s.tts_active;
    keepOrbActive = !!s.keep_orb;
    if (s.phonebox && typeof s.phonebox === "object") {{
      if (s.phonebox.home_page) HOME = String(s.phonebox.home_page);
      applyCapBackground(s.phonebox);
    }}
    applySubtitleStyle(cw, s.display, s.phonebox || bgCfg);
    cw.className = "cap-wrap st-" + st;
    cw.setAttribute("data-orb-state", st);
    if (cstop) {{
      var showStop = (st === "listening" || st === "thinking" || st === "speaking" || ttsActive);
      cstop.classList.toggle("is-visible", showStop);
      if (showStop) cstop.removeAttribute("hidden");
      else cstop.setAttribute("hidden", "");
    }}

    if (st === "listening" || st === "thinking" || st === "speaking" || ttsActive || keepOrbActive) {{
      clearTimeout(returnTimer);
      returnTimer = null;
    }}

    var u = mdToPlain(s.caption_user || s.user_text || "");
    var ai = st === "thinking" ? "" : mdToPlain(s.caption_ai || s.subtitle || "");
    var userChanged = u !== lastUser;
    var aiChanged = ai !== lastAi;
    if (!u) {{
      cq.textContent = "";
      cq.setAttribute("hidden", "");
      cq.classList.add("collapsed", "is-collapsed");
    }} else {{
      cq.textContent = u;
      cq.removeAttribute("hidden");
      if (st === "listening" || st === "thinking" || !ai || userChanged) {{
        clearTimeout(questionTimer);
        cq.classList.remove("collapsed", "is-collapsed");
      }}
    }}
    lastUser = u;

    if (st === "thinking") {{
      thinkStage = (s.thinking_stage || "waiting_agent").trim();
      thinkDetail = mdToPlain(s.thinking_detail || "");
      var ts = Number(s.thinking_started_at_ms) || 0;
      if (ts > 0) thinkStartMs = ts;
      else if (prev !== "thinking" || thinkStartMs <= 0) thinkStartMs = Date.now();
      var th = mdToPlain(s.thinking_text || "");
      if (th !== lastThink) {{
        lastThink = th;
        if (th && ctscroll) {{
          ctscroll.classList.add("has-stream");
          ctscroll.textContent = th;
          if (Date.now() > thinkScrollUntil) {{
            ctscroll.scrollTop = Math.max(0, ctscroll.scrollHeight - ctscroll.clientHeight);
          }}
        }}
      }}
      renderThinkingProgress(Date.now());
    }} else {{
      if (cstate) cstate.textContent = LABELS[st] || st;
      lastThink = "";
      thinkStage = "";
      thinkDetail = "";
      thinkStartMs = 0;
      if (aiChanged) {{
        lastAi = ai;
        ttsDurMs = 0;
        ca.textContent = ai;
        scrollPos = 0;
        cabox.scrollTop = 0;
        scrollStartAt = Date.now() + 1200;
        scrollLastTick = 0;
      }}
      if (aiChanged || userChanged) {{
        clearTimeout(questionTimer);
        if (ai && u && (st === "speaking" || st === "idle")) {{
          questionTimer = setTimeout(function () {{
            if (cq && lastAi) {{
              cq.classList.add("collapsed", "is-collapsed");
              updateScrollableClass();
            }}
          }}, 2200);
        }}
      }}
      updateScrollableClass();
    }}

    if (st === "speaking") {{
      if (Number(s.tts_duration_ms) > 0) ttsDurMs = Number(s.tts_duration_ms);
      if (s.audio_spectrum_url) {{
        loadSpectrum(s.audio_spectrum_url, Number(s.tts_started_at_ms) || Date.now(), Number(s.tts_seq) || 0);
      }}
    }} else {{
      resetBars();
      if (prev === "speaking" && st === "idle" && !ttsActive && !keepOrbActive) {{
        scheduleAutoReturnHome(Math.min(2500, IDLE_MS));
      }}
    }}
  }}

  window.Lx04CaptionWidget = {{ applySnap: applySnap, goHome: goHome, stopTurn: stopTurn, mdToPlain: mdToPlain }};
  applyCapBackground(bgCfg);
  applySubtitleStyle(cw, {{}}, bgCfg);
  if (window.phonebox && typeof window.phonebox.on === "function") {{
    window.phonebox.on("push", function (p) {{ if (p && p.laoai) applySnap(p.laoai); }});
  }}
  function poll() {{
    fetch(BASE + "/api/orb").then(function (r) {{ return r.ok ? r.json() : null; }}).then(applySnap).catch(function () {{}});
  }}
  poll();
  setInterval(poll, 450);
}})();
</script>"""


def build_dsh_pet_page_config(
    lx04_base_url: str,
    *,
    page_id: str = DEFAULT_DSH_PET_PAGE_ID,
    title: str = DEFAULT_DSH_PET_PAGE_TITLE,
    icon: str = DEFAULT_DSH_PET_PAGE_ICON,
    pet_id: str = DEFAULT_DSH_PET_ID,
    home_page: str = "home",
    idle_return_seconds: int = DEFAULT_ORB_IDLE_RETURN_SECONDS,
    use_url_widget: bool = False,
    include_caption_widget: bool = False,
    background_config: dict[str, Any] | None = None,
    character: str | None = None,
) -> dict[str, Any]:
    """Build an official PhoneBox 12x6 Page with self-hosted desktop-pet + caption/spectrum widgets.

    Default grid layout (12x6), same full-bleed idea as laoai-orb:
      - Pet stage widget    : x=0, y=0, w=12, h=5 (self-hosted webm clips from :8875, click+squash, no drag)
      - Caption/wave widget : x=0, y=5, w=12, h=1 (optional bottom strip; can be moved or replaced)
    """
    base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
    eff_page_id = (page_id or DEFAULT_DSH_PET_PAGE_ID).strip() or DEFAULT_DSH_PET_PAGE_ID
    eff_pet_id = (pet_id or DEFAULT_DSH_PET_ID).strip() or DEFAULT_DSH_PET_ID
    eff_character = normalize_pet_character(character)
    safe_home = urllib.parse.quote((home_page or "home").strip() or "home", safe="")

    pet_widget_url = with_pet_character_query(
        f"{base}/phonebox/dsh-pet-widget?home={safe_home}",
        eff_character,
    )
    caption_widget_url = f"{base}/phonebox/caption-widget?home={safe_home}"

    pet_html = build_custom_html_dsh_pet_widget_snippet(
        base,
        pet_id=eff_pet_id,
        home_page=home_page,
        background_config=background_config,
        character=eff_character,
    )
    if not include_caption_widget:
        # Default: one full-height (12x6) widget, caption dock overlaid at the bottom like laoai-orb.
        pet_html = embed_caption_overlay_into_pet_widget(
            pet_html,
            build_custom_html_caption_widget_snippet(
                base,
                home_page=home_page,
                idle_return_seconds=idle_return_seconds,
                background_config=background_config,
            ),
        )
    widgets: list[dict[str, Any]] = [
        {
            "id": f"{eff_page_id}-pet",
            "type": "html",
            "x": 0,
            "y": 0,
            "w": 12,
            "h": 5 if include_caption_widget else 6,
            "options": {
                "url": pet_widget_url if use_url_widget else "",
                "html": pet_html,
                "transparent": False,
            },
        }
    ]
    if include_caption_widget:
        caption_html = build_custom_html_caption_widget_snippet(
            base,
            home_page=home_page,
            idle_return_seconds=idle_return_seconds,
            background_config=background_config,
        )
        widgets.append(
            {
                "id": f"{eff_page_id}-caption",
                "type": "html",
                "x": 0,
                "y": 5,
                "w": 12,
                "h": 1,
                "options": {
                    "url": caption_widget_url if use_url_widget else "",
                    "html": caption_html,
                    "transparent": False,
                },
            }
        )

    return {
        "id": eff_page_id,
        "title": (title or DEFAULT_DSH_PET_PAGE_TITLE).strip() or DEFAULT_DSH_PET_PAGE_TITLE,
        "icon": (icon or DEFAULT_DSH_PET_PAGE_ICON).strip() or DEFAULT_DSH_PET_PAGE_ICON,
        "enabled": True,
        "idleSec": max(0, int(idle_return_seconds)),
        "widgets": widgets,
    }


def build_dsh_pet_exportable_pages_bundle(
    lx04_base_url: str,
    *,
    page_id: str = DEFAULT_DSH_PET_PAGE_ID,
    title: str = DEFAULT_DSH_PET_PAGE_TITLE,
    icon: str = DEFAULT_DSH_PET_PAGE_ICON,
    pet_id: str = DEFAULT_DSH_PET_ID,
    home_page: str = "home",
    idle_return_seconds: int = DEFAULT_ORB_IDLE_RETURN_SECONDS,
    use_url_widget: bool = False,
    include_caption_widget: bool = False,
    background_config: dict[str, Any] | None = None,
    character: str | None = None,
) -> dict[str, Any]:
    """Build an official PhoneBox import/export bundle for the 12x6 dsh-pet page."""
    return {
        "phonebox": "pages",
        "version": 1,
        "pages": [
            build_dsh_pet_page_config(
                lx04_base_url,
                page_id=page_id,
                title=title,
                icon=icon,
                pet_id=pet_id,
                character=character,
                home_page=home_page,
                idle_return_seconds=idle_return_seconds,
                use_url_widget=use_url_widget,
                include_caption_widget=include_caption_widget,
                background_config=background_config,
            )
        ],
    }
