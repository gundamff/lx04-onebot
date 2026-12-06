"""Pure-stdlib OneBot v11 protocol encoding, decoding, and text extraction helpers."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

from lx04_onebot.config import OneBotConfig

_CQ_TAG_RE = re.compile(r"\[CQ:[^\]]+\]")
_THINK_BLOCK_RE = re.compile(r"<(?:think|thinking)\b[^>]*>(.*?)</(?:think|thinking)>", re.I | re.S)


def split_thinking_and_reply(raw_text: str) -> tuple[str, str]:
    """Extract optional <think>/<thinking> blocks from a model/OneBot message.

    Returns (thinking_text, final_reply_text) so reasoning content can scroll on
    the orb waiting UI without ever being read aloud by TTS.
    """
    if not raw_text:
        return "", ""
    thought_parts = [m.group(1).strip() for m in _THINK_BLOCK_RE.finditer(raw_text) if m.group(1).strip()]
    if not thought_parts:
        return "", raw_text.strip()
    cleaned_reply = _THINK_BLOCK_RE.sub("", raw_text).strip()
    return "\n".join(thought_parts), cleaned_reply


@dataclass(frozen=True)
class OneBotApiRequest:
    """Incoming OneBot v11 API action sent by the server (e.g. AstrBot)."""

    action: str
    params: dict[str, Any]
    echo: Any = None


def build_reverse_ws_headers(config: OneBotConfig) -> dict[str, str]:
    """Build standard OneBot v11 Reverse WebSocket handshake HTTP headers."""
    headers = {
        "X-Self-ID": str(config.self_id),
        "X-Client-Role": "Universal",
    }
    token = config.resolve_access_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def build_lifecycle_connect_event(self_id: int, timestamp: int | None = None) -> dict[str, Any]:
    """Build OneBot v11 meta_event lifecycle connect payload."""
    return {
        "time": int(time.time()) if timestamp is None else timestamp,
        "self_id": self_id,
        "post_type": "meta_event",
        "meta_event_type": "lifecycle",
        "sub_type": "connect",
    }


def build_heartbeat_event(
    self_id: int,
    interval_ms: int,
    timestamp: int | None = None,
) -> dict[str, Any]:
    """Build OneBot v11 meta_event heartbeat payload."""
    return {
        "time": int(time.time()) if timestamp is None else timestamp,
        "self_id": self_id,
        "post_type": "meta_event",
        "meta_event_type": "heartbeat",
        "status": {"online": True, "good": True},
        "interval": interval_ms,
    }


def build_message_event(
    config: OneBotConfig,
    text: str,
    message_id: int,
    timestamp: int | None = None,
) -> dict[str, Any]:
    """Build a standard OneBot v11 private or group message event payload."""
    ts = int(time.time()) if timestamp is None else timestamp
    segments = [{"type": "text", "data": {"text": text}}]
    payload: dict[str, Any] = {
        "time": ts,
        "self_id": config.self_id,
        "post_type": "message",
        "message_type": config.message_type,
        "sub_type": "friend" if config.message_type == "private" else "normal",
        "message_id": message_id,
        "user_id": config.user_id,
        "message": segments,
        "raw_message": text,
        "font": 0,
        "sender": {
            "user_id": config.user_id,
            "nickname": config.user_nickname,
        },
    }
    if config.message_type == "group":
        payload["group_id"] = config.group_id
        payload["anonymous"] = None
        payload["sender"]["card"] = ""
        payload["sender"]["role"] = "member"
    return payload


def _unescape_cq_text(text: str) -> str:
    return (
        text.replace("&#91;", "[")
        .replace("&#93;", "]")
        .replace("&#44;", ",")
        .replace("&amp;", "&")
    )


def extract_plain_text(message: Any) -> str:
    """Extract speakable plain text from a OneBot v11 message array or CQ-code string."""
    if isinstance(message, str):
        stripped = _CQ_TAG_RE.sub("", message)
        return _unescape_cq_text(stripped).strip()

    if isinstance(message, dict):
        if message.get("type") == "text":
            data = message.get("data", {})
            if isinstance(data, dict):
                return str(data.get("text", "")).strip()
        return ""

    if isinstance(message, list):
        parts: list[str] = []
        for seg in message:
            if isinstance(seg, str):
                cleaned = _unescape_cq_text(_CQ_TAG_RE.sub("", seg))
                if cleaned:
                    parts.append(cleaned)
            elif isinstance(seg, dict) and seg.get("type") == "text":
                data = seg.get("data", {})
                if isinstance(data, dict):
                    text_part = str(data.get("text", ""))
                    if text_part:
                        parts.append(text_part)
        return "".join(parts).strip()

    return ""


def parse_api_request(payload: dict[str, Any]) -> OneBotApiRequest | None:
    """Parse an incoming JSON object as a OneBot v11 API call if it has an `action`."""
    action = payload.get("action")
    if not isinstance(action, str) or not action.strip():
        return None
    params = payload.get("params", {})
    if not isinstance(params, dict):
        params = {}
    return OneBotApiRequest(
        action=action.strip(),
        params=params,
        echo=payload.get("echo"),
    )


def build_api_response(
    data: dict[str, Any] | None,
    echo: Any = None,
    *,
    status: str = "ok",
    retcode: int = 0,
    message: str = "",
) -> dict[str, Any]:
    """Build a standard OneBot v11 API response ACK packet."""
    resp: dict[str, Any] = {
        "status": status,
        "retcode": retcode,
        "data": data,
    }
    if message:
        resp["message"] = message
    if echo is not None:
        resp["echo"] = echo
    return resp
