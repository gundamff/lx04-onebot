"""LX04 root sidecar: probe PC host /api/orb and toggle persist.mi.aivs.ip with hysteresis.

Device-side shell loop mirrors this logic; tests lock behavior without a speaker attached.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any
from urllib.parse import urlparse


class GuardMode(str, Enum):
    """Device policy states (maps to persist.mi.aivs.ip)."""

    SUPPRESSED = "suppressed"  # backend online -> 127.0.0.1 loopback (Mode 3)
    NATIVE_CLOUD = "native_cloud"  # backend offline -> cleared aivs, stock cloud


ORB_STATE_RE = re.compile(r'"orb_state"\s*:\s*"([^"]+)"')


def orb_probe_body_looks_valid(body: str | None) -> bool:
    """Match NativeXiaoaiHandoff.orbProbeBodyLooksValid (JSON with non-empty orb_state)."""
    if body is None or not body.strip():
        return False
    trimmed = body.strip()
    if not trimmed.startswith("{") or '"orb_state"' not in trimmed:
        return False
    try:
        parsed: dict[str, Any] = json.loads(trimmed)
    except json.JSONDecodeError:
        return False
    state = str(parsed.get("orb_state") or "").strip()
    return bool(state)


def normalize_host_origin(raw: str | None) -> str:
    origin = (raw or "").strip().rstrip("/")
    if not origin:
        return ""
    parsed = urlparse(origin)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def host_origin_host_header(host_origin: str) -> str:
    parsed = urlparse(host_origin)
    if parsed.port and parsed.port not in (80, 443):
        return f"{parsed.hostname}:{parsed.port}"
    return parsed.hostname or ""


def orb_probe_path(host_origin: str) -> str:
    return f"{normalize_host_origin(host_origin)}/api/orb"


def aivs_ip_for_mode(mode: GuardMode) -> str:
    if mode is GuardMode.SUPPRESSED:
        return "127.0.0.1"
    return ""


def should_clear_aivs_for_native(current_aivs: str | None) -> bool:
    return (current_aivs or "").strip() == "127.0.0.1"


def should_set_loopback_suppressed(current_aivs: str | None) -> bool:
    return (current_aivs or "").strip() != "127.0.0.1"


def should_restart_micolauncher(previous_aivs: str | None, new_aivs: str | None) -> bool:
    return (previous_aivs or "").strip() != (new_aivs or "").strip()


_KNOWN_APPOP_MODES = frozenset(
    {"allow", "ignore", "default", "deny", "foreground", "background", "errored"}
)


def normalize_appop_mode(raw: str | None) -> str:
    """Match device normalize_appop_mode() for cmd appops get output."""
    text = (raw or "").replace("\r", "").replace("\n", "").strip()
    if text in ("", "No operations.", "No operations"):
        return "default"
    low = text.lower()
    if low in _KNOWN_APPOP_MODES:
        return low
    # Speaker format: SYSTEM_ALERT_WINDOW: allow; time=...
    if ":" in text:
        after = text.split(":", 1)[1].strip()
        mode_part = after.split(";", 1)[0].strip().lower()
        if mode_part in _KNOWN_APPOP_MODES:
            return mode_part
    return ""


def micolauncher_saw_ok_for_guard_mode(mode: GuardMode, saw_mode: str | None) -> bool:
    """Suppressed requires ignore; native_cloud requires anything except ignore."""
    norm = normalize_appop_mode(saw_mode)
    if not norm:
        return True
    if mode is GuardMode.SUPPRESSED:
        return norm == "ignore"
    return norm != "ignore"


def micolauncher_play_ok_for_native_cloud(play_mode: str | None) -> bool:
    """Only used in native_cloud reconciliation; ignore blocks stock TTS."""
    norm = normalize_appop_mode(play_mode)
    if not norm:
        return True
    return norm != "ignore"


def target_mico_saw_appop_set(mode: GuardMode) -> str:
    if mode is GuardMode.SUPPRESSED:
        return "ignore"
    return "default"


def should_reconcile_mico_play_audio(mode: GuardMode) -> bool:
    """While suppressed, host wake_bridge owns PLAY_AUDIO dynamically."""
    return mode is GuardMode.NATIVE_CLOUD


@dataclass(frozen=True)
class ReconcilePlan:
    target_aivs: str
    set_saw: str | None
    set_play_audio: str | None
    restart_micolauncher: bool


def plan_guard_reconcile(
    mode: GuardMode,
    *,
    current_aivs: str | None,
    current_saw: str | None,
    current_play_audio: str | None,
) -> ReconcilePlan:
    target_aivs = aivs_ip_for_mode(mode)
    prev = (current_aivs or "").replace("\r", "").strip()
    restart = prev != target_aivs

    set_saw: str | None = None
    if not micolauncher_saw_ok_for_guard_mode(mode, current_saw):
        set_saw = target_mico_saw_appop_set(mode)

    set_play: str | None = None
    if should_reconcile_mico_play_audio(mode) and not micolauncher_play_ok_for_native_cloud(
        current_play_audio
    ):
        set_play = "default"

    return ReconcilePlan(
        target_aivs=target_aivs,
        set_saw=set_saw,
        set_play_audio=set_play,
        restart_micolauncher=restart,
    )


def appop_restore_command(pkg: str, op: str, snapshot_value: str | None) -> str:
    """Build cmd appops set from deploy snapshot text."""
    mode = normalize_appop_mode(snapshot_value)
    if not mode:
        mode = "default"
    return f"cmd appops set {pkg} {op} {mode}"


def guard_mode_from_aivs_ip(current_aivs: str | None) -> GuardMode:
    """Match device guard-loop startup: loopback => suppressed, else native_cloud."""
    cur = (current_aivs or "").replace("\r", "").strip()
    if cur == "127.0.0.1":
        return GuardMode.SUPPRESSED
    return GuardMode.NATIVE_CLOUD


def lan_link_ready(
    *,
    dhcp_wlan0_ip: str | None = None,
    route_table_main: str | None = None,
    wlan0_inet_addrs: str | None = None,
) -> bool:
    """Mirror device network_ready() for static-LAN LX04 (no default route, empty dhcp prop)."""
    dhcp = (dhcp_wlan0_ip or "").strip()
    if dhcp:
        return True
    routes = route_table_main or ""
    if "default " in routes:
        return True
    if "dev wlan0" in routes:
        return True
    addrs = wlan0_inet_addrs or ""
    if " inet " in addrs or addrs.lstrip().startswith("inet "):
        return True
    return False


def http_body_from_raw_response(raw: str | None) -> str:
    """Extract HTTP body without awk (toybox sed equivalent: drop headers through first blank line)."""
    if raw is None:
        return ""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    parts = text.split("\n\n", 1)
    if len(parts) == 2:
        return parts[1]
    return text


def orb_probe_raw_looks_valid(raw: str | None) -> bool:
    if orb_probe_body_looks_valid(http_body_from_raw_response(raw)):
        return True
    if not raw or '"orb_state"' not in raw:
        return False
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return False
    return orb_probe_body_looks_valid(raw[start : end + 1])


def normalize_unix_lf(text: str) -> str:
    """Deploy pushes must be LF-only for /system/bin/sh on device."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


@dataclass
class GuardConfig:
    host_origin: str
    probe_interval_sec: float = 12.0
    fail_threshold: int = 3
    ok_threshold: int = 2
    mico_restart_sleep_sec: float = 2.0
    guard_enabled: bool = True

    def normalized(self) -> GuardConfig:
        return GuardConfig(
            host_origin=normalize_host_origin(self.host_origin),
            probe_interval_sec=max(3.0, float(self.probe_interval_sec)),
            fail_threshold=max(1, int(self.fail_threshold)),
            ok_threshold=max(1, int(self.ok_threshold)),
            mico_restart_sleep_sec=max(0.5, float(self.mico_restart_sleep_sec)),
            guard_enabled=bool(self.guard_enabled),
        )


@dataclass
class GuardCounters:
    consecutive_fail: int = 0
    consecutive_ok: int = 0
    mode: GuardMode = GuardMode.SUPPRESSED

    def snapshot(self) -> GuardCounters:
        return GuardCounters(
            consecutive_fail=self.consecutive_fail,
            consecutive_ok=self.consecutive_ok,
            mode=self.mode,
        )


@dataclass(frozen=True)
class GuardTickResult:
    counters: GuardCounters
    mode_changed: bool
    new_mode: GuardMode | None
    previous_aivs: str | None
    target_aivs: str | None
    skip_reason: str | None = None


def tick_guard(
    counters: GuardCounters,
    *,
    cfg: GuardConfig,
    network_ready: bool,
    host_probe_ok: bool,
    current_aivs: str | None,
) -> GuardTickResult:
    """Advance hysteresis counters and decide whether to change guard mode."""
    cfg = cfg.normalized()
    prev = counters.snapshot()
    skip_reason: str | None = None

    if not cfg.guard_enabled:
        return GuardTickResult(prev, False, None, current_aivs, None, "guard_disabled")

    if not cfg.host_origin:
        return GuardTickResult(prev, False, None, current_aivs, None, "missing_host_origin")

    if not network_ready:
        # Wi-Fi not up yet: do not treat probe failures as backend down.
        drained = GuardCounters(
            consecutive_fail=0,
            consecutive_ok=prev.consecutive_ok,
            mode=prev.mode,
        )
        return GuardTickResult(drained, False, None, current_aivs, None, "network_not_ready")

    if host_probe_ok:
        consecutive_ok = prev.consecutive_ok + 1
        consecutive_fail = 0
    else:
        consecutive_fail = prev.consecutive_fail + 1
        consecutive_ok = 0

    mode = prev.mode
    mode_changed = False
    new_mode: GuardMode | None = None
    target_aivs: str | None = None

    if consecutive_fail >= cfg.fail_threshold and mode is GuardMode.SUPPRESSED:
        mode = GuardMode.NATIVE_CLOUD
        mode_changed = True
        new_mode = mode
        target_aivs = aivs_ip_for_mode(mode)
        consecutive_fail = 0
        consecutive_ok = 0
    elif consecutive_ok >= cfg.ok_threshold and mode is GuardMode.NATIVE_CLOUD:
        mode = GuardMode.SUPPRESSED
        mode_changed = True
        new_mode = mode
        target_aivs = aivs_ip_for_mode(mode)
        consecutive_fail = 0
        consecutive_ok = 0

    next_counters = GuardCounters(
        consecutive_fail=consecutive_fail,
        consecutive_ok=consecutive_ok,
        mode=mode,
    )

    if mode_changed and target_aivs is not None:
        if mode is GuardMode.NATIVE_CLOUD and not should_clear_aivs_for_native(current_aivs):
            return GuardTickResult(next_counters, False, None, current_aivs, None, "aivs_already_native")
        if mode is GuardMode.SUPPRESSED and not should_set_loopback_suppressed(current_aivs):
            return GuardTickResult(next_counters, False, None, current_aivs, None, "aivs_already_suppressed")

    return GuardTickResult(
        next_counters,
        mode_changed,
        new_mode,
        current_aivs,
        target_aivs if mode_changed else None,
        skip_reason,
    )


GUARD_ENABLED_PROP = "persist.lx04.onebot.aivs_guard.enabled"
GUARD_DIR_DEVICE = "/data/local/lx04-onebot/aivs-backend-guard"
VENDOR_INIT_RC = "/vendor/etc/init/lx04-aivs-backend-guard.rc"