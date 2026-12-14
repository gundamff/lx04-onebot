"""Thin stdlib HTTP client for the Speaker APK proactive announcement API (:8876).

Architectural note:
- The public contract lives on the LX04 Speaker APK (`io.github.gundamff.lx04onebot`,
  product name "老爱桌面"), listening on LAN port 8876 by default (never :8765 or :8875).
- AstrBot, DSH Tavern, or any other PC backend can call the Speaker APK directly over HTTP
  (via curl, aiohttp, httpx, or this small helper). This module does NOT replace the APK
  contract — it simply wraps calls to `http://<speaker-lan-ip>:8876/v1/*`.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from typing import Any

DEFAULT_SPEAKER_APK_PORT = 8876


def normalize_speaker_base_url(speaker_url: str, *, default_port: int = DEFAULT_SPEAKER_APK_PORT) -> str:
    raw = (speaker_url or "").strip()
    if not raw:
        raise ValueError("speaker_url is required (e.g. http://192.168.31.80:8876)")
    if not raw.startswith(("http://", "https://")):
        raw = f"http://{raw}"
    trimmed = raw.rstrip("/")
    scheme_sep = trimmed.find("://")
    authority = trimmed[scheme_sep + 3 :]
    if "/" in authority:
        authority = authority.split("/", 1)[0]
    if ":" not in authority:
        trimmed = f"{trimmed[: scheme_sep + 3]}{authority}:{default_port}"
    else:
        trimmed = f"{trimmed[: scheme_sep + 3]}{authority}"
    return trimmed


class SpeakerApkClient:
    """Thin client calling the Speaker APK's public LAN HTTP endpoints (/v1/*)."""

    def __init__(self, speaker_url: str, *, timeout: float = 70.0) -> None:
        self.base_url = normalize_speaker_base_url(speaker_url)
        self.timeout = float(timeout)

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = None
        headers: dict[str, str] = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                parsed = json.loads(raw) if raw else {}
                return parsed if isinstance(parsed, dict) else {"ok": True, "data": parsed}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace").strip()
            detail = body or str(exc)
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict):
                    detail = str(parsed.get("detail") or parsed.get("error") or detail)
            except Exception:
                pass
            raise RuntimeError(f"Speaker APK HTTP {exc.code} on {method} {path}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Speaker APK unreachable at {self.base_url}: {exc.reason}") from exc

    def health(self) -> dict[str, Any]:
        return self._request_json("GET", "/v1/health")

    def show_orb(
        self,
        *,
        state: str = "thinking",
        subtitle: str | None = None,
        user_text: str | None = None,
        thinking_detail: str | None = None,
        keep_orb: bool = True,
        source: str = "proactive",
        host_origin: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "state": state,
            "keep_orb": bool(keep_orb),
            "source": source,
        }
        if subtitle is not None:
            payload["subtitle"] = subtitle
        if user_text is not None:
            payload["user_text"] = user_text
        if thinking_detail is not None:
            payload["thinking_detail"] = thinking_detail
        if host_origin:
            payload["host_origin"] = host_origin
        return self._request_json("POST", "/v1/show-orb", payload)

    def speak(
        self,
        text: str = "",
        *,
        audio_url: str | None = None,
        reply_text: str | None = None,
        user_text: str | None = None,
        subtitle: str | None = None,
        keep_orb: bool = True,
        state: str | None = None,
        source: str = "proactive",
        thinking_detail: str | None = None,
        host_origin: str | None = None,
    ) -> dict[str, Any]:
        if not (text or "").strip() and not (audio_url or "").strip():
            raise ValueError("Either text or audio_url must be provided")
        payload: dict[str, Any] = {
            "keep_orb": bool(keep_orb),
            "source": source,
        }
        if text:
            payload["text"] = text
        if audio_url:
            payload["audio_url"] = audio_url
        if reply_text is not None:
            payload["reply_text"] = reply_text
        if subtitle is not None:
            payload["subtitle"] = subtitle
        if user_text is not None:
            payload["user_text"] = user_text
        if state:
            payload["state"] = state
        if thinking_detail is not None:
            payload["thinking_detail"] = thinking_detail
        if host_origin:
            payload["host_origin"] = host_origin
        return self._request_json("POST", "/v1/speak", payload)

    def stop(self) -> dict[str, Any]:
        return self._request_json("POST", "/v1/stop", {})

    def stop_realtime_duplex(self, *, mic_epoch: int = 0) -> dict[str, Any]:
        """Stop on-device Doubao duplex capture/playback (Mode 3 device_native_duplex)."""
        return self._request_json(
            "POST",
            "/v1/realtime-duplex/stop",
            {"mic_epoch": int(mic_epoch)},
        )

    def sync_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Push synced runtime/realtime config to the Speaker APK (POST /v1/config/sync)."""
        return self._request_json("POST", "/v1/config/sync", payload)

    def config_status(self) -> dict[str, Any]:
        """Read secret-free synced config status from the Speaker APK (GET /v1/config)."""
        return self._request_json("GET", "/v1/config")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Call the LX04 Speaker APK proactive HTTP API (default port 8876)."
    )
    parser.add_argument(
        "--speaker",
        default="http://192.168.31.80:8876",
        help="Speaker APK LAN base URL (default: http://192.168.31.80:8876)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="GET /v1/health")

    p_orb = sub.add_parser("show-orb", help="POST /v1/show-orb")
    p_orb.add_argument("--state", default="thinking", choices=("idle", "listening", "thinking", "speaking", "error"))
    p_orb.add_argument("--subtitle", default=None)
    p_orb.add_argument("--user-text", default=None)
    p_orb.add_argument("--no-keep-orb", action="store_true")

    p_spk = sub.add_parser("speak", help="POST /v1/speak")
    p_spk.add_argument("text", nargs="?", default="", help="Text to synthesize & speak")
    p_spk.add_argument("--audio-url", default=None, help="Pre-synthesized audio HTTP URL")
    p_spk.add_argument("--reply-text", default=None)
    p_spk.add_argument("--user-text", default=None)
    p_spk.add_argument("--state", default=None, choices=("thinking", "speaking"))
    p_spk.add_argument("--no-keep-orb", action="store_true")
    p_spk.add_argument("--source", default="proactive")

    sub.add_parser("stop", help="POST /v1/stop")

    args = parser.parse_args(argv)
    client = SpeakerApkClient(args.speaker)
    if args.cmd == "health":
        res = client.health()
    elif args.cmd == "show-orb":
        res = client.show_orb(
            state=args.state,
            subtitle=args.subtitle,
            user_text=args.user_text,
            keep_orb=not args.no_keep_orb,
        )
    elif args.cmd == "speak":
        res = client.speak(
            args.text,
            audio_url=args.audio_url,
            reply_text=args.reply_text,
            user_text=args.user_text,
            keep_orb=not args.no_keep_orb,
            state=args.state,
            source=args.source,
        )
    else:
        res = client.stop()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
