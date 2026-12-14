"""Normalize device-native duplex telemetry into shared ``RealtimeEvent`` objects."""

from __future__ import annotations

import json
from typing import Any

from lx04_onebot.realtime.base import RealtimeEvent


def realtime_event_from_mapping(raw: dict[str, Any], *, default_provider: str = "device_native") -> RealtimeEvent | None:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or raw.get("type") or "").strip().lower()
    if not kind:
        return None
    meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    meta = dict(meta)
    for key in ("provider", "call_id", "name", "arguments", "raw_arguments", "final", "delta", "event_type"):
        if key in raw and key not in meta:
            meta[key] = raw[key]
    if "provider" not in meta:
        meta["provider"] = str(raw.get("provider") or default_provider)
    text = str(raw.get("text") or raw.get("subtitle") or meta.get("name") or "")
    return RealtimeEvent(kind=kind, text=text, metadata=meta)


def parse_telemetry_events(payload: dict[str, Any], *, default_provider: str = "device_native") -> list[RealtimeEvent]:
    raw_events = payload.get("events")
    if not isinstance(raw_events, list):
        return []
    out: list[RealtimeEvent] = []
    for item in raw_events:
        if not isinstance(item, dict):
            continue
        ev = realtime_event_from_mapping(item, default_provider=default_provider)
        if ev is not None:
            out.append(ev)
    return out


def derive_telemetry_delta_events(
    *,
    prev_user_text: str,
    prev_assistant_text: str,
    prev_orb: str,
    payload: dict[str, Any],
    default_provider: str = "device_native_duplex",
) -> list[RealtimeEvent]:
    """Best-effort event synthesis from periodic telemetry snapshots (fallback when APK omits ``events``)."""
    events: list[RealtimeEvent] = []
    user_txt = str(payload.get("user_text") or "").strip()
    assistant_txt = str(payload.get("assistant_text") or "").strip()
    orb = str(payload.get("orb_state") or "").strip().lower()
    ended = bool(payload.get("ended"))

    if user_txt and user_txt != prev_user_text:
        events.append(
            RealtimeEvent(
                kind="user_transcript",
                text=user_txt,
                metadata={"provider": default_provider, "final": True, "source": "telemetry_delta"},
            )
        )

    if assistant_txt and assistant_txt != prev_assistant_text:
        events.append(
            RealtimeEvent(
                kind="assistant_text",
                text=assistant_txt,
                metadata={"provider": default_provider, "source": "telemetry_delta"},
            )
        )

    if prev_orb == "speaking" and orb == "listening":
        events.append(
            RealtimeEvent(
                kind="interrupted",
                text="barge_in",
                metadata={"provider": default_provider, "source": "telemetry_delta"},
            )
        )

    if ended:
        events.append(
            RealtimeEvent(
                kind="turn_complete",
                text="",
                metadata={
                    "provider": default_provider,
                    "source": "telemetry_delta",
                    "end_reason": str(payload.get("end_reason") or ""),
                },
            )
        )
        events.append(
            RealtimeEvent(
                kind="session_closed",
                text=str(payload.get("end_reason") or "device_ended"),
                metadata={"provider": default_provider, "source": "telemetry_delta"},
            )
        )

    return events


def safe_arguments_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        except json.JSONDecodeError:
            return {"raw": raw}
    return {}