"""Pure-stdlib local HTTP server for unified LX04/PC Settings, Emotion Orb, and Status Preview."""

from __future__ import annotations

import base64
import json
import mimetypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from lx04_onebot.config import ConfigError, PHONEBOX_RESERVED_PORT
from lx04_onebot.phonebox import (
    build_custom_html_caption_widget_snippet,
    build_custom_html_dsh_pet_widget_snippet,
)
from lx04_onebot.web.runtime import PreviewRuntime
from lx04_onebot.web.expressions import expression_catalog

STATIC_DIR = Path(__file__).resolve().parent / "static"

_EXPLICIT_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".webm": "video/webm",
}


class LX04WebServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], runtime: PreviewRuntime) -> None:
        self.runtime = runtime
        super().__init__(server_address, _RequestHandler)


class _RequestHandler(BaseHTTPRequestHandler):
    server: LX04WebServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-LX04-PIN, X-Play-Host-Speaker")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        *,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        self.end_headers()
        self.wfile.write(data)

    def _handle_dsh_pet_proxy(self, method: str, path: str, query_string: str, body: bytes = b"") -> None:
        rel_path = path[len("/api/dsh-pet/proxy") :] or "/"
        res = self.server.runtime.proxy_dsh_pet(
            method,
            rel_path,
            query_string=query_string,
            body=body,
        )
        self._send_bytes(
            res.status,
            res.body,
            res.content_type,
            cache_control=res.cache_control,
        )

    def _read_raw_body(self, *, max_bytes: int = 6 * 1024 * 1024) -> bytes:
        raw_len = int(self.headers.get("Content-Length", "0") or "0")
        if raw_len <= 0:
            return b""
        if raw_len > max_bytes:
            raise ValueError(f"请求体过大（上限 {max_bytes // (1024 * 1024)}MB）。")
        return self.rfile.read(raw_len)

    def _read_json_body(self) -> dict[str, Any]:
        raw = self._read_raw_body(max_bytes=2 * 1024 * 1024)
        if not raw:
            return {}
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON 请求体必须是对象。")
        return parsed

    def _send_redirect(self, location: str, *, permanent: bool = False) -> None:
        code = HTTPStatus.MOVED_PERMANENTLY if permanent else HTTPStatus.FOUND
        self.send_response(code)
        self._send_cors_headers()
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _serve_file(
        self,
        file_path: Path,
        fallback_ct: str = "application/octet-stream",
        *,
        cache_control: str | None = None,
    ) -> None:
        if not file_path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        suffix = file_path.suffix.lower()
        if suffix in _EXPLICIT_MIME_TYPES:
            content_type = _EXPLICIT_MIME_TYPES[suffix]
        else:
            ct, _ = mimetypes.guess_type(str(file_path))
            content_type = ct or fallback_ct
            if content_type.startswith("text/") or content_type in {
                "application/javascript",
                "application/json",
            }:
                content_type = f"{content_type}; charset=utf-8"
        is_vendor_asset = "vendor" in file_path.parts
        eff_cache = cache_control if cache_control is not None else (
            "public, max-age=3600" if (suffix == ".webm" or is_vendor_asset) else "no-store"
        )
        self._send_bytes(HTTPStatus.OK, file_path.read_bytes(), content_type, cache_control=eff_cache)

    def _resolve_static_path(self, rel_path: str) -> Path | None:
        if not rel_path or "\\" in rel_path or rel_path.startswith("/"):
            return None
        static_root = STATIC_DIR.resolve()
        candidate = (static_root / rel_path).resolve()
        if not candidate.is_relative_to(static_root):
            return None
        return candidate

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        rt = self.server.runtime
        req_host = self.headers.get("Host")

        if path in {"/", "/settings", "/settings/"}:
            self._send_redirect("/phonebox/settings")
            return

        if path in {"/orb", "/orb/", "/status", "/status/"}:
            self._serve_file(STATIC_DIR / "index.html", "text/html")
            return

        if path in {"/phonebox/orb", "/phonebox/orb/"}:
            self._serve_file(STATIC_DIR / "phonebox-orb.html", "text/html")
            return

        if path in {"/phonebox/dsh-pet", "/phonebox/dsh-pet/"}:
            self._serve_file(STATIC_DIR / "phonebox-dsh-pet.html", "text/html")
            return

        if path in {"/phonebox/dsh-pet-widget", "/phonebox/dsh-pet-widget/"}:
            pb = rt.config.phonebox
            pet_id = (query.get("pet") or [pb.dsh_pet_pet_id])[0].strip() or pb.dsh_pet_pet_id
            home_page = (query.get("home") or [pb.home_page])[0].strip() or pb.home_page
            character = (query.get("character") or [pb.dsh_pet_character])[0]
            base_url = rt.resolve_public_base_url(request_host=req_host)
            snippet = build_custom_html_dsh_pet_widget_snippet(
                base_url,
                pet_id=pet_id,
                home_page=home_page,
                background_config=rt._current_desktop_background_dict(),
                character=character,
            )
            doc = (
                "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"UTF-8\" />"
                "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1.0,maximum-scale=1.0,user-scalable=no\" />"
                "<title>老爱桌宠 · dsh-pet Widget</title></head><body>"
                f"{snippet}</body></html>"
            )
            self._send_bytes(HTTPStatus.OK, doc.encode("utf-8"), "text/html; charset=utf-8")
            return

        if path in {"/phonebox/caption-widget", "/phonebox/caption-widget/"}:
            pb = rt.config.phonebox
            home_page = (query.get("home") or [pb.home_page])[0].strip() or pb.home_page
            base_url = rt.resolve_public_base_url(request_host=req_host)
            snippet = build_custom_html_caption_widget_snippet(
                base_url,
                home_page=home_page,
                idle_return_seconds=pb.idle_return_seconds,
                background_config=rt._current_desktop_background_dict(),
            )
            doc = (
                "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"UTF-8\" />"
                "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1.0,maximum-scale=1.0,user-scalable=no\" />"
                "<title>老爱字幕 · Caption Widget</title></head><body>"
                f"{snippet}</body></html>"
            )
            self._send_bytes(HTTPStatus.OK, doc.encode("utf-8"), "text/html; charset=utf-8")
            return

        if path in {"/phonebox/settings", "/phonebox/settings/"}:
            self._serve_file(STATIC_DIR / "phonebox-settings.html", "text/html")
            return

        if path.startswith("/static/"):
            rel = unquote(path[len("/static/"):])
            resolved = self._resolve_static_path(rel)
            if resolved is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid static path"})
                return
            self._serve_file(resolved)
            return

        if path == "/api/settings":
            self._send_json(HTTPStatus.OK, rt.get_basic_settings_payload())
            return

        if path in {"/api/orb/expressions", "/api/orb/expressions/"}:
            self._send_json(HTTPStatus.OK, {"ok": True, "groups": expression_catalog()})
            return

        if path == "/api/orb":
            self._send_json(HTTPStatus.OK, rt.get_orb_snapshot())
            return

        if path == "/api/logs":
            self._send_json(HTTPStatus.OK, {"logs": rt.get_logs()})
            return

        if path == "/api/status":
            self._send_json(HTTPStatus.OK, rt.get_status_dashboard_data())
            return

        if path == "/api/dsh-pet/status":
            self._send_json(HTTPStatus.OK, rt.get_dsh_pet_status(request_host=req_host))
            return

        if path in {"/api/dsh-pet/catalog", "/api/dsh-pet/catalog/"}:
            character = (query.get("character") or [""])[0]
            self._send_json(HTTPStatus.OK, rt.get_pet_animation_catalog(character or None))
            return

        if path in {"/api/proactive/capabilities", "/api/proactive/capabilities/"}:
            self._send_json(HTTPStatus.OK, rt.get_proactive_capabilities())
            return

        if path == "/api/dsh-pet/proxy" or path.startswith("/api/dsh-pet/proxy/"):
            self._handle_dsh_pet_proxy("GET", path, parsed.query)
            return

        if path == "/api/phonebox/status":
            self._send_json(HTTPStatus.OK, rt.get_phonebox_status(request_host=req_host))
            return

        if path == "/api/phonebox/page-json":
            override_base = (query.get("base_url") or [""])[0].strip() or None
            use_url = (query.get("use_url_widget") or ["0"])[0].strip().lower() in {"1", "true", "yes"}
            page_kind = (query.get("page") or ["orb"])[0].strip() or "orb"
            self._send_json(
                HTTPStatus.OK,
                rt.get_phonebox_page_bundle(
                    request_host=req_host,
                    public_base_url=override_base,
                    use_url_widget=use_url,
                    page_kind=page_kind,
                ),
            )
            return

        if path.startswith("/api/audio/") and path.endswith("/spectrum"):
            raw_part = unquote(path[len("/api/audio/") : -len("/spectrum")]).strip("/")
            spec = rt.get_audio_spectrum(raw_part)
            if spec is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Audio spectrum not found"})
                return
            self._send_json(HTTPStatus.OK, spec)
            return

        if path.startswith("/api/audio/"):
            filename = unquote(path[len("/api/audio/"):])
            audio_file = rt.resolve_audio_file(filename)
            if audio_file is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Audio file not found"})
                return
            ct = "audio/mpeg" if audio_file.suffix.lower() == ".mp3" else "audio/wav"
            self._serve_file(audio_file, ct)
            return

        if path == "/api/realtime/session/status":
            self._send_json(HTTPStatus.OK, rt.realtime_host_status())
            return

        if path.startswith("/api/goto/"):
            page = unquote(path[len("/api/goto/") :]).strip("/")
            query = parse_qs(parsed.query or "")
            countdown_raw = (query.get("countdown") or ["0"])[0]
            try:
                countdown = int(countdown_raw)
            except ValueError:
                countdown = 0
            res = rt.phonebox_device_proxy_goto(page, countdown=countdown)
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_GATEWAY
            self._send_json(status, res)
            return

        if path == "/api/realtime/speaker":
            try:
                rate = int((query.get("rate") or ["24000"])[0] or "24000")
                if rate != 24000:
                    raise ValueError("仅支持 rate=24000 的实时下行 PCM。")
                sink = rt.get_realtime_speaker_stream_sink()
                if sink is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "实时语音会话未使用 speaker_stream 下行。"})
                    return
                self.send_response(HTTPStatus.OK)
                self._send_cors_headers()
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                for chunk in rt.iter_realtime_speaker_pcm_stream():
                    if chunk:
                        self.wfile.write(chunk)
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc) or repr(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc) or repr(exc)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}"})

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/dsh-pet/proxy" or path.startswith("/api/dsh-pet/proxy/"):
            self._handle_dsh_pet_proxy("DELETE", path, parsed.query)
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        rt = self.server.runtime

        if path == "/api/dsh-pet/proxy" or path.startswith("/api/dsh-pet/proxy/"):
            try:
                raw_body = self._read_raw_body(max_bytes=64 * 1024)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._handle_dsh_pet_proxy("POST", path, parsed.query, body=raw_body)
            return

        if path.startswith("/api/goto/"):
            page = unquote(path[len("/api/goto/") :]).strip("/")
            query = parse_qs(parsed.query or "")
            countdown_raw = (query.get("countdown") or ["0"])[0]
            try:
                countdown = int(countdown_raw)
            except ValueError:
                countdown = 0
            res = rt.phonebox_device_proxy_goto(page, countdown=countdown)
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_GATEWAY
            self._send_json(status, res)
            return

        if path.startswith("/api/push/"):
            key = unquote(path[len("/api/push/") :]).strip("/")
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            res = rt.phonebox_device_proxy_push(key, body)
            status = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_GATEWAY
            self._send_json(status, res)
            return

        if path == "/api/asr/chat":
            try:
                content_type = (self.headers.get("Content-Type") or "").lower()
                play_host: bool | None = None
                play_hdr = (self.headers.get("X-Play-Host-Speaker") or "").strip().lower()
                if play_hdr in {"true", "1", "yes"}:
                    play_host = True
                elif play_hdr in {"false", "0", "no"}:
                    play_host = False

                if "application/json" in content_type:
                    body = self._read_json_body()
                    b64 = str(body.get("audio_base64", "")).strip()
                    if not b64:
                        raise ValueError("缺少 audio_base64 字段。")
                    wav_bytes = base64.b64decode(b64)
                    if isinstance(body.get("play_on_host_speaker"), bool):
                        play_host = body["play_on_host_speaker"]
                else:
                    wav_bytes = self._read_raw_body(max_bytes=6 * 1024 * 1024)

                res = rt.run_audio_turn(wav_bytes, play_on_host_speaker=play_host)
                self._send_json(HTTPStatus.OK, res)
            except (ConfigError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc) or repr(exc)})
            except TimeoutError as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {
                        "error": str(exc)
                        or "OneBot/AstrBot 回复超时（TimeoutError）。请确认 AstrBot 反向 WS 在线且未卡住。"
                    },
                )
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc) or repr(exc)})
            return

        if path == "/api/realtime/mic":
            try:
                content_type = (self.headers.get("Content-Type") or "").lower()
                query = parse_qs(parsed.query)
                rate = int((query.get("rate") or ["16000"])[0] or "16000")
                channels = int((query.get("channels") or ["1"])[0] or "1")
                codec = (query.get("codec") or ["pcm16"])[0] or "pcm16"
                is_wav = "audio/wav" in content_type or "audio/x-wav" in content_type

                if "application/json" in content_type:
                    body = self._read_json_body()
                    b64 = str(body.get("audio_base64", "")).strip()
                    if not b64:
                        raise ValueError("缺少 audio_base64 字段。")
                    raw_audio = base64.b64decode(b64)
                    rate = int(body.get("sample_rate_hz", rate))
                    channels = int(body.get("channels", channels))
                    codec = str(body.get("codec", codec) or "pcm16")
                    is_wav = bool(body.get("is_wav", is_wav))
                else:
                    raw_audio = self._read_raw_body(max_bytes=6 * 1024 * 1024)

                res = rt.push_realtime_mic_audio(
                    raw_audio,
                    sample_rate_hz=rate,
                    channels=channels,
                    codec=codec,
                    is_wav=is_wav,
                )
                self._send_json(HTTPStatus.OK, res)
            except (ConfigError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc) or repr(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc) or repr(exc)})
            return

        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"无效 JSON：{exc}"})
            return

        pin_header = self.headers.get("X-LX04-PIN") or body.get("pin")

        try:
            if path == "/api/settings":
                res = rt.update_basic_settings(body, provided_pin=pin_header)
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/settings/reset":
                res = rt.reset_basic_settings(provided_pin=pin_header)
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/connection/test":
                res = rt.test_connection()
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/expression-packs/import":
                pack = rt.import_expression_pack(body.get("pack", body))
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "pack": pack, "expression_packs": rt.list_expression_packs()},
                )
                return

            if path == "/api/orb/state":
                state = str(body.get("state", "idle"))
                subtitle = body.get("subtitle")
                user_text = body.get("user_text")
                if user_text is None and "caption_user" in body:
                    user_text = body.get("caption_user")
                clear_captions = bool(body.get("clear_captions", False))
                turn_source = body.get("turn_source")
                audio_url = body.get("audio_url")
                tts_started = body.get("tts_started_at_ms")
                tts_duration = body.get("tts_duration_ms")
                tts_done = bool(body.get("tts_done", False))
                keep_orb = body.get("keep_orb")
                thinking_text = body.get("thinking_text")
                thinking_append = bool(body.get("thinking_append", False))
                thinking_stage = body.get("thinking_stage")
                thinking_detail = body.get("thinking_detail")
                thinking_started = body.get("thinking_started_at_ms")
                snap = rt.set_preview_orb_state(
                    state,
                    subtitle=subtitle if isinstance(subtitle, str) else None,
                    user_text=user_text if isinstance(user_text, str) else None,
                    clear_captions=clear_captions,
                    turn_source=turn_source if isinstance(turn_source, str) else None,
                    audio_url=audio_url if isinstance(audio_url, str) else None,
                    tts_started_at_ms=int(tts_started) if isinstance(tts_started, (int, float)) else None,
                    tts_duration_ms=int(tts_duration) if isinstance(tts_duration, (int, float)) else None,
                    tts_done=tts_done,
                    keep_orb=bool(keep_orb) if isinstance(keep_orb, bool) else None,
                    thinking_text=thinking_text if isinstance(thinking_text, str) else None,
                    thinking_append=thinking_append,
                    thinking_stage=thinking_stage if isinstance(thinking_stage, str) else None,
                    thinking_detail=thinking_detail if isinstance(thinking_detail, str) else None,
                    thinking_started_at_ms=(
                        int(thinking_started) if isinstance(thinking_started, (int, float)) else None
                    ),
                )
                self._send_json(HTTPStatus.OK, snap)
                return

            if path == "/api/orb/expression":
                expression = body.get("expression", "")
                hold_ms = body.get("hold_ms")
                try:
                    snap = rt.set_expression(
                        str(expression or ""),
                        hold_ms=int(hold_ms) if isinstance(hold_ms, (int, float)) else None,
                    )
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, snap)
                return

            if path == "/api/orb/thinking":
                text = str(body.get("text", "") or body.get("thinking_text", "") or "")
                append = bool(body.get("append", True))
                stage = str(body.get("stage", "") or body.get("thinking_stage", "") or "")
                detail = str(body.get("detail", "") or body.get("thinking_detail", "") or "")
                started = body.get("started_at_ms") or body.get("thinking_started_at_ms")
                snap = rt.push_thinking_update(
                    text,
                    append=append,
                    stage=stage,
                    detail=detail,
                    started_at_ms=int(started) if isinstance(started, (int, float)) else None,
                )
                self._send_json(HTTPStatus.OK, snap)
                return

            if path == "/api/orb/tts-done":
                audio_url = body.get("audio_url")
                reason = str(body.get("reason", "tts_done") or "tts_done")
                push_phonebox = bool(body.get("push_phonebox", False))
                snap = rt.mark_tts_done(
                    audio_url=audio_url if isinstance(audio_url, str) else None,
                    reason=reason,
                    push_phonebox=push_phonebox,
                )
                self._send_json(HTTPStatus.OK, snap)
                return

            if path == "/api/orb/turn-complete":
                reason = str(body.get("reason", "agent_done") or "agent_done")
                snap = rt.mark_turn_complete(reason=reason)
                self._send_json(HTTPStatus.OK, snap)
                return

            if path in {"/api/orb/stop", "/api/turn/stop"}:
                reason = str(body.get("reason", "user_stop") or "user_stop")
                push_pb = bool(body.get("push_phonebox", True))
                stop_spk = bool(body.get("stop_speaker", True))
                res = rt.stop_active_turn(
                    reason=reason,
                    push_phonebox=push_pb,
                    stop_speaker=stop_spk,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            # Internal host-assist callbacks invoked ONLY by the Speaker APK (:8876/v1/*).
            # External backends (AstrBot, DSH Tavern, etc.) must call the Speaker APK directly,
            # NOT these internal host-assist endpoints.
            if path == "/api/internal/apk/tts":
                text = str(body.get("text", ""))
                res = rt.synthesize_tts_for_apk(text)
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/internal/apk/orb":
                state = str(body.get("state", "thinking") or "thinking")
                subtitle = body.get("subtitle")
                user_text = body.get("user_text")
                turn_source = body.get("turn_source")
                keep_orb = bool(body.get("keep_orb", True))
                goto_orb = bool(body.get("goto_orb", True))
                audio_url = body.get("audio_url")
                tts_started = body.get("tts_started_at_ms")
                tts_duration = body.get("tts_duration_ms")
                tts_done = bool(body.get("tts_done", False))
                thinking_stage = body.get("thinking_stage")
                thinking_detail = body.get("thinking_detail")
                thinking_text = body.get("thinking_text")
                thinking_started = body.get("thinking_started_at_ms")
                agent_url = body.get("agent_url")
                res = rt.assist_apk_orb(
                    state=state,
                    subtitle=subtitle if isinstance(subtitle, str) else None,
                    user_text=user_text if isinstance(user_text, str) else None,
                    turn_source=turn_source if isinstance(turn_source, str) else "proactive",
                    keep_orb=keep_orb,
                    goto_orb=goto_orb,
                    audio_url=audio_url if isinstance(audio_url, str) else None,
                    tts_started_at_ms=int(tts_started) if isinstance(tts_started, (int, float)) else None,
                    tts_duration_ms=int(tts_duration) if isinstance(tts_duration, (int, float)) else None,
                    tts_done=tts_done,
                    thinking_stage=thinking_stage if isinstance(thinking_stage, str) else None,
                    thinking_detail=thinking_detail if isinstance(thinking_detail, str) else None,
                    thinking_text=thinking_text if isinstance(thinking_text, str) else None,
                    thinking_started_at_ms=(
                        int(thinking_started) if isinstance(thinking_started, (int, float)) else None
                    ),
                    agent_url=agent_url if isinstance(agent_url, str) else None,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/dsh-pet/sync-state":
                res = rt.sync_orb_state_to_dsh_pet(
                    orb_state=body.get("state") if isinstance(body.get("state"), str) else None,
                    subtitle=body.get("subtitle") if isinstance(body.get("subtitle"), str) else None,
                    thinking_stage=body.get("thinking_stage") if isinstance(body.get("thinking_stage"), str) else None,
                    thinking_detail=body.get("thinking_detail") if isinstance(body.get("thinking_detail"), str) else None,
                    force=bool(body.get("force", True)),
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path in {"/api/dsh-pet/anim", "/api/dsh-pet/anim/"}:
                clip = body.get("clip") or body.get("name") or body.get("anim") or ""
                hold_ms = body.get("hold_ms")
                goto_pet = bool(body.get("goto") or body.get("goto_pet") or False)
                agent_url = body.get("agent_url")
                try:
                    res = rt.play_pet_anim(
                        str(clip or ""),
                        hold_ms=int(hold_ms) if isinstance(hold_ms, (int, float)) else None,
                        goto_pet=goto_pet,
                        agent_url=agent_url if isinstance(agent_url, str) else None,
                    )
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, res)
                return

            if path in {"/api/proactive/announce", "/api/proactive/announce/"}:
                hold_ms = body.get("hold_ms")
                keep_orb_raw = body.get("keep_orb")
                try:
                    res = rt.proactive_announce(
                        text=str(body.get("text") or ""),
                        audio_url=body.get("audio_url") if isinstance(body.get("audio_url"), str) else None,
                        clip=(
                            str(body.get("clip") or body.get("anim") or body.get("name") or "").strip() or None
                        ),
                        expression=(
                            str(body.get("expression") or "").strip() or None
                        ),
                        state=(str(body.get("state") or "").strip() or None),
                        keep_orb=bool(keep_orb_raw) if isinstance(keep_orb_raw, bool) else None,
                        goto=bool(body["goto"]) if isinstance(body.get("goto"), bool) else True,
                        source=str(body.get("source") or "proactive"),
                        subtitle=body.get("subtitle") if isinstance(body.get("subtitle"), str) else None,
                        user_text=body.get("user_text") if isinstance(body.get("user_text"), str) else None,
                        hold_ms=int(hold_ms) if isinstance(hold_ms, (int, float)) else None,
                        speak_base_url=(
                            body.get("speak_base_url")
                            if isinstance(body.get("speak_base_url"), str)
                            else None
                        ),
                        host_origin=(
                            body.get("host_origin") if isinstance(body.get("host_origin"), str) else None
                        ),
                        agent_url=body.get("agent_url") if isinstance(body.get("agent_url"), str) else None,
                    )
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, res)
                return

            if path in {"/api/proactive/report", "/api/proactive/report/"}:
                try:
                    res = rt.proactive_report(
                        text=str(body.get("text") or body.get("message") or body.get("result") or ""),
                        clip=(str(body.get("clip") or "").strip() or None),
                        keep_orb=bool(body["keep_orb"]) if isinstance(body.get("keep_orb"), bool) else True,
                        source=str(body.get("source") or "task_done"),
                        speak_base_url=(
                            body.get("speak_base_url")
                            if isinstance(body.get("speak_base_url"), str)
                            else None
                        ),
                        host_origin=(
                            body.get("host_origin") if isinstance(body.get("host_origin"), str) else None
                        ),
                        agent_url=body.get("agent_url") if isinstance(body.get("agent_url"), str) else None,
                    )
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/phonebox/config":
                updated_pb = rt.update_phonebox_config(body)
                self._send_json(HTTPStatus.OK, {"ok": True, "phonebox": updated_pb})
                return

            if path == "/api/phonebox/install":
                req_host = self.headers.get("Host")
                pub_base = body.get("public_base_url")
                if not isinstance(pub_base, str) and isinstance(body.get("lx04_base_url"), str):
                    pub_base = body.get("lx04_base_url")
                res = rt.install_phonebox_page(
                    request_host=req_host,
                    agent_url=body.get("agent_url") if isinstance(body.get("agent_url"), str) else None,
                    public_base_url=pub_base if isinstance(pub_base, str) else None,
                    page_id=body.get("page_id") if isinstance(body.get("page_id"), str) else None,
                    title=body.get("title") if isinstance(body.get("title"), str) else None,
                    icon=body.get("icon") if isinstance(body.get("icon"), str) else None,
                    home_page=body.get("home_page") if isinstance(body.get("home_page"), str) else None,
                    idle_return_seconds=(
                        int(body["idle_return_seconds"])
                        if isinstance(body.get("idle_return_seconds"), (int, float))
                        else None
                    ),
                    use_url_widget=bool(body.get("use_url_widget", False)),
                    include_admin_page=bool(body.get("include_admin_page", True)),
                    target=body.get("target") if isinstance(body.get("target"), str) else None,
                    include_orb_page=(
                        bool(body["include_orb_page"])
                        if isinstance(body.get("include_orb_page"), bool)
                        else None
                    ),
                    include_dsh_pet_page=(
                        bool(body["include_dsh_pet_page"])
                        if isinstance(body.get("include_dsh_pet_page"), bool)
                        else None
                    ),
                    dsh_pet_page_id=(
                        body.get("dsh_pet_page_id") if isinstance(body.get("dsh_pet_page_id"), str) else None
                    ),
                    dsh_pet_title=(
                        body.get("dsh_pet_title") if isinstance(body.get("dsh_pet_title"), str) else None
                    ),
                    dsh_pet_icon=(
                        body.get("dsh_pet_icon") if isinstance(body.get("dsh_pet_icon"), str) else None
                    ),
                    dsh_pet_pet_id=(
                        body.get("dsh_pet_pet_id") if isinstance(body.get("dsh_pet_pet_id"), str) else None
                    ),
                    include_dsh_pet_caption=bool(body.get("include_dsh_pet_caption", False)),
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/phonebox/goto":
                page = str(body.get("page", rt.config.phonebox.home_page))
                countdown = int(body.get("countdown", 0))
                agent_url = body.get("agent_url") if isinstance(body.get("agent_url"), str) else None
                res = rt.phonebox_goto(page, countdown=countdown, agent_url=agent_url)
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/chat":
                text = str(body.get("text", ""))
                sim_lost = bool(body.get("simulate_arbitration_lost", False))
                play_host = body.get("play_on_host_speaker")
                res = rt.run_text_turn(
                    text,
                    simulate_arbitration_lost=sim_lost,
                    play_on_host_speaker=play_host if isinstance(play_host, bool) else None,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/tts/test":
                text = str(body.get("text", "你好，小爱触屏音箱语音播报测试正常。"))
                res = rt.preview_tts_sample(text)
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/early-feedback/filler":
                text = str(body.get("text", ""))
                salt = int(body.get("salt", 0)) if isinstance(body.get("salt"), (int, float)) else 0
                phrase = body.get("phrase")
                res = rt.prepare_early_filler(
                    text,
                    salt=salt,
                    phrase=phrase if isinstance(phrase, str) else None,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/early-feedback/route":
                text = str(body.get("text", ""))
                res = rt.classify_reply_route(text)
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/device/sync-config":
                origin = body.get("service_origin") if isinstance(body.get("service_origin"), str) else ""
                pb_agent = body.get("phonebox_agent_url") if isinstance(body.get("phonebox_agent_url"), str) else ""
                asr_mode = body.get("asr_mode") if isinstance(body.get("asr_mode"), str) else ""
                ui_mode = body.get("ui_mode") if isinstance(body.get("ui_mode"), str) else ""
                wake_ack = body.get("wake_ack_mode") if isinstance(body.get("wake_ack_mode"), str) else ""
                min_settle = body.get("min_settle_ms")
                epoch_floor = body.get("wake_epoch_floor")
                local_wake = body.get("local_wake_enabled")
                res = rt.build_device_sync_config(
                    service_origin=origin,
                    phonebox_agent_url=pb_agent,
                    asr_mode=asr_mode,
                    ui_mode=ui_mode,
                    wake_ack_mode=wake_ack,
                    min_settle_ms=(
                        int(min_settle)
                        if isinstance(min_settle, (int, float)) and not isinstance(min_settle, bool)
                        else None
                    ),
                    wake_epoch_floor=(
                        int(epoch_floor)
                        if isinstance(epoch_floor, (int, float)) and not isinstance(epoch_floor, bool)
                        else 0
                    ),
                    local_wake_enabled=local_wake if isinstance(local_wake, bool) else None,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/device/push-config":
                reason = str(body.get("reason", "api_push") or "api_push")
                res = rt.push_device_config_sync(reason=reason)
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/realtime/device/duplex-bootstrap":
                origin = body.get("service_origin") if isinstance(body.get("service_origin"), str) else ""
                res = rt.build_device_duplex_bootstrap(service_origin=origin)
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/realtime/device/telemetry":
                client_ip = ""
                try:
                    if isinstance(self.client_address, tuple) and self.client_address:
                        client_ip = str(self.client_address[0] or "")
                except Exception:
                    client_ip = ""
                res = rt.ingest_device_native_telemetry(
                    body if isinstance(body, dict) else {},
                    client_ip=client_ip,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/realtime/session/start":
                idle_sec = body.get("idle_timeout_seconds")
                think_sec = body.get("thinking_delay_seconds")
                play_host = body.get("play_on_host_speaker")
                device_handoff = bool(body.get("device_handoff", False))
                device_native_duplex = bool(body.get("device_native_duplex", False))
                playback_sink_mode = body.get("playback_sink")
                device_serial = body.get("device_serial")
                service_origin = body.get("service_origin")
                close_on_idle = body.get("close_on_idle_timeout")
                no_input_sec = body.get("no_input_timeout_seconds")
                res = rt.start_realtime_host_session(
                    idle_timeout_seconds=float(idle_sec) if isinstance(idle_sec, (int, float)) else None,
                    thinking_delay_seconds=float(think_sec) if isinstance(think_sec, (int, float)) else None,
                    play_on_host_speaker=play_host if isinstance(play_host, bool) else None,
                    device_handoff=device_handoff,
                    device_native_duplex=device_native_duplex,
                    playback_sink_mode=playback_sink_mode if isinstance(playback_sink_mode, str) else None,
                    device_serial=device_serial if isinstance(device_serial, str) else None,
                    service_origin=service_origin if isinstance(service_origin, str) else None,
                    close_on_idle_timeout=close_on_idle if isinstance(close_on_idle, bool) else None,
                    no_input_timeout_seconds=(
                        float(no_input_sec)
                        if isinstance(no_input_sec, (int, float)) and not isinstance(no_input_sec, bool)
                        else None
                    ),
                    request_host=self.headers.get("Host"),
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/realtime/session/stop":
                res = rt.stop_realtime_host_session()
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/realtime/session/commit":
                res = rt.commit_realtime_input_audio()
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/realtime/session/user_text":
                # Retired. Path B realtime used this to inject official ASR finals.
                # The user turn is continuous microphone PCM. Kept so a stale bridge
                # cannot put words into the model by accident.
                self._send_json(
                    HTTPStatus.GONE,
                    {
                        "ok": False,
                        "deprecated": True,
                        "submitted": False,
                        "duplicate": False,
                        "error": (
                            "official ASR text is not a realtime user turn; "
                            "continuous microphone PCM is the uplink"
                        ),
                    },
                )
                return

            if path == "/api/realtime/session/interrupt":
                res = rt.interrupt_realtime_host_session()
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/realtime/session/text":
                text = str(body.get("text", ""))
                emit_audio = bool(body.get("emit_audio", False))
                res = rt.submit_realtime_host_text(text, emit_audio=emit_audio)
                self._send_json(HTTPStatus.OK, res)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}"})
        except PermissionError as exc:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc) or repr(exc)})
        except (ConfigError, ValueError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc) or repr(exc)})
        except TimeoutError as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {
                    "error": str(exc)
                    or "OneBot/AstrBot 回复超时（TimeoutError）。请确认 AstrBot 反向 WS 在线且未卡住。"
                },
            )
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc) or repr(exc)})


def create_web_server(
    runtime: PreviewRuntime,
    *,
    host: str | None = None,
    port: int | None = None,
) -> LX04WebServer:
    """Create a bound LX04WebServer instance (useful for both CLI and automated tests)."""
    bind_host = host or runtime.config.web.host
    bind_port = runtime.config.web.port if port is None else port
    return LX04WebServer((bind_host, bind_port), runtime)


def run_web_server(
    runtime: PreviewRuntime,
    *,
    host: str | None = None,
    port: int | None = None,
    block: bool = True,
) -> LX04WebServer | None:
    """Start serving the unified Settings / Emotion Orb / Status Preview UI until Ctrl+C.

    When ``block`` is false, the caller owns ``serve_forever`` and shutdown.
    """
    server = create_web_server(runtime, host=host, port=port)
    actual_host, actual_port = server.server_address
    base = f"http://{actual_host}:{actual_port}"
    print(f"lx04-onebot 本地 Web 预览与管理服务已启动：{base}")
    if actual_port == PHONEBOX_RESERVED_PORT:
        print(
            f"  [警告] 端口 {PHONEBOX_RESERVED_PORT} 通常由官方 PhoneBox 电脑管理页占用，"
            "建议改用 --port 8875 避免冲突！"
        )
    print(f"  - PhoneBox 表情球页面（音箱侧）         : {base}/phonebox/orb")
    print(f"  - PhoneBox 自托管桌宠页预览             : {base}/phonebox/dsh-pet")
    print(f"  - PhoneBox 电脑管理页配置面板           : {base}/phonebox/settings")
    print(f"  - 配置向导（/ 与 /settings 自动跳转）   : {base}/phonebox/settings")
    print(f"  - 表情球 & 文字->OneBot->TTS 联调预览   : {base}/orb")
    print(f"  - 额度与编码状态看板（额外能力预览）    : {base}/status")
    if not block:
        print("托盘图标已接管：单击托盘图标打开配置，右键可打开日志、登录自启或退出。")
        return server
    print("按 Ctrl+C 停止服务。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭服务...")
    finally:
        server.server_close()
        runtime.close()
    return None
