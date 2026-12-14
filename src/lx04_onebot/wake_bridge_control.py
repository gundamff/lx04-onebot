"""Best-effort control channel from lx04-onebot host to device_wake_bridge (same PC)."""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

DEFAULT_BRIDGE_CONTROL_URL = "http://127.0.0.1:18875/v1/stop-turn"
DEFAULT_BRIDGE_CONTROL_PORT = 18875


def bridge_control_base_url() -> str:
    raw = (
        os.environ.get("LX04_BRIDGE_CONTROL_URL")
        or f"http://127.0.0.1:{int(os.environ.get('LX04_BRIDGE_CONTROL_PORT', DEFAULT_BRIDGE_CONTROL_PORT))}/v1/stop-turn"
    ).strip()
    if raw.endswith("/v1/stop-turn"):
        return raw[: -len("/v1/stop-turn")].rstrip("/")
    return raw.rstrip("/")


def request_wake_bridge_stop_turn(reason: str = "user_stop", *, timeout: float = 2.5) -> bool:
    """Ask device_wake_bridge to end native duplex, mic uplink, and standby (no-op if bridge is down)."""
    clean = (reason or "user_stop").strip() or "user_stop"
    url = os.environ.get("LX04_BRIDGE_CONTROL_URL", "").strip()
    if not url:
        base = bridge_control_base_url()
        url = f"{base}/v1/stop-turn"
    payload = json.dumps({"reason": clean}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            ok = 200 <= int(getattr(resp, "status", 0) or 0) < 300
            if ok:
                logger.info("wake bridge stop-turn ok (reason=%s)", clean)
            return ok
    except urllib.error.HTTPError as exc:
        logger.warning("wake bridge stop-turn HTTP %s (reason=%s)", exc.code, clean)
        return False
    except Exception as exc:
        logger.debug("wake bridge stop-turn unreachable (reason=%s): %s", clean, exc)
        return False


def request_wake_bridge_sync_config(reason: str = "settings_updated", *, timeout: float = 2.5) -> bool:
    """Ask device_wake_bridge to re-sync host config to the speaker APK (no-op if bridge is down)."""
    clean = (reason or "settings_updated").strip() or "settings_updated"
    url = f"{bridge_control_base_url()}/v1/sync-config"
    payload = json.dumps({"reason": clean}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            ok = 200 <= int(getattr(resp, "status", 0) or 0) < 300
            if ok:
                logger.info("wake bridge sync-config ok (reason=%s)", clean)
            return ok
    except urllib.error.HTTPError as exc:
        logger.warning("wake bridge sync-config HTTP %s (reason=%s)", exc.code, clean)
        return False
    except Exception as exc:
        logger.debug("wake bridge sync-config unreachable (reason=%s): %s", clean, exc)
        return False