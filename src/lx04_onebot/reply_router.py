"""Configurable pre-reply routing layer (Jev SystemOne choice API, default OFF).

Design principles:
- Strictly opt-in: disabled by default (``[reply_router].enabled = false``).
  When disabled OR when no API key is configured, zero outbound network requests
  are issued and callers silently keep the existing ``early_feedback`` behavior.
- Closed structured label output only:
  ``fast_reply`` | ``filler_then_deep`` | ``silent_think`` (+ optional confidence).
  Never generates free-form answer prose; decoupled from realtime duplex.
- Privacy & secrets guardrail:
  API keys are read only from env / external ``jev.env`` / local secrets file at
  runtime and are never logged or serialized. Logs record only label, confidence,
  latency_ms, degrade_reason, text_len, and a short hash — never user plaintext.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from lx04_onebot.outbound_proxy import configured_proxy, open_outbound_http

if TYPE_CHECKING:
    from lx04_onebot.config import ReplyRouterConfig

logger = logging.getLogger(__name__)

ROUTE_FAST_REPLY = "fast_reply"
ROUTE_FILLER_THEN_DEEP = "filler_then_deep"
ROUTE_SILENT_THINK = "silent_think"
VALID_REPLY_ROUTES: tuple[str, ...] = (
    ROUTE_FAST_REPLY,
    ROUTE_FILLER_THEN_DEEP,
    ROUTE_SILENT_THINK,
)

DEFAULT_JEV_ENDPOINT = "https://api.typesafe.ai/v1/systemone"
DEFAULT_JEV_MODEL = "jev-latest"
DEFAULT_JEV_API_KEY_ENV = "JEV_API_KEY"
DEFAULT_JEV_KEY_FILE_ENV = "LX04_JEV_ENV_FILE"
DEFAULT_JEV_KEY_FILE_PATH = "~/.lx04-secrets/jev.env"
DEFAULT_REPLY_ROUTER_TIMEOUT_MS = 300
DEFAULT_REPLY_ROUTER_MIN_CONFIDENCE = 0.65
SUPPORTED_REPLY_ROUTER_PROVIDERS: tuple[str, ...] = ("jev",)

_MAX_STATE_CHARS = 300


@dataclass(frozen=True)
class RouteDecision:
    """Normalized structured output from the reply router (secret-free, utterance-free)."""

    route: str | None
    confidence: float | None
    provider: str
    latency_ms: int
    degraded: bool
    degrade_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "confidence": self.confidence,
            "provider": self.provider,
            "latency_ms": int(self.latency_ms),
            "degraded": bool(self.degraded),
            "degrade_reason": self.degrade_reason,
        }


def _parse_dotenv_for_keys(file_path: Path, key_names: tuple[str, ...]) -> str | None:
    """Read the first matching non-empty KEY=VALUE from an external .env file without logging it."""
    if not file_path.is_file():
        return None
    wanted = {name.strip() for name in key_names if name and name.strip()}
    if not wanted:
        return None
    try:
        raw_lines = file_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    found: dict[str, str] = {}
    for line in raw_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].strip()
        if "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        key = k.strip()
        if key not in wanted:
            continue
        val = v.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val = val[1:-1].strip()
        if val:
            found[key] = val
    for name in key_names:
        if name in found and found[name]:
            return found[name]
    return None


def resolve_reply_router_api_key(
    cfg: "ReplyRouterConfig",
    *,
    secrets_file: Path | None = None,
) -> str | None:
    """Resolve Jev API key strictly at runtime without logging or persisting it.

    Lookup precedence:
      1. Environment variable ``cfg.api_key_env`` (default ``JEV_API_KEY``), then ``JEV_API_KEY``.
      2. External ``.env`` file: path from env ``cfg.key_file_env`` (default ``LX04_JEV_ENV_FILE``),
         else ``cfg.key_file_path`` (default ``~/.lx04-secrets/jev.env``).
      3. Local secrets JSON (``config/secrets.local.json``: ``jev_api_key``, ``reply_router_api_key``).
    """
    from lx04_onebot.config import _read_local_secret

    env_names: list[str] = []
    primary_env = (cfg.api_key_env or DEFAULT_JEV_API_KEY_ENV).strip()
    if primary_env:
        env_names.append(primary_env)
    if DEFAULT_JEV_API_KEY_ENV not in env_names:
        env_names.append(DEFAULT_JEV_API_KEY_ENV)

    # 1. Process environment variables
    for name in env_names:
        val = os.environ.get(name, "").strip()
        if val:
            return val

    # 2. External .env file outside repository (path overridable via env var for portability)
    file_env_name = (cfg.key_file_env or DEFAULT_JEV_KEY_FILE_ENV).strip()
    env_override_path = os.environ.get(file_env_name, "").strip() if file_env_name else ""
    raw_file_path = env_override_path or (cfg.key_file_path or "").strip() or DEFAULT_JEV_KEY_FILE_PATH
    if raw_file_path:
        try:
            key_path = Path(raw_file_path).expanduser()
        except Exception:
            key_path = None
        if key_path is not None:
            file_val = _parse_dotenv_for_keys(key_path, tuple(env_names))
            if file_val:
                return file_val

    # 3. Existing local secrets JSON mechanism
    for local_key in ("jev_api_key", "reply_router_api_key"):
        local_val = _read_local_secret(local_key, secrets_file=secrets_file)
        if local_val:
            return local_val

    return None


def build_jev_route_payload(text: str, *, model: str = DEFAULT_JEV_MODEL) -> dict[str, Any]:
    """Build strict Jev SystemOne choice request payload (label-only, no answer prose)."""
    clipped = (text or "").strip()[:_MAX_STATE_CHARS]
    return {
        "model": (model or DEFAULT_JEV_MODEL).strip() or DEFAULT_JEV_MODEL,
        "state": clipped,
        "questions": {
            "route": {
                "type": "choice",
                "instructions": (
                    "Classify the user's smart-speaker utterance into exactly one response pacing route."
                ),
                "criteria": {
                    ROUTE_FAST_REPLY: (
                        "Simple direct factual question, time/date, greeting, or brief social "
                        "acknowledgement that should wait directly for the reply without a filler."
                    ),
                    ROUTE_FILLER_THEN_DEEP: (
                        "Complex reasoning, planning, long explanation, summarization, or multi-step "
                        "lookup where a brief natural holding filler improves perceived responsiveness."
                    ),
                    ROUTE_SILENT_THINK: (
                        "Short device control command, stop/cancel intent, or incomplete/ambiguous "
                        "fragment where speaking a filler would feel intrusive."
                    ),
                },
            }
        },
    }


def parse_jev_route_response(
    raw_obj: Any,
    *,
    min_confidence: float = DEFAULT_REPLY_ROUTER_MIN_CONFIDENCE,
) -> tuple[str | None, float | None, str]:
    """Validate and parse Jev SystemOne response strictly against closed route schema.

    Returns ``(route, confidence, degrade_reason)``.
    Any schema violation, unknown label, or out-of-range confidence is rejected.
    """
    if not isinstance(raw_obj, dict):
        return None, None, "invalid_schema"
    answers = raw_obj.get("answers")
    if not isinstance(answers, dict):
        return None, None, "invalid_schema"
    route_entry = answers.get("route")
    if not isinstance(route_entry, dict):
        return None, None, "invalid_schema"

    raw_choice = route_entry.get("choice")
    if not isinstance(raw_choice, str):
        return None, None, "invalid_schema"
    choice = raw_choice.strip()
    if choice not in VALID_REPLY_ROUTES:
        return None, None, "invalid_schema"

    conf_raw = route_entry.get("confidence")
    confidence: float | None = None
    if conf_raw is not None:
        if isinstance(conf_raw, bool) or not isinstance(conf_raw, (int, float)):
            return None, None, "invalid_schema"
        conf_val = float(conf_raw)
        if math.isnan(conf_val) or math.isinf(conf_val) or not (0.0 <= conf_val <= 1.0):
            return None, None, "invalid_schema"
        confidence = conf_val
        if confidence < float(min_confidence):
            return None, confidence, "low_confidence"

    return choice, confidence, ""


def _default_http_post(
    url: str,
    headers: dict[str, str],
    body: bytes,
    timeout_seconds: float,
    *,
    secrets_file: Path | None = None,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with open_outbound_http(req, timeout_seconds, proxy=configured_proxy(secrets_file)) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            return status, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            err_body = exc.read()
        except Exception:
            err_body = b""
        return int(exc.code), err_body


class JevReplyRouter:
    """Optional structured pre-reply pacing router backed by Jev SystemOne."""

    def __init__(
        self,
        config: "ReplyRouterConfig",
        *,
        secrets_file: Path | None = None,
        http_post_fn: Callable[[str, dict[str, str], bytes, float], tuple[int, bytes]] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._config = config
        self._secrets_file = secrets_file
        self._http_post = http_post_fn or partial(_default_http_post, secrets_file=secrets_file)
        self._stats: dict[str, Any] = {
            "total": 0,
            ROUTE_FAST_REPLY: 0,
            ROUTE_FILLER_THEN_DEEP: 0,
            ROUTE_SILENT_THINK: 0,
            "degraded": 0,
            "last_route": None,
            "last_degrade_reason": "",
            "last_latency_ms": 0,
        }

    @property
    def config(self) -> "ReplyRouterConfig":
        with self._lock:
            return self._config

    def update_config(self, config: "ReplyRouterConfig") -> None:
        with self._lock:
            self._config = config

    def has_api_key(self) -> bool:
        cfg = self.config
        return bool(resolve_reply_router_api_key(cfg, secrets_file=self._secrets_file))

    def is_active(self) -> bool:
        """True ONLY when explicitly enabled AND a valid key is available."""
        cfg = self.config
        if not cfg.enabled:
            return False
        if (cfg.provider or "").strip().lower() not in SUPPORTED_REPLY_ROUTER_PROVIDERS:
            return False
        return bool(resolve_reply_router_api_key(cfg, secrets_file=self._secrets_file))

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._stats)

    def _record_and_log(self, decision: RouteDecision, *, text_len: int, text_hash: str) -> RouteDecision:
        with self._lock:
            self._stats["total"] += 1
            if decision.degraded or not decision.route:
                self._stats["degraded"] += 1
            elif decision.route in self._stats:
                self._stats[decision.route] += 1
            self._stats["last_route"] = decision.route
            self._stats["last_degrade_reason"] = decision.degrade_reason
            self._stats["last_latency_ms"] = int(decision.latency_ms)
        # Privacy guardrail: NEVER log plaintext utterance or API key.
        logger.info(
            "reply_router provider=%s route=%s confidence=%s latency_ms=%d "
            "degraded=%s reason=%s text_len=%d text_hash=%s",
            decision.provider,
            decision.route or "-",
            f"{decision.confidence:.3f}" if decision.confidence is not None else "-",
            decision.latency_ms,
            decision.degraded,
            decision.degrade_reason or "-",
            text_len,
            text_hash,
        )
        return decision

    def classify(self, text: str) -> RouteDecision:
        """Classify user text into a closed pacing route or silently degrade.

        When disabled or missing an API key, returns immediately with zero outbound
        network traffic.
        """
        cfg = self.config
        provider = (cfg.provider or "jev").strip().lower() or "jev"
        cleaned = (text or "").strip()
        text_len = len(cleaned)
        text_hash = hashlib.sha1(cleaned.encode("utf-8")).hexdigest()[:8] if cleaned else "empty"

        if not cfg.enabled:
            return self._record_and_log(
                RouteDecision(
                    route=None,
                    confidence=None,
                    provider=provider,
                    latency_ms=0,
                    degraded=True,
                    degrade_reason="disabled",
                ),
                text_len=text_len,
                text_hash=text_hash,
            )

        if provider not in SUPPORTED_REPLY_ROUTER_PROVIDERS:
            return self._record_and_log(
                RouteDecision(
                    route=None,
                    confidence=None,
                    provider=provider,
                    latency_ms=0,
                    degraded=True,
                    degrade_reason="unsupported_provider",
                ),
                text_len=text_len,
                text_hash=text_hash,
            )

        if not cleaned:
            return self._record_and_log(
                RouteDecision(
                    route=None,
                    confidence=None,
                    provider=provider,
                    latency_ms=0,
                    degraded=True,
                    degrade_reason="empty_text",
                ),
                text_len=0,
                text_hash=text_hash,
            )

        api_key = resolve_reply_router_api_key(cfg, secrets_file=self._secrets_file)
        if not api_key:
            return self._record_and_log(
                RouteDecision(
                    route=None,
                    confidence=None,
                    provider=provider,
                    latency_ms=0,
                    degraded=True,
                    degrade_reason="no_key",
                ),
                text_len=text_len,
                text_hash=text_hash,
            )

        endpoint = (cfg.endpoint_url or DEFAULT_JEV_ENDPOINT).strip() or DEFAULT_JEV_ENDPOINT
        timeout_sec = max(0.05, float(cfg.timeout_ms) / 1000.0)
        req_payload = build_jev_route_payload(cleaned, model=cfg.model)
        req_bytes = json.dumps(req_payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "lx04-onebot-reply-router/1.0",
        }

        t0 = time.perf_counter()
        try:
            status_code, resp_bytes = self._http_post(endpoint, headers, req_bytes, timeout_sec)
        except (TimeoutError, socket.timeout):
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return self._record_and_log(
                RouteDecision(
                    route=None,
                    confidence=None,
                    provider=provider,
                    latency_ms=latency_ms,
                    degraded=True,
                    degrade_reason="timeout",
                ),
                text_len=text_len,
                text_hash=text_hash,
            )
        except urllib.error.URLError as exc:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            is_to = isinstance(exc.reason, (TimeoutError, socket.timeout)) or "timed out" in str(exc).lower()
            return self._record_and_log(
                RouteDecision(
                    route=None,
                    confidence=None,
                    provider=provider,
                    latency_ms=latency_ms,
                    degraded=True,
                    degrade_reason="timeout" if is_to else "network_error",
                ),
                text_len=text_len,
                text_hash=text_hash,
            )
        except Exception:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return self._record_and_log(
                RouteDecision(
                    route=None,
                    confidence=None,
                    provider=provider,
                    latency_ms=latency_ms,
                    degraded=True,
                    degrade_reason="network_error",
                ),
                text_len=text_len,
                text_hash=text_hash,
            )

        latency_ms = int((time.perf_counter() - t0) * 1000)
        if not (200 <= int(status_code) < 300):
            return self._record_and_log(
                RouteDecision(
                    route=None,
                    confidence=None,
                    provider=provider,
                    latency_ms=latency_ms,
                    degraded=True,
                    degrade_reason=f"http_{int(status_code)}",
                ),
                text_len=text_len,
                text_hash=text_hash,
            )

        try:
            parsed = json.loads(resp_bytes.decode("utf-8"))
        except Exception:
            return self._record_and_log(
                RouteDecision(
                    route=None,
                    confidence=None,
                    provider=provider,
                    latency_ms=latency_ms,
                    degraded=True,
                    degrade_reason="invalid_json",
                ),
                text_len=text_len,
                text_hash=text_hash,
            )

        route, confidence, degrade_reason = parse_jev_route_response(
            parsed,
            min_confidence=cfg.min_confidence,
        )
        if degrade_reason:
            return self._record_and_log(
                RouteDecision(
                    route=None,
                    confidence=confidence,
                    provider=provider,
                    latency_ms=latency_ms,
                    degraded=True,
                    degrade_reason=degrade_reason,
                ),
                text_len=text_len,
                text_hash=text_hash,
            )

        return self._record_and_log(
            RouteDecision(
                route=route,
                confidence=confidence,
                provider=provider,
                latency_ms=latency_ms,
                degraded=False,
                degrade_reason="",
            ),
            text_len=text_len,
            text_hash=text_hash,
        )
