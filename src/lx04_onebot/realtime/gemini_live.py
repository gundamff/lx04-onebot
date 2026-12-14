"""Mode 3 bidirectional realtime voice adapter for Google Gemini Live API (AI Studio / Developer API)."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from lx04_onebot.config import ConfigError, RealtimeVoiceConfig
from lx04_onebot.realtime.base import (
    RealtimeAudioChunk,
    RealtimeEvent,
    RealtimeSessionInfo,
    RealtimeVoiceBackend,
)

DEFAULT_GEMINI_LIVE_ENDPOINT = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
FALLBACK_GEMINI_LIVE_V1ALPHA_ENDPOINT = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContent"
)
DEFAULT_GEMINI_LIVE_MODEL = "models/gemini-2.5-flash-native-audio-preview-12-2025"
FALLBACK_GEMINI_LIVE_MODEL = "models/gemini-2.5-flash-native-audio-preview-09-2025"
DEFAULT_OUTPUT_SAMPLE_RATE_HZ = 24000

_RATE_RE = re.compile(r"rate=(\d+)", re.IGNORECASE)
_KEY_QUERY_RE = re.compile(r"([?&]key=)[^&\s\"']+", re.IGNORECASE)


def _import_websockets() -> Any:
    try:
        import websockets
    except ImportError as exc:
        raise RuntimeError(
            "Gemini Live Mode 3 adapter requires the optional 'websockets' dependency. "
            "Install it with: pip install 'lx04-onebot[ws]' (or pip install 'websockets>=12')."
        ) from exc
    return websockets


def _normalize_model_name(raw: str) -> str:
    cleaned = (raw or "").strip()
    if not cleaned:
        return DEFAULT_GEMINI_LIVE_MODEL
    if cleaned.startswith("models/"):
        return cleaned
    return f"models/{cleaned}"


def _scrub_url_key(url: str) -> str:
    """Remove any 'key' query parameter so API keys never appear in describe() or logs."""
    parts = urlsplit(url)
    if not parts.query:
        return url
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() != "key"]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment))


def _is_placeholder_endpoint(url: str) -> bool:
    cleaned = (url or "").strip()
    if not cleaned:
        return True
    lower = cleaned.lower()
    return (
        lower == "loopback://local"
        or "<realtime_backend_host>" in lower
        or lower.startswith("loopback://")
    )


def _redact_secret(text: str, secret: str | None) -> str:
    sanitized = text
    if secret:
        sanitized = sanitized.replace(secret, "[REDACTED]")
        encoded = quote(secret, safe="")
        if encoded != secret:
            sanitized = sanitized.replace(encoded, "[REDACTED]")
    sanitized = _KEY_QUERY_RE.sub(r"\1[REDACTED]", sanitized)
    return sanitized


def _parse_pcm_sample_rate(mime_type: str, default: int = DEFAULT_OUTPUT_SAMPLE_RATE_HZ) -> int:
    match = _RATE_RE.search(mime_type or "")
    if match:
        try:
            rate = int(match.group(1))
            if rate > 0:
                return rate
        except ValueError:
            pass
    return default


def _decode_ws_json(raw: str | bytes | bytearray) -> dict[str, Any] | None:
    if isinstance(raw, (bytes, bytearray)):
        text = raw.decode("utf-8", errors="replace")
    else:
        text = str(raw)
    text = text.strip()
    if not text:
        return None
    parsed = json.loads(text)
    return parsed if isinstance(parsed, dict) else None


class GeminiLiveRealtimeBackend(RealtimeVoiceBackend):
    """Bidirectional Mode 3 realtime voice adapter targeting Gemini Developer API (BidiGenerateContent).

    Protocol notes:
    - Connects to ``v1beta`` BidiGenerateContent WebSocket with ``?key=<api_key>`` (falls back to
      configured alternate model / ``v1alpha`` endpoint if handshake fails on defaults).
    - Sends ``{"setup": ...}`` as the first client frame and waits for ``setupComplete``.
    - Streams 16 kHz mono PCM16 frames via ``realtimeInput.audio`` (or ``mediaChunks`` when
      ``audio_wire_mode="mediaChunks"``).
    - ``interrupt()`` sends ``{"clientContent": {"turnComplete": True}}`` as a safe barge-in /
      turn-flush signal compatible with server automatic VAD.
    """

    IMPLEMENTED: bool = True

    def __init__(
        self,
        config: RealtimeVoiceConfig,
        *,
        secrets_file: Path | None = None,
        connect_fn: Callable[..., Any] | None = None,
        handshake_timeout: float = 15.0,
        audio_wire_mode: str = "audio",
        enable_fallback: bool = True,
    ) -> None:
        self._config = config
        self._secrets_file = secrets_file
        self._connect_fn = connect_fn
        self._handshake_timeout = handshake_timeout
        self._audio_wire_mode = audio_wire_mode
        self._enable_fallback = enable_fallback

        self._custom_endpoint = not _is_placeholder_endpoint(config.endpoint_url)
        self._endpoint_url = (
            _scrub_url_key(config.endpoint_url.strip())
            if self._custom_endpoint
            else DEFAULT_GEMINI_LIVE_ENDPOINT
        )
        self._custom_model = bool((config.model or "").strip())
        self._active_model = _normalize_model_name(config.model)

        self._ws: Any = None
        self._connected = False
        self._closed = False
        self._queue: asyncio.Queue[RealtimeEvent | None] = asyncio.Queue()
        self._recv_task: asyncio.Task[None] | None = None
        self._api_key_in_session: str | None = None

    @property
    def provider_name(self) -> str:
        return "gemini_live"

    @property
    def active_model(self) -> str:
        return self._active_model

    @property
    def active_endpoint_url(self) -> str:
        return self._endpoint_url

    def _resolve_key(self) -> str | None:
        return self._config.resolve_api_key(secrets_file=self._secrets_file)

    async def describe(self) -> RealtimeSessionInfo:
        has_key = bool(self._resolve_key())
        return RealtimeSessionInfo(
            provider="gemini_live",
            endpoint_url=self._endpoint_url,
            implemented=True,
            connected=self._connected,
            has_api_key=has_key,
            handoff_after_xiaoai_wake=self._config.handoff_after_xiaoai_wake,
            detail=(
                f"Gemini Live BidiGenerateContent adapter ready (model={self._active_model}; "
                f"key={'configured' if has_key else 'missing'})."
            ),
        )

    def build_system_prompt_payload(self) -> dict[str, Any]:
        """Map provider-agnostic ``system_prompt`` to Gemini Live ``setup.systemInstruction``."""
        prompt = self.session_options.system_prompt
        if not prompt:
            return {}
        return {
            "systemInstruction": {
                "parts": [
                    {
                        "text": prompt,
                    }
                ]
            }
        }

    def build_setup_payload(self, model: str | None = None) -> dict[str, Any]:
        """Build the first client setup message required by Gemini Live."""
        target_model = _normalize_model_name(model if model is not None else self._active_model)
        gen_config: dict[str, Any] = {
            "responseModalities": ["AUDIO"],
        }
        voice = (self._config.voice or "").strip()
        if voice and voice.lower() != "default":
            gen_config["speechConfig"] = {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {
                        "voiceName": voice,
                    }
                }
            }
        setup_obj: dict[str, Any] = {
            "model": target_model,
            "generationConfig": gen_config,
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
        }
        setup_obj.update(self.build_system_prompt_payload())
        return {
            "setup": setup_obj,
        }

    def _build_ws_url_with_key(self, endpoint_url: str, api_key: str) -> str:
        clean = _scrub_url_key(endpoint_url)
        sep = "&" if "?" in clean else "?"
        return f"{clean}{sep}key={quote(api_key, safe='')}"

    def _candidate_attempts(self) -> list[tuple[str, str]]:
        attempts: list[tuple[str, str]] = [(self._endpoint_url, self._active_model)]
        if not self._enable_fallback:
            return attempts
        if not self._custom_model and self._active_model != FALLBACK_GEMINI_LIVE_MODEL:
            attempts.append((self._endpoint_url, FALLBACK_GEMINI_LIVE_MODEL))
        if not self._custom_endpoint and self._endpoint_url != FALLBACK_GEMINI_LIVE_V1ALPHA_ENDPOINT:
            attempts.append((FALLBACK_GEMINI_LIVE_V1ALPHA_ENDPOINT, self._active_model))
        return attempts

    async def _connect_ws(self, ws_url: str) -> Any:
        if self._connect_fn is not None:
            result = self._connect_fn(ws_url)
            if asyncio.iscoroutine(result):
                return await result
            if hasattr(result, "__aenter__"):
                return await result.__aenter__()
            return result
        websockets = _import_websockets()
        return await websockets.connect(
            ws_url,
            open_timeout=self._handshake_timeout,
            close_timeout=5.0,
            max_size=None,
        )

    async def _attempt_open(self, endpoint_url: str, model: str, api_key: str) -> Any:
        ws_url = self._build_ws_url_with_key(endpoint_url, api_key)
        ws = await self._connect_ws(ws_url)
        try:
            setup_payload = self.build_setup_payload(model=model)
            await ws.send(json.dumps(setup_payload, ensure_ascii=False))
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._handshake_timeout
            buffered_events: list[RealtimeEvent] = []
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Timed out waiting for Gemini Live setupComplete after {self._handshake_timeout:.1f}s."
                    )
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                msg = _decode_ws_json(raw)
                if not msg:
                    continue
                if "error" in msg:
                    err = msg["error"]
                    err_text = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                    raise RuntimeError(f"Gemini Live setup error: {_redact_secret(err_text, api_key)}")
                if "setupComplete" in msg:
                    self._endpoint_url = _scrub_url_key(endpoint_url)
                    self._active_model = _normalize_model_name(model)
                    await self._queue.put(
                        RealtimeEvent(
                            kind="session_ready",
                            text="gemini_live setupComplete",
                            metadata={
                                "provider": "gemini_live",
                                "model": self._active_model,
                                "endpoint_url": self._endpoint_url,
                            },
                        )
                    )
                    for ev in buffered_events:
                        await self._queue.put(ev)
                    return ws
                buffered_events.extend(self.parse_server_message(msg))
        except Exception:
            await self._safe_close_ws(ws)
            raise

    async def open_session(self) -> None:
        if self._connected and self._ws is not None:
            return
        api_key = self._resolve_key()
        if not api_key:
            raise ConfigError(
                "Missing Gemini Live API key. Set LX04_GEMINI_LIVE_API_KEY / GEMINI_API_KEY "
                "(or api_key_env override), or add 'gemini_live_api_key' to config/secrets.local.json."
            )

        self._queue = asyncio.Queue()
        self._closed = False
        self._api_key_in_session = api_key

        last_exc: Exception | None = None
        for endpoint_url, model in self._candidate_attempts():
            try:
                ws = await self._attempt_open(endpoint_url, model, api_key)
                self._ws = ws
                self._connected = True
                self._recv_task = asyncio.create_task(self._recv_loop(), name="gemini-live-recv")
                return
            except Exception as exc:
                last_exc = exc

        detail = _redact_secret(f"{type(last_exc).__name__}: {last_exc}", api_key) if last_exc else "unknown error"
        raise RuntimeError(f"Failed to open Gemini Live session: {detail}") from None

    async def send_audio(self, chunk: RealtimeAudioChunk) -> None:
        if not self._connected or self._ws is None:
            raise RuntimeError("gemini_live session is not open")
        rate = chunk.sample_rate_hz or 16000
        mime_type = f"audio/pcm;rate={rate}"
        encoded = base64.b64encode(chunk.data).decode("ascii")
        if self._audio_wire_mode == "mediaChunks":
            payload: dict[str, Any] = {
                "realtimeInput": {
                    "mediaChunks": [
                        {
                            "mimeType": mime_type,
                            "data": encoded,
                        }
                    ]
                }
            }
        else:
            payload = {
                "realtimeInput": {
                    "audio": {
                        "data": encoded,
                        "mimeType": mime_type,
                    }
                }
            }
        await self._ws.send(json.dumps(payload, ensure_ascii=False))

    async def interrupt(self) -> None:
        """Signal barge-in interruption to Gemini Live (no-op if session is closed)."""
        if not self._connected or self._ws is None:
            return
        payload = {"clientContent": {"turnComplete": True}}
        await self._ws.send(json.dumps(payload, ensure_ascii=False))

    def parse_server_message(self, payload: dict[str, Any]) -> list[RealtimeEvent]:
        """Map a decoded Gemini Live server JSON message into normalized RealtimeEvent objects."""
        events: list[RealtimeEvent] = []
        if "setupComplete" in payload:
            events.append(
                RealtimeEvent(
                    kind="session_ready",
                    text="gemini_live setupComplete",
                    metadata={
                        "provider": "gemini_live",
                        "model": self._active_model,
                    },
                )
            )

        server_content = payload.get("serverContent")
        if isinstance(server_content, dict):
            if server_content.get("interrupted"):
                events.append(
                    RealtimeEvent(
                        kind="interrupted",
                        text="barge-in",
                        metadata={"provider": "gemini_live"},
                    )
                )

            input_tx = server_content.get("inputTranscription")
            if isinstance(input_tx, dict):
                tx_text = str(input_tx.get("text") or "")
                if tx_text:
                    events.append(
                        RealtimeEvent(
                            kind="user_transcript",
                            text=tx_text,
                            metadata={
                                "provider": "gemini_live",
                                "finished": bool(input_tx.get("finished", False)),
                            },
                        )
                    )

            output_tx = server_content.get("outputTranscription")
            if isinstance(output_tx, dict):
                out_text = str(output_tx.get("text") or "")
                if out_text:
                    events.append(
                        RealtimeEvent(
                            kind="assistant_text",
                            text=out_text,
                            metadata={
                                "provider": "gemini_live",
                                "transcription": True,
                                "finished": bool(output_tx.get("finished", False)),
                            },
                        )
                    )

            model_turn = server_content.get("modelTurn")
            if isinstance(model_turn, dict):
                parts = model_turn.get("parts")
                if isinstance(parts, list):
                    for part in parts:
                        if not isinstance(part, dict):
                            continue
                        part_text = part.get("text")
                        if isinstance(part_text, str) and part_text:
                            events.append(
                                RealtimeEvent(
                                    kind="assistant_text",
                                    text=part_text,
                                    metadata={"provider": "gemini_live"},
                                )
                            )
                        inline = part.get("inlineData")
                        if isinstance(inline, dict) and inline.get("data"):
                            mime_type = str(inline.get("mimeType") or "audio/pcm;rate=24000")
                            rate = _parse_pcm_sample_rate(mime_type, DEFAULT_OUTPUT_SAMPLE_RATE_HZ)
                            codec = "pcm16" if "pcm" in mime_type.lower() else mime_type
                            raw_audio = base64.b64decode(str(inline["data"]))
                            events.append(
                                RealtimeEvent(
                                    kind="assistant_audio",
                                    text="",
                                    audio=RealtimeAudioChunk(
                                        data=raw_audio,
                                        sample_rate_hz=rate,
                                        channels=1,
                                        codec=codec,
                                    ),
                                    metadata={
                                        "provider": "gemini_live",
                                        "mime_type": mime_type,
                                        "sample_rate_hz": rate,
                                    },
                                )
                            )

            if server_content.get("turnComplete"):
                events.append(
                    RealtimeEvent(
                        kind="turn_complete",
                        text="",
                        metadata={"provider": "gemini_live"},
                    )
                )

        tool_call = payload.get("toolCall")
        if isinstance(tool_call, dict):
            fn_calls = tool_call.get("functionCalls")
            if isinstance(fn_calls, list):
                for fc in fn_calls:
                    if not isinstance(fc, dict):
                        continue
                    fn_name = str(fc.get("name") or "").strip()
                    if not fn_name:
                        continue
                    args_obj = fc.get("args")
                    if isinstance(args_obj, dict):
                        args_dict = dict(args_obj)
                        raw_args = json.dumps(args_dict, ensure_ascii=False)
                    elif isinstance(args_obj, str):
                        raw_args = args_obj
                        try:
                            parsed = json.loads(args_obj) if args_obj.strip() else {}
                            args_dict = parsed if isinstance(parsed, dict) else {"value": parsed}
                        except json.JSONDecodeError:
                            args_dict = {}
                    else:
                        args_dict = {}
                        raw_args = ""
                    events.append(
                        RealtimeEvent(
                            kind="tool_call",
                            text=fn_name,
                            metadata={
                                "provider": "gemini_live",
                                "event_type": "toolCall",
                                "call_id": str(fc.get("id") or ""),
                                "name": fn_name,
                                "arguments": args_dict,
                                "raw_arguments": raw_args,
                            },
                        )
                    )

        if "goAway" in payload:
            events.append(
                RealtimeEvent(
                    kind="session_closing",
                    text="goAway",
                    metadata={"provider": "gemini_live", "go_away": payload["goAway"]},
                )
            )

        if "error" in payload:
            err = payload["error"]
            err_text = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            events.append(
                RealtimeEvent(
                    kind="error",
                    text=_redact_secret(err_text, self._api_key_in_session),
                    metadata={"provider": "gemini_live"},
                )
            )

        return events

    async def _recv_loop(self) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            while self._connected and self._ws is ws:
                raw = await ws.recv()
                msg = _decode_ws_json(raw)
                if not msg:
                    continue
                for ev in self.parse_server_message(msg):
                    await self._queue.put(ev)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._closed:
                msg = _redact_secret(f"{type(exc).__name__}: {exc}", self._api_key_in_session)
                # Normal websocket close ends the stream cleanly without fabricating an error
                if "ConnectionClosedOK" not in type(exc).__name__ and "StopAsyncIteration" not in type(exc).__name__:
                    await self._queue.put(
                        RealtimeEvent(
                            kind="error",
                            text=msg,
                            metadata={"provider": "gemini_live"},
                        )
                    )
        finally:
            self._connected = False
            await self._queue.put(None)

    async def receive_events(self) -> AsyncIterator[RealtimeEvent]:
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item

    async def _safe_close_ws(self, ws: Any) -> None:
        if ws is None:
            return
        try:
            close_fn = getattr(ws, "close", None)
            if close_fn is not None:
                res = close_fn()
                if asyncio.iscoroutine(res):
                    await res
        except Exception:
            pass

    async def close_session(self) -> None:
        was_connected = self._connected or self._ws is not None
        self._closed = True
        self._connected = False

        task = self._recv_task
        self._recv_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        ws = self._ws
        self._ws = None
        await self._safe_close_ws(ws)

        if was_connected:
            await self._queue.put(
                RealtimeEvent(kind="session_closed", text="gemini_live closed", metadata={"provider": "gemini_live"})
            )
            await self._queue.put(None)
        self._api_key_in_session = None
