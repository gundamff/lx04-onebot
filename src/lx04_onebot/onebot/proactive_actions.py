"""Shared OneBot action names/helpers for the backend-agnostic proactive channel.

Any OneBot-compatible backend may call these actions (or plain HTTP) to push
voice / pet visuals without the host owning business schedules.
"""

from __future__ import annotations

from typing import Any

PROACTIVE_ANNOUNCE_ACTIONS: frozenset[str] = frozenset(
    {
        "lx04_proactive_announce",
        "lx04_announce",
        "proactive_announce",
    }
)
PROACTIVE_REPORT_ACTIONS: frozenset[str] = frozenset(
    {
        "lx04_proactive_report",
        "lx04_report",
        "proactive_report",
    }
)
PROACTIVE_ACTIONS: frozenset[str] = PROACTIVE_ANNOUNCE_ACTIONS | PROACTIVE_REPORT_ACTIONS


def is_proactive_action(action: str) -> bool:
    return str(action or "").strip() in PROACTIVE_ACTIONS


def is_proactive_report_action(action: str) -> bool:
    return str(action or "").strip() in PROACTIVE_REPORT_ACTIONS


def coerce_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    cleaned = str(value).strip()
    return cleaned or None


def coerce_optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    return None


def coerce_optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None
