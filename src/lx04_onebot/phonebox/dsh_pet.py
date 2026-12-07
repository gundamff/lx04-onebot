"""dsh-pet adapter: state mapping, strict LAN reverse proxy, and PhoneBox 12x6 widget builders.

Upstream project (NOT vendored):
- Repository : https://github.com/PC2005-cloud/dsh-pet
- Code license : MIT
- Default character assets license : CC BY-NC-SA 4.0 (attribution required, non-commercial)

Design invariants:
- Never vendors dsh-pet source code or animation assets into lx04-onebot.
- Upstream dsh-pet runs locally on the host (default http://127.0.0.1:3080, loopback only);
  lx04-onebot (:8875) exposes a strict allowlisted LAN reverse proxy for the LX04 WebView.
- Never exposes dsh-pet's chat, whisper, todo, balance, config-write, shutdown, or voice/TTS
  endpoints to the speaker (prevents double voice and protects local-only admin/credential APIs).
- Maps lx04-onebot orb states (idle/listening/thinking/speaking/error) to dsh-pet's official
  /dsh-pet-7340/work-status (+ idempotent /wake) contract.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from lx04_onebot.phonebox.client import (
    DEFAULT_ORB_IDLE_RETURN_SECONDS,
    _MD_TO_PLAIN_JS,
    _clean_base_url,
)
from lx04_onebot.text import markdown_to_speaker_plain

DSH_PET_REPO_URL = "https://github.com/PC2005-cloud/dsh-pet"
DSH_PET_API_PREFIX = "/dsh-pet-7340"

DEFAULT_DSH_PET_PAGE_ID = "laoai-dsh-pet"
DEFAULT_DSH_PET_PAGE_TITLE = "老爱桌宠"
DEFAULT_DSH_PET_PAGE_ICON = "🐾"
DEFAULT_DSH_PET_UPSTREAM_URL = "http://127.0.0.1:3080"
DEFAULT_DSH_PET_ID = "main"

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
) -> str:
    """Build a resizable PhoneBox Custom HTML widget hosting one dsh-pet stage via :8875 LAN proxy.

    - Strictly muted (<video muted playsinline autoplay>) so dsh-pet never double-speaks over LX04 TTS.
    - Single lightweight video element for 512MB LX04 RAM stability; responsive to any 12x6 grid size.
    - Maps lx04-onebot orb states to dsh-pet work-status animations, with touch bounce/click feedback
      and a clean offline fallback when local dsh-pet is not running.
    """
    base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
    base_js = json.dumps(base)
    pet_js = json.dumps((pet_id or DEFAULT_DSH_PET_ID).strip() or DEFAULT_DSH_PET_ID)
    home_js = json.dumps((home_page or "home").strip() or "home")
    return f"""<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: 100%; height: 100%; background: transparent; color: #f4f6fb; overflow: hidden; font-family: "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", system-ui, sans-serif; -webkit-tap-highlight-color: transparent; user-select: none; }}
  .pet-wrap {{ position: relative; width: 100%; height: 100%; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 6px; background: radial-gradient(circle at 50% 56%, rgba(56,189,248,.10) 0%, rgba(0,0,0,0) 68%); border-radius: 14px; transition: background .25s ease; }}
  .pet-wrap.st-listening {{ background: radial-gradient(circle at 50% 56%, rgba(52,211,153,.20) 0%, rgba(0,0,0,0) 70%); }}
  .pet-wrap.st-thinking {{ background: radial-gradient(circle at 50% 56%, rgba(167,139,250,.22) 0%, rgba(0,0,0,0) 70%); }}
  .pet-wrap.st-speaking {{ background: radial-gradient(circle at 50% 56%, rgba(56,189,248,.22) 0%, rgba(0,0,0,0) 70%); }}
  .pet-wrap.st-error {{ background: radial-gradient(circle at 50% 56%, rgba(251,113,133,.22) 0%, rgba(0,0,0,0) 70%); }}
  .pet-stage {{ position: relative; width: 100%; height: 100%; flex: 1 1 auto; min-height: 0; display: flex; align-items: center; justify-content: center; cursor: pointer; }}
  .pet-video {{ max-width: 100%; max-height: 100%; width: 100%; height: 100%; object-fit: contain; pointer-events: none; transition: transform .18s cubic-bezier(.22,1,.36,1); }}
  .pet-stage.is-bouncing .pet-video {{ transform: scale(1.07, 0.92); }}
  .pet-stage.is-mirrored .pet-video {{ transform: scaleX(-1); }}
  .pet-badge {{ position: absolute; left: 8px; bottom: 6px; z-index: 5; display: inline-flex; align-items: center; gap: 5px; padding: 2px 8px; border-radius: 999px; font-size: 10.5px; line-height: 1.3; background: rgba(15,23,42,.66); border: 1px solid rgba(148,163,184,.24); color: #cbd5e1; max-width: calc(100% - 16px); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .pet-dot {{ width: 6px; height: 6px; border-radius: 50%; flex: 0 0 auto; background: #94a3b8; }}
  .pet-wrap.st-listening .pet-dot {{ background: #34d399; }}
  .pet-wrap.st-thinking .pet-dot {{ background: #a78bfa; }}
  .pet-wrap.st-speaking .pet-dot {{ background: #38bdf8; }}
  .pet-wrap.st-error .pet-dot {{ background: #fb7185; }}
  .pet-offline {{ display: none; flex-direction: column; align-items: center; justify-content: center; text-align: center; padding: 12px; gap: 6px; width: 100%; height: 100%; }}
  .pet-wrap.is-offline .pet-video {{ display: none; }}
  .pet-wrap.is-offline .pet-offline {{ display: flex; }}
  .pet-offline-icon {{ width: 56px; height: 56px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 26px; background: rgba(15,23,42,.72); border: 1.5px solid rgba(56,189,248,.4); }}
  .pet-offline-title {{ font-size: 13px; font-weight: 600; color: #e2e8f0; }}
  .pet-offline-sub {{ font-size: 11px; color: #94a3b8; line-height: 1.4; max-width: 240px; }}
</style>
<div class="pet-wrap st-idle is-offline" id="petWrap" data-orb-state="idle" data-dsh-pet-status="connecting">
  <div class="pet-stage" id="petStage" role="button" tabindex="0" aria-label="dsh-pet 桌宠">
    <video class="pet-video" id="petVideo" muted playsinline autoplay loop preload="auto"></video>
    <div class="pet-offline" id="petOffline">
      <div class="pet-offline-icon" aria-hidden="true">🐾</div>
      <div class="pet-offline-title" id="petOfflineTitle">正在连接 dsh-pet…</div>
      <div class="pet-offline-sub" id="petOfflineSub">请在宿主机运行 dsh-pet-standalone（仅监听 127.0.0.1），由 :8875 代理给音箱</div>
    </div>
  </div>
  <div class="pet-badge" id="petBadge"><span class="pet-dot"></span><span id="petStatusText">待机中</span></div>
</div>
<script>
(function () {{
  "use strict";
  var BASE = {base_js};
  var PET_ID = {pet_js};
  var HOME = {home_js};
  var PROXY = BASE + "/api/dsh-pet/proxy/dsh-pet-7340";

  var DEFAULT_WORK_STATUS = [
    "工作状态-思考冒泡",
    "工作状态-忙碌点按",
    "工作状态-清点归档",
    "工作状态-原地踱步张望",
    "工作状态-雀跃庆祝",
    "工作状态-垂头叹气冒汗"
  ];
  var TIER_TO_INDEX = {{ thinking: 0, working: 1, result: 2, waiting: 3, success: 4, error: 5 }};
  var STATE_LABELS = {{ idle: "待机中", listening: "聆听中…", thinking: "思考中…", speaking: "播报中", error: "出错了" }};

  var wrap = document.getElementById("petWrap");
  var stage = document.getElementById("petStage");
  var video = document.getElementById("petVideo");
  var statusText = document.getElementById("petStatusText");
  var offlineTitle = document.getElementById("petOfflineTitle");
  var offlineSub = document.getElementById("petOfflineSub");

  var assetRoot = "main";
  var animPools = {{
    idle: ["待机呼吸休闲"],
    clicks: ["点击回应-开心跃动", "点击回应-元气挥手"],
    workStatus: DEFAULT_WORK_STATUS.slice()
  }};
  var curOrbState = "idle";
  var curThinkStage = "";
  var curAnimName = "";
  var oneShotPlaying = false;
  var lastSeq = 0;
  var lastPetCounter = 0;
  var configLoaded = false;
  var retryConfigAfter = 0;

  if (video) {{
    video.muted = true;
    video.volume = 0;
  }}

  function setOnline(ok, msg) {{
    if (!wrap) return;
    wrap.classList.toggle("is-offline", !ok);
    wrap.setAttribute("data-dsh-pet-status", ok ? "online" : "offline");
    if (!ok && offlineTitle && msg) offlineTitle.textContent = msg;
  }}

  function mapOrbStateToTier(orbState, thinkingStage) {{
    var st = String(orbState || "idle").toLowerCase();
    var tg = String(thinkingStage || "").toLowerCase();
    if (st === "listening") return "waiting";
    if (st === "thinking") return tg === "synthesizing" ? "working" : "thinking";
    if (st === "speaking") return "success";
    if (st === "error") return "error";
    return null;
  }}

  function pickAnimationForState(orbState, thinkingStage) {{
    var tier = mapOrbStateToTier(orbState, thinkingStage);
    if (tier && TIER_TO_INDEX[tier] !== undefined) {{
      var idx = TIER_TO_INDEX[tier];
      var ws = animPools.workStatus || DEFAULT_WORK_STATUS;
      if (ws[idx]) return String(ws[idx]);
    }}
    var idlePool = animPools.idle && animPools.idle.length ? animPools.idle : ["待机呼吸休闲"];
    return String(idlePool[0]);
  }}

  function thumbUrl(name) {{
    return PROXY + "/thumb/" + encodeURIComponent(assetRoot || "main") + "/" + encodeURIComponent(name + ".webm");
  }}

  function playAnimation(name, opts) {{
    if (!video || !name) return;
    opts = opts || {{}};
    var loop = opts.loop !== false;
    var force = !!opts.force;
    if (!force && curAnimName === name && video.loop === loop) return;
    curAnimName = name;
    video.muted = true;
    video.volume = 0;
    video.loop = loop;
    var src = thumbUrl(name);
    if (video.getAttribute("data-src") !== src) {{
      video.setAttribute("data-src", src);
      video.src = src;
    }}
    var p = video.play();
    if (p && typeof p.catch === "function") {{
      p.catch(function () {{}});
    }}
  }}

  if (video) {{
    video.addEventListener("loadeddata", function () {{
      setOnline(true);
    }});
    video.addEventListener("error", function () {{
      setOnline(false, "dsh-pet 动画素材未就绪");
      retryConfigAfter = Date.now() + 5000;
    }});
    video.addEventListener("ended", function () {{
      if (oneShotPlaying) {{
        oneShotPlaying = false;
        playAnimation(pickAnimationForState(curOrbState, curThinkStage), {{ loop: true, force: true }});
      }}
    }});
  }}

  function extractPoolsFromConfig(cfg) {{
    if (!cfg || typeof cfg !== "object") return;
    var entryKey = "main";
    var entry = cfg.main || null;
    var keys = Object.keys(cfg);
    for (var i = 0; i < keys.length; i++) {{
      var k = keys[i];
      var item = cfg[k];
      if (item && Array.isArray(item.pets)) {{
        for (var j = 0; j < item.pets.length; j++) {{
          if (item.pets[j] && String(item.pets[j].id) === PET_ID) {{
            entryKey = k;
            entry = item;
            break;
          }}
        }}
      }}
    }}
    assetRoot = entryKey || "main";
    if (!entry && keys.length) entry = cfg[keys[0]];
    if (entry && entry.animations) {{
      var a = entry.animations;
      if (Array.isArray(a.idle) && a.idle.length) animPools.idle = a.idle.slice();
      if (Array.isArray(a.clicks) && a.clicks.length) animPools.clicks = a.clicks.slice();
      if (a.events && Array.isArray(a.events.workStatus) && a.events.workStatus.length) {{
        animPools.workStatus = a.events.workStatus.slice();
      }}
    }}
  }}

  function loadConfig() {{
    return fetch(PROXY + "/config")
      .then(function (r) {{
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      }})
      .then(function (cfg) {{
        if (cfg && cfg.ok === false) throw new Error(cfg.error || "config error");
        extractPoolsFromConfig(cfg);
        configLoaded = true;
        setOnline(true);
        playAnimation(pickAnimationForState(curOrbState, curThinkStage), {{ loop: true, force: !curAnimName }});
      }})
      .catch(function () {{
        configLoaded = false;
        retryConfigAfter = Date.now() + 5000;
        setOnline(false, "dsh-pet 未连接");
        if (offlineSub) offlineSub.textContent = "请在电脑端运行 dsh-pet-standalone（127.0.0.1），:8875 会自动代理";
      }});
  }}

  function applyOrbSnap(s) {{
    if (!s || typeof s !== "object") return;
    var seq = Number(s.state_seq) || 0;
    if (seq > 0 && lastSeq > 0 && seq < lastSeq && (lastSeq - seq) < 50) return;
    if (seq > 0) lastSeq = seq;
    if (s.phonebox && s.phonebox.home_page) HOME = String(s.phonebox.home_page);

    var st = String(s.orb_state || "idle").toLowerCase();
    var tg = String(s.thinking_stage || "").toLowerCase();
    curOrbState = st;
    curThinkStage = tg;

    if (wrap) {{
      wrap.className = "pet-wrap st-" + st + (wrap.classList.contains("is-offline") ? " is-offline" : "");
      wrap.setAttribute("data-orb-state", st);
    }}
    if (statusText) {{
      var lbl = STATE_LABELS[st] || st;
      if (st === "thinking" && tg === "synthesizing") lbl = "合成语音…";
      statusText.textContent = lbl;
    }}
    if (!oneShotPlaying && configLoaded) {{
      playAnimation(pickAnimationForState(st, tg), {{ loop: true }});
    }}
  }}

  if (stage) {{
    stage.addEventListener("click", function () {{
      stage.classList.add("is-bouncing");
      setTimeout(function () {{ stage.classList.remove("is-bouncing"); }}, 220);
      if (configLoaded && animPools.clicks && animPools.clicks.length) {{
        var pick = animPools.clicks[Math.floor(Math.random() * animPools.clicks.length)];
        if (pick) {{
          oneShotPlaying = true;
          playAnimation(String(pick), {{ loop: false, force: true }});
        }}
      }} else if (!configLoaded) {{
        loadConfig();
      }}
    }});
  }}

  function pollOrb() {{
    fetch(BASE + "/api/orb")
      .then(function (r) {{ return r.ok ? r.json() : null; }})
      .then(applyOrbSnap)
      .catch(function () {{}});
  }}

  function pollDshState() {{
    if (!configLoaded) {{
      if (Date.now() >= retryConfigAfter) loadConfig();
      return;
    }}
    fetch(PROXY + "/state")
      .then(function (r) {{ return r.ok ? r.json() : null; }})
      .then(function (st) {{
        if (!st || typeof st !== "object" || st.ok === false) return;
        setOnline(true);
        var c = Number(st.counter) || 0;
        if (c === lastPetCounter) return;
        var prevCounter = lastPetCounter;
        lastPetCounter = c;
        if (prevCounter === 0) return;
        var petEntry = st.pets && st.pets[PET_ID];
        if (petEntry && petEntry.anim && petEntry.anim.data && petEntry.anim.data.name) {{
          var facing = petEntry.anim.data.facing;
          if (stage && facing) stage.classList.toggle("is-mirrored", facing === "right");
          oneShotPlaying = true;
          playAnimation(String(petEntry.anim.data.name), {{ loop: false, force: true }});
        }}
      }})
      .catch(function () {{
        setOnline(false, "dsh-pet 已断开");
        configLoaded = false;
        retryConfigAfter = Date.now() + 5000;
      }});
  }}

  window.Lx04DshPetWidget = {{
    applyOrbSnap: applyOrbSnap,
    mapOrbStateToTier: mapOrbStateToTier,
    pickAnimationForState: pickAnimationForState,
    loadConfig: loadConfig
  }};

  if (window.phonebox && typeof window.phonebox.on === "function") {{
    window.phonebox.on("push", function (p) {{ if (p && p.laoai) applyOrbSnap(p.laoai); }});
  }}

  loadConfig();
  pollOrb();
  setInterval(pollOrb, 500);
  setInterval(pollDshState, 2000);
}})();
</script>"""


def build_custom_html_caption_widget_snippet(
    lx04_base_url: str,
    *,
    home_page: str = "home",
    idle_return_seconds: int = DEFAULT_ORB_IDLE_RETURN_SECONDS,
) -> str:
    """Build a resizable PhoneBox Custom HTML caption + 5-band PCM spectrum + home-return widget.

    Paired with the dsh-pet stage widget in PhoneBox's 12x6 grid (movable/resizable by the user).
    Uses the same Markdown stripping and keep_orb/tts_active safe goHome() guards as laoai-orb.
    """
    base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
    base_js = json.dumps(base)
    home_js = json.dumps((home_page or "home").strip() or "home")
    idle_ms = (
        max(3000, int(idle_return_seconds) * 1000)
        if idle_return_seconds > 0
        else DEFAULT_ORB_IDLE_RETURN_SECONDS * 1000
    )
    return f"""<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: 100%; height: 100%; background: transparent; color: #f4f6fb; overflow: hidden; font-family: "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", system-ui, sans-serif; -webkit-tap-highlight-color: transparent; user-select: none; }}
  .cap-wrap {{ position: relative; width: 100%; height: 100%; display: flex; flex-direction: column; padding: 10px 12px; gap: 6px; background: rgba(7,11,20,.78); border: 1px solid rgba(148,163,184,.18); border-radius: 14px; }}
  .cap-top {{ flex: 0 0 auto; display: flex; align-items: center; justify-content: space-between; gap: 8px; }}
  .cap-pill {{ display: inline-flex; align-items: center; gap: 6px; padding: 2px 9px; border-radius: 999px; font-size: 11.5px; font-weight: 600; background: rgba(30,41,59,.85); border: 1px solid rgba(148,163,184,.26); color: #e2e8f0; }}
  .cap-dot {{ width: 7px; height: 7px; border-radius: 50%; background: #94a3b8; }}
  .cap-wrap.st-listening .cap-dot {{ background: #34d399; }}
  .cap-wrap.st-thinking .cap-dot {{ background: #a78bfa; }}
  .cap-wrap.st-speaking .cap-dot {{ background: #38bdf8; }}
  .cap-wrap.st-error .cap-dot {{ background: #fb7185; }}
  .cap-top-right {{ display: flex; align-items: center; gap: 8px; }}
  .cap-wave {{ display: flex; align-items: center; height: 22px; gap: 3px; opacity: .2; transition: opacity .15s ease; }}
  .cap-wave.is-active {{ opacity: 1; }}
  .cwbar {{ display: block; width: 4px; height: 20px; border-radius: 999px; background: linear-gradient(180deg, #38bdf8, #4ade80); transform-origin: center center; transform: scaleY(0.18); }}
  .cap-home {{ border: 1px solid rgba(148,163,184,.24); background: rgba(15,23,42,.68); color: #cbd5e1; border-radius: 999px; padding: 2px 9px; font-size: 10.5px; cursor: pointer; }}
  .cap-q {{ flex: 0 0 auto; font-size: 12.5px; line-height: 1.38; color: #6ee7b7; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-height: 22px; }}
  .cap-q.collapsed {{ opacity: 0; max-height: 0; overflow: hidden; margin: 0; }}
  .cap-think {{ display: none; flex: 1 1 auto; min-height: 0; flex-direction: column; gap: 5px; }}
  .cap-wrap.st-thinking .cap-think {{ display: flex; }}
  .cap-wrap.st-thinking .cap-a-box {{ display: none; }}
  .cap-tbar {{ position: relative; width: 100%; height: 3px; border-radius: 999px; background: rgba(148,163,184,.2); overflow: hidden; flex: 0 0 auto; }}
  .cap-tfill {{ position: absolute; top: 0; left: 0; height: 100%; width: 38%; border-radius: 999px; background: linear-gradient(90deg, #a78bfa, #38bdf8, #34d399); animation: ctbar 1.5s ease-in-out infinite; }}
  .cap-tbar.stage-synth .cap-tfill {{ animation: none; width: 84%; }}
  .cap-tscroll {{ flex: 1 1 auto; min-height: 0; overflow-y: auto; font-size: 12.5px; line-height: 1.42; color: #cbd5e1; white-space: pre-wrap; word-break: break-word; }}
  .cap-a-box {{ flex: 1 1 auto; min-height: 0; overflow-y: auto; -webkit-overflow-scrolling: touch; padding-right: 4px; }}
  .cap-a {{ font-size: 15px; line-height: 1.45; color: #f8fafc; white-space: pre-wrap; word-break: break-word; }}
  .cap-a-box::-webkit-scrollbar, .cap-tscroll::-webkit-scrollbar {{ width: 3px; }}
  .cap-a-box::-webkit-scrollbar-thumb, .cap-tscroll::-webkit-scrollbar-thumb {{ background: rgba(148,163,184,.28); border-radius: 999px; }}
  @media (max-height: 180px) {{
    .cap-wrap {{ padding: 6px 10px; gap: 4px; }}
    .cap-a {{ font-size: 13.5px; line-height: 1.36; }}
  }}
  @keyframes ctbar {{ 0% {{ left: -38%; }} 100% {{ left: 100%; }} }}
</style>
<div class="cap-wrap st-idle" id="cw" data-orb-state="idle">
  <div class="cap-top">
    <span class="cap-pill"><span class="cap-dot"></span><span id="cstate">待机中</span><span id="celapsed" style="color:#94a3b8;font-weight:400;"></span></span>
    <div class="cap-top-right">
      <div class="cap-wave" id="cwave" data-wave-active="false" aria-hidden="true">
        <span class="cwbar"></span><span class="cwbar"></span><span class="cwbar"></span><span class="cwbar"></span><span class="cwbar"></span>
      </div>
      <button class="cap-home" id="chome" type="button">待机</button>
    </div>
  </div>
  <div class="cap-q collapsed" id="cq"></div>
  <div class="cap-think" id="cthink">
    <div class="cap-tbar" id="ctbar"><div class="cap-tfill"></div></div>
    <div class="cap-tscroll" id="ctscroll">已收到问题，正在等待助手思考回复…</div>
  </div>
  <div class="cap-a-box" id="cabox"><div class="cap-a" id="ca">唤醒后这里会显示字幕与播报进度</div></div>
</div>
<script>
(function () {{
  "use strict";
  var BASE = {base_js};
  var HOME = {home_js};
  var IDLE_MS = {idle_ms};
  var LABELS = {{ idle: "待机中", listening: "聆听中…", thinking: "思考中…", speaking: "播报中", error: "出错了" }};

  var cw = document.getElementById("cw"), cstate = document.getElementById("cstate"), celapsed = document.getElementById("celapsed");
  var cwave = document.getElementById("cwave"), bars = cwave ? cwave.querySelectorAll(".cwbar") : [];
  var cq = document.getElementById("cq"), ctbar = document.getElementById("ctbar"), ctscroll = document.getElementById("ctscroll");
  var cabox = document.getElementById("cabox"), ca = document.getElementById("ca");

  var lastAi = "", lastThink = "", lastAudio = "", spec = null, specStart = 0, ttsDurMs = 0;
  var ttsActive = false, keepOrbActive = false, thinkStage = "", thinkDetail = "", thinkStartMs = 0;
  var lastSeq = 0, lastState = "idle", smoothed = [0, 0, 0, 0, 0];
  var returnTimer = null, userScrollUntil = 0, scrollStartAt = 0, scrollLastTick = 0;

{_MD_TO_PLAIN_JS}

  function goHome() {{
    clearTimeout(returnTimer);
    returnTimer = null;
    try {{ if (window.phonebox && typeof window.phonebox.goto === "function") {{ window.phonebox.goto(HOME); return; }} }} catch (_) {{}}
    fetch(BASE + "/api/phonebox/goto", {{ method: "POST", headers: {{ "Content-Type": "application/json" }}, body: JSON.stringify({{ page: HOME, countdown: 0 }}) }}).catch(function () {{}});
  }}
  document.getElementById("chome").addEventListener("click", goHome);
  ["touchstart", "wheel", "pointerdown"].forEach(function (ev) {{
    cabox.addEventListener(ev, function () {{ userScrollUntil = Date.now() + 8000; }}, {{ passive: true }});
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

  function loadSpectrum(url, startedMs) {{
    if (!url) return;
    specStart = startedMs || Date.now();
    if (url === lastAudio && spec) return;
    lastAudio = url;
    spec = null;
    fetch(BASE + url).then(function (r) {{ return r.ok ? r.json() : null; }}).then(function (d) {{
      if (d && d.frames && lastAudio === url) {{
        spec = d;
        if (d.duration_ms && !ttsDurMs) ttsDurMs = d.duration_ms;
      }}
    }}).catch(function () {{}});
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

    if (lastState === "thinking" && celapsed) {{
      var sec = thinkStartMs > 0 ? Math.max(0, Math.floor((nowMs - thinkStartMs) / 1000)) : 0;
      celapsed.textContent = sec > 0 ? (" " + sec + "s") : "";
    }} else if (celapsed && celapsed.textContent) {{
      celapsed.textContent = "";
    }}

    if (lastState !== "thinking" && lastAi && nowMs >= scrollStartAt && nowMs > userScrollUntil) {{
      var maxScroll = cabox.scrollHeight - cabox.clientHeight;
      if (maxScroll > 3 && scrollLastTick > 0 && cabox.scrollTop < maxScroll) {{
        var dt = Math.min(0.1, (nowMs - scrollLastTick) / 1000);
        var speed = 26;
        if (ttsDurMs > 2500) {{
          speed = Math.max(18, Math.min(64, maxScroll / Math.max(2.0, (ttsDurMs - 1400) / 1000)));
        }}
        cabox.scrollTop = Math.min(maxScroll, cabox.scrollTop + speed * dt);
      }}
      scrollLastTick = nowMs;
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
    if (s.phonebox && s.phonebox.home_page) HOME = String(s.phonebox.home_page);
    cw.className = "cap-wrap st-" + st;
    cw.setAttribute("data-orb-state", st);

    if (st === "listening" || st === "thinking" || st === "speaking" || ttsActive || keepOrbActive) {{
      clearTimeout(returnTimer);
      returnTimer = null;
    }}

    var u = mdToPlain(s.caption_user || s.user_text || "");
    var ai = st === "thinking" ? "" : mdToPlain(s.caption_ai || s.subtitle || "");
    cq.textContent = u;
    cq.classList.toggle("collapsed", !u);

    if (st === "thinking") {{
      thinkStage = (s.thinking_stage || "waiting_agent").trim();
      thinkDetail = mdToPlain(s.thinking_detail || "");
      var ts = Number(s.thinking_started_at_ms) || 0;
      if (ts > 0) thinkStartMs = ts;
      else if (prev !== "thinking" || thinkStartMs <= 0) thinkStartMs = Date.now();
      var isSynth = thinkStage === "synthesizing";
      ctbar.className = "cap-tbar" + (isSynth ? " stage-synth" : "");
      cstate.textContent = isSynth ? (thinkDetail || "正在合成语音…") : (thinkDetail || LABELS.thinking);
      var th = mdToPlain(s.thinking_text || "");
      if (th !== lastThink) {{
        lastThink = th;
        ctscroll.textContent = th || (isSynth ? "文本已就绪，正在生成自然语音播报…" : "已收到问题，正在等待助手思考回复…");
        ctscroll.scrollTop = ctscroll.scrollHeight;
      }}
    }} else {{
      cstate.textContent = LABELS[st] || st;
      lastThink = "";
      thinkStartMs = 0;
      if (ai !== lastAi) {{
        lastAi = ai;
        ca.textContent = ai || (st === "listening" ? "请说话…" : "待机中");
        cabox.scrollTop = 0;
        scrollStartAt = Date.now() + 1200;
        scrollLastTick = 0;
      }}
    }}

    if (st === "speaking" && s.audio_spectrum_url) {{
      ttsDurMs = Number(s.tts_duration_ms) || ttsDurMs;
      loadSpectrum(s.audio_spectrum_url, Number(s.tts_started_at_ms) || Date.now());
    }} else if (st !== "speaking") {{
      resetBars();
      if (prev === "speaking" && st === "idle" && !ttsActive && !keepOrbActive) {{
        clearTimeout(returnTimer);
        returnTimer = setTimeout(function () {{
          if (lastState !== "idle" || ttsActive || keepOrbActive) return;
          if (Date.now() < userScrollUntil) return;
          goHome();
        }}, Math.min(2500, IDLE_MS));
      }}
    }}
  }}

  window.Lx04CaptionWidget = {{ applySnap: applySnap, goHome: goHome, mdToPlain: mdToPlain }};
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
    include_caption_widget: bool = True,
) -> dict[str, Any]:
    """Build an official PhoneBox 12x6 Page with resizable dsh-pet + caption/spectrum widgets.

    Default grid layout (12x6):
      - Pet stage widget    : x=0, y=0, w=6, h=6 (resizable & movable in PhoneBox editor)
      - Caption/wave widget : x=6, y=0, w=6, h=6 (optional; can be moved, resized, or replaced)
    """
    base = _clean_base_url(lx04_base_url, "http://127.0.0.1:8875")
    eff_page_id = (page_id or DEFAULT_DSH_PET_PAGE_ID).strip() or DEFAULT_DSH_PET_PAGE_ID
    eff_pet_id = (pet_id or DEFAULT_DSH_PET_ID).strip() or DEFAULT_DSH_PET_ID
    safe_home = urllib.parse.quote((home_page or "home").strip() or "home", safe="")
    safe_pet = urllib.parse.quote(eff_pet_id, safe="")

    pet_widget_url = f"{base}/phonebox/dsh-pet-widget?pet={safe_pet}&home={safe_home}"
    caption_widget_url = f"{base}/phonebox/caption-widget?home={safe_home}"

    pet_html = build_custom_html_dsh_pet_widget_snippet(
        base,
        pet_id=eff_pet_id,
        home_page=home_page,
    )
    widgets: list[dict[str, Any]] = [
        {
            "id": f"{eff_page_id}-pet",
            "type": "html",
            "x": 0,
            "y": 0,
            "w": 6,
            "h": 6,
            "options": {
                "url": pet_widget_url if use_url_widget else "",
                "html": pet_html,
                "transparent": True,
            },
        }
    ]
    if include_caption_widget:
        caption_html = build_custom_html_caption_widget_snippet(
            base,
            home_page=home_page,
            idle_return_seconds=idle_return_seconds,
        )
        widgets.append(
            {
                "id": f"{eff_page_id}-caption",
                "type": "html",
                "x": 6,
                "y": 0,
                "w": 6,
                "h": 6,
                "options": {
                    "url": caption_widget_url if use_url_widget else "",
                    "html": caption_html,
                    "transparent": True,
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
    include_caption_widget: bool = True,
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
                home_page=home_page,
                idle_return_seconds=idle_return_seconds,
                use_url_widget=use_url_widget,
                include_caption_widget=include_caption_widget,
            )
        ],
    }
