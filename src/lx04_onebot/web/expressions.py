"""Rich desktop expression catalog shared by the host snapshot and desktop skins.

The host keeps its five session states (idle / listening / thinking / speaking / error)
for session flow.  ``expression`` is an additional, purely visual channel that lets the
host (or a preview) drive the richer aora-bot animation set:

* 处理中 attending  (19): listening thinking searching reading writing working loading
  progress radar orbit dictating uploading sending receiving messaging waiting spawning
  composing dragging
* 情绪 feeling     (16): happy excited laughing playful proud celebrate bouncing shy sad
  angry confused suspicious surprised scared curious humming
* 提示 signalling  (3):  alerting notifying refusing
* 静息 resting     (6):  idle sleeping drowsy bored waking powering-down

Desktop skins map the expression according to their own capability:
* aora-bot renders every expression directly.
* dsh-pet maps each expression id onto a distinct default-role `.webm` clip
  (see ``DSH_PET_EXPRESSION_CLIPS``); session states also rotate through clip pools.
"""

from __future__ import annotations

import random

EXPRESSION_GROUPS: dict[str, dict[str, object]] = {
    "resting": {
        "label": "静息",
        "states": ["idle", "sleeping", "drowsy", "bored", "waking", "powering-down"],
    },
    "attending": {
        "label": "处理中",
        "states": [
            "listening", "thinking", "searching", "reading", "writing", "working", "loading",
            "progress", "radar", "orbit", "dictating", "uploading", "sending", "receiving",
            "messaging", "waiting", "spawning", "composing", "dragging",
        ],
    },
    "feeling": {
        "label": "情绪",
        "states": [
            "happy", "excited", "laughing", "playful", "proud", "celebrate", "bouncing", "shy",
            "sad", "angry", "confused", "suspicious", "surprised", "scared", "curious", "humming",
        ],
    },
    "signalling": {
        "label": "提示",
        "states": ["alerting", "notifying", "refusing"],
    },
}

EXPRESSION_LABELS_ZH: dict[str, str] = {
    "idle": "待机", "sleeping": "睡眠", "drowsy": "困倦", "bored": "无聊", "waking": "醒来",
    "powering-down": "关机",
    "listening": "聆听", "thinking": "思考", "searching": "检索", "reading": "阅读",
    "writing": "写入", "working": "工作中", "loading": "加载", "progress": "进度",
    "radar": "扫描", "orbit": "环绕", "dictating": "语音播报", "uploading": "上传",
    "sending": "发送", "receiving": "接收", "messaging": "消息", "waiting": "等待",
    "spawning": "启动", "composing": "组织回复", "dragging": "拖动",
    "happy": "开心", "excited": "兴奋", "laughing": "大笑", "playful": "俏皮", "proud": "得意",
    "celebrate": "庆祝", "bouncing": "雀跃", "shy": "害羞", "sad": "难过", "angry": "生气",
    "confused": "困惑", "suspicious": "疑惑", "surprised": "惊讶", "scared": "害怕",
    "curious": "好奇", "humming": "哼歌",
    "alerting": "警报", "notifying": "通知", "refusing": "拒绝",
}

ALL_EXPRESSIONS: tuple[str, ...] = tuple(
    s for g in EXPRESSION_GROUPS.values() for s in g["states"]  # type: ignore[union-attr]
)
_ALL_SET = frozenset(ALL_EXPRESSIONS)

_EXPRESSION_TO_GROUP: dict[str, str] = {
    s: gid for gid, g in EXPRESSION_GROUPS.items() for s in g["states"]  # type: ignore[union-attr]
}

DEFAULT_EXPRESSION_ROTATE_INTERVAL_MS = 9000

# Host thinking sub-stages -> processing expression (used when no explicit expression is set).
THINKING_STAGE_EXPRESSIONS: dict[str, str] = {
    "waiting_agent": "waiting",
    "thinking_stream": "thinking",
    "synthesizing": "composing",
    "soft_wait": "loading",
}

# Session state -> default expression when nothing richer is known.
SESSION_STATE_EXPRESSIONS: dict[str, str] = {
    "idle": "idle",
    "listening": "listening",
    "thinking": "thinking",
    "speaking": "dictating",
    "error": "confused",
}


def normalize_expression(value: object) -> str:
    """Return a known expression id (lower-case, underscores -> dashes) or ''."""
    s = str(value or "").strip().lower().replace("_", "-")
    return s if s in _ALL_SET else ""


def derive_expression(orb_state: str, thinking_stage: str = "", explicit: str = "") -> str:
    """Pick the visual expression: explicit override > thinking sub-stage > session default."""
    ex = normalize_expression(explicit)
    if ex:
        return ex
    return session_default_expression(orb_state, thinking_stage)


def session_default_expression(orb_state: str, thinking_stage: str = "") -> str:
    """Session-state default expression with no explicit override and no group rotation."""
    st = str(orb_state or "idle").strip().lower()
    tg = str(thinking_stage or "").strip().lower()
    if st == "thinking" and tg in THINKING_STAGE_EXPRESSIONS:
        return THINKING_STAGE_EXPRESSIONS[tg]
    return SESSION_STATE_EXPRESSIONS.get(st, "idle")


def expression_group_id(expression: str) -> str:
    """Return EXPRESSION_GROUPS key for a known expression, else ''."""
    return _EXPRESSION_TO_GROUP.get(normalize_expression(expression), "")


def group_expression_states(group_id: str) -> tuple[str, ...]:
    g = EXPRESSION_GROUPS.get(group_id)
    if not g:
        return ()
    states = g.get("states")
    if not isinstance(states, list):
        return ()
    return tuple(str(s) for s in states)


def rotate_expression_in_group(
    group_id: str,
    *,
    now_ms: int,
    rotate_interval_ms: int = DEFAULT_EXPRESSION_ROTATE_INTERVAL_MS,
    last_picked: str = "",
    last_rotate_ms: int = 0,
    rng: random.Random | None = None,
) -> tuple[str, int]:
    """Pick a random expression within a group; re-picks after interval, avoiding immediate repeat."""
    members = list(group_expression_states(group_id))
    if not members:
        return last_picked, last_rotate_ms
    interval = max(1000, int(rotate_interval_ms))
    now = int(now_ms)
    if last_picked and last_rotate_ms and (now - last_rotate_ms) < interval:
        return last_picked, last_rotate_ms
    pool = [m for m in members if m != last_picked] or members
    pick_rng = rng if rng is not None else random
    picked = pick_rng.choice(pool)
    return picked, now


def expression_catalog() -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for gid, g in EXPRESSION_GROUPS.items():
        states = list(g["states"])  # type: ignore[arg-type]
        out.append(
            {
                "id": gid,
                "label": g["label"],
                "count": len(states),
                "states": [{"id": s, "label": EXPRESSION_LABELS_ZH.get(s, s)} for s in states],
            }
        )
    return out
