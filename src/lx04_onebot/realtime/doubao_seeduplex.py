"""Mode 3 bidirectional realtime voice adapter for Volcengine Doubao Seeduplex (Realtime Dialogue v3)."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import os
import re
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from lx04_onebot.config import ConfigError, RealtimeVoiceConfig, _read_local_secret
from lx04_onebot.outbound_proxy import connect_outbound_websocket
from lx04_onebot.realtime.base import (
    RealtimeAudioChunk,
    RealtimeEvent,
    RealtimeSessionInfo,
    RealtimeVoiceBackend,
)

DEFAULT_DOUBAO_SEEDUPLEX_ENDPOINT = "wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue"
DEFAULT_DOUBAO_SEEDUPLEX_MODEL = "1.2.6.1"
DEFAULT_DOUBAO_SEEDUPLEX_VOICE = "zh_female_vv_jupiter_bigtts"
DEFAULT_DOUBAO_INPUT_SAMPLE_RATE_HZ = 16000
DEFAULT_DOUBAO_OUTPUT_FORMAT = "pcm_s16le"
DEFAULT_DOUBAO_OUTPUT_SAMPLE_RATE_HZ = 24000
DEFAULT_DOUBAO_LEGACY_RESOURCE_ID = "volc.speech.dialog"

_HEADER_SECRET_RE = re.compile(
    r"(X-Api-(?:Key|Access-Key)\s*[:=]\s*)[^\s,;\"']+",
    re.IGNORECASE,
)


def _import_websockets() -> Any:
    try:
        import websockets
    except ImportError as exc:
        raise RuntimeError(
            "Doubao Seeduplex Mode 3 adapter requires the optional 'websockets' dependency. "
            "Install it with: pip install 'lx04-onebot[ws]' (or pip install 'websockets>=12')."
        ) from exc
    return websockets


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


def _resolve_optional_secret(
    env_names: tuple[str, ...],
    local_keys: tuple[str, ...],
    secrets_file: Path | None = None,
) -> str | None:
    for env_name in env_names:
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    for local_key in local_keys:
        val = _read_local_secret(local_key, secrets_file=secrets_file)
        if val:
            return val
    return None


def _redact_secrets(text: str, secrets: tuple[str | None, ...]) -> str:
    sanitized = text
    for secret in secrets:
        if secret:
            sanitized = sanitized.replace(secret, "[REDACTED]")
    sanitized = _HEADER_SECRET_RE.sub(r"\1[REDACTED]", sanitized)
    return sanitized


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


class DoubaoSeeduplexRealtimeBackend(RealtimeVoiceBackend):
    """Bidirectional Mode 3 realtime voice adapter for Volcengine Doubao Seeduplex v3.

    Protocol notes:
    - Connects to ``wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue`` with
      ``X-Api-Key`` header (new Volcengine console). Optional legacy headers (``X-Api-App-ID``,
      ``X-Api-Access-Key``, ``X-Api-Resource-Id``) are only attached when explicitly configured
      in environment variables or ``config/secrets.local.json`` and are never fabricated.
    - Sends ``session.create`` on open (model ``1.2.6.1``, input PCM 16 kHz, output
      ``pcm_s16le`` 24 kHz, default public voice ``zh_female_vv_jupiter_bigtts``,
      and ``session.instructions`` mapped from provider-agnostic ``system_prompt`` when set).
    - Streams microphone frames with ``input_audio_buffer.append`` (base64 PCM16).
    - ``interrupt()`` sends ``response.cancel`` (no-op if closed).
    - ``close_session()`` sends ``session.close``, waits briefly for ack, and closes cleanly.
    """

    IMPLEMENTED: bool = True

    def __init__(
        self,
        config: RealtimeVoiceConfig,
        *,
        secrets_file: Path | None = None,
        connect_fn: Callable[..., Any] | None = None,
        handshake_timeout: float = 15.0,
        close_ack_timeout: float = 1.0,
    ) -> None:
        self._config = config
        self._secrets_file = secrets_file
        self._connect_fn = connect_fn
        self._handshake_timeout = handshake_timeout
        self._close_ack_timeout = close_ack_timeout

        self._endpoint_url = (
            config.endpoint_url.strip()
            if not _is_placeholder_endpoint(config.endpoint_url)
            else DEFAULT_DOUBAO_SEEDUPLEX_ENDPOINT
        )
        self._active_model = (config.model or "").strip() or DEFAULT_DOUBAO_SEEDUPLEX_MODEL
        voice = (config.voice or "").strip()
        self._active_voice = (
            voice if (voice and voice.lower() != "default") else DEFAULT_DOUBAO_SEEDUPLEX_VOICE
        )
        self._output_format = DEFAULT_DOUBAO_OUTPUT_FORMAT
        self._output_sample_rate_hz = DEFAULT_DOUBAO_OUTPUT_SAMPLE_RATE_HZ
        self._output_codec = "pcm16" if self._output_format.startswith("pcm") else self._output_format

        self._ws: Any = None
        self._connected = False
        self._closed = False
        self._session_id: str = ""
        self._queue: asyncio.Queue[RealtimeEvent | None] = asyncio.Queue()
        self._recv_task: asyncio.Task[None] | None = None
        self._close_ack_event: asyncio.Event | None = None
        self._session_secrets: tuple[str | None, ...] = ()

    @property
    def provider_name(self) -> str:
        return "doubao_seeduplex"

    @property
    def active_model(self) -> str:
        return self._active_model

    @property
    def active_voice(self) -> str:
        return self._active_voice

    @property
    def session_id(self) -> str:
        return self._session_id

    def _resolve_key(self) -> str | None:
        return self._config.resolve_api_key(secrets_file=self._secrets_file)

    def _resolve_optional_legacy_fields(self) -> tuple[str | None, str | None, str | None]:
        app_id = _resolve_optional_secret(
            ("LX04_DOUBAO_APP_ID", "VOLCENGINE_APP_ID"),
            ("doubao_app_id", "volcengine_app_id"),
            secrets_file=self._secrets_file,
        )
        access_key = _resolve_optional_secret(
            ("LX04_DOUBAO_ACCESS_KEY", "VOLCENGINE_ACCESS_KEY"),
            ("doubao_access_key", "volcengine_access_key"),
            secrets_file=self._secrets_file,
        )
        resource_id = _resolve_optional_secret(
            ("LX04_DOUBAO_RESOURCE_ID", "VOLCENGINE_RESOURCE_ID"),
            ("doubao_resource_id", "volcengine_resource_id"),
            secrets_file=self._secrets_file,
        )
        return app_id, access_key, resource_id

    def build_auth_headers(self, api_key: str) -> dict[str, str]:
        """Build WebSocket handshake headers (never log the returned dict directly)."""
        headers: dict[str, str] = {
            "X-Api-Key": api_key,
            "X-Api-Connect-Id": str(uuid.uuid4()),
        }
        app_id, access_key, resource_id = self._resolve_optional_legacy_fields()
        if app_id:
            headers["X-Api-App-ID"] = app_id
        if access_key:
            headers["X-Api-Access-Key"] = access_key
        if resource_id:
            headers["X-Api-Resource-Id"] = resource_id
        elif app_id and access_key:
            headers["X-Api-Resource-Id"] = DEFAULT_DOUBAO_LEGACY_RESOURCE_ID
        return headers

    def build_system_prompt_payload(self) -> dict[str, Any]:
        """Map provider-agnostic ``system_prompt`` to Doubao Seeduplex ``session.instructions``."""
        prompt = self.session_options.system_prompt
        if not prompt:
            return {}
        return {"instructions": prompt}

    def build_session_create_payload(self) -> dict[str, Any]:
        """Build the initial ``session.create`` JSON event for Doubao Seeduplex v3."""
        session: dict[str, Any] = {
            "model": self._active_model,
            "audio": {
                "input": {
                    "format": {
                        "type": "pcm",
                        "rate": DEFAULT_DOUBAO_INPUT_SAMPLE_RATE_HZ,
                    }
                },
                "output": {
                    "format": {
                        "type": self._output_format,
                        "rate": self._output_sample_rate_hz,
                    },
                    "voice": self._active_voice,
                },
            },
        }
        session.update(self.build_system_prompt_payload())
        return {
            "type": "session.create",
            "session": session,
        }

    async def describe(self) -> RealtimeSessionInfo:
        has_key = bool(self._resolve_key())
        return RealtimeSessionInfo(
            provider="doubao_seeduplex",
            endpoint_url=self._endpoint_url,
            implemented=True,
            connected=self._connected,
            has_api_key=has_key,
            handoff_after_xiaoai_wake=self._config.handoff_after_xiaoai_wake,
            detail=(
                f"Doubao Seeduplex v3 realtime adapter ready "
                f"(model={self._active_model}, voice={self._active_voice}, "
                f"output={self._output_format}@{self._output_sample_rate_hz}Hz; "
                f"key={'configured' if has_key else 'missing'})."
            ),
        )

    async def _connect_ws(self, endpoint_url: str, headers: dict[str, str]) -> Any:
        if self._connect_fn is not None:
            sig = inspect.signature(self._connect_fn)
            kwargs: dict[str, Any] = {}
            if "additional_headers" in sig.parameters:
                kwargs["additional_headers"] = headers
            elif "extra_headers" in sig.parameters:
                kwargs["extra_headers"] = headers
            elif any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                kwargs["additional_headers"] = headers
            result = self._connect_fn(endpoint_url, **kwargs)
            if asyncio.iscoroutine(result):
                return await result
            if hasattr(result, "__aenter__"):
                return await result.__aenter__()
            return result

        websockets = _import_websockets()
        connect = websockets.connect
        sig = inspect.signature(connect)
        kwargs = {
            "open_timeout": self._handshake_timeout,
            "close_timeout": 5.0,
            "max_size": None,
        }
        if "additional_headers" in sig.parameters:
            kwargs["additional_headers"] = headers
        else:
            kwargs["extra_headers"] = headers
        return await connect_outbound_websocket(
            connect, endpoint_url, secrets_file=self._secrets_file, **kwargs
        )

    async def open_session(self) -> None:
        if self._connected and self._ws is not None:
            return
        api_key = self._resolve_key()
        if not api_key:
            raise ConfigError(
                "Missing Doubao Seeduplex API key. Set LX04_DOUBAO_SEEDUPLEX_API_KEY / VOLCENGINE_API_KEY "
                "(or api_key_env override), or add 'doubao_seeduplex_api_key' / 'volcengine_api_key' "
                "to config/secrets.local.json."
            )

        app_id, access_key, _ = self._resolve_optional_legacy_fields()
        self._session_secrets = (api_key, access_key)
        headers = self.build_auth_headers(api_key)

        self._queue = asyncio.Queue()
        self._closed = False
        self._session_id = ""
        self._close_ack_event = asyncio.Event()

        try:
            ws = await self._connect_ws(self._endpoint_url, headers)
        except Exception as exc:
            body_detail = ""
            resp = getattr(exc, "response", None)
            if resp is not None:
                raw_body = getattr(resp, "body", b"") or b""
                if isinstance(raw_body, (bytes, bytearray)) and raw_body:
                    body_text = raw_body.decode("utf-8", errors="replace").strip()
                    if body_text:
                        body_detail = f" response={body_text[:240]}"
            redacted = _redact_secrets(f"{type(exc).__name__}: {exc}{body_detail}", self._session_secrets)
            hint = ""
            lower = redacted.lower()
            if any(tok in lower for tok in ("401", "403", "app-id", "app_id", "access-key", "resource-id", "unauthorized")):
                missing_fields = [
                    name
                    for name, present in (
                        ("X-Api-App-ID (LX04_DOUBAO_APP_ID / doubao_app_id)", bool(app_id)),
                        ("X-Api-Access-Key (LX04_DOUBAO_ACCESS_KEY / doubao_access_key)", bool(access_key)),
                        (
                            "X-Api-Resource-Id (LX04_DOUBAO_RESOURCE_ID / doubao_resource_id)",
                            "X-Api-Resource-Id" in headers,
                        ),
                    )
                    if not present
                ]
                if missing_fields:
                    hint = (
                        " If this Volcengine account requires legacy dialog headers in addition to X-Api-Key, "
                        "provide: " + ", ".join(missing_fields) + "."
                    )
            raise RuntimeError(f"Failed to connect to Doubao Seeduplex: {redacted}{hint}") from None

        try:
            await ws.send(json.dumps(self.build_session_create_payload(), ensure_ascii=False))
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._handshake_timeout
            buffered_events: list[RealtimeEvent] = []
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Timed out waiting for Doubao Seeduplex session.created after {self._handshake_timeout:.1f}s."
                    )
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                msg = _decode_ws_json(raw)
                if not msg:
                    continue
                ev_type = str(msg.get("type") or "")
                if ev_type == "error":
                    err_text = self._extract_error_text(msg)
                    raise RuntimeError(f"Doubao Seeduplex session.create error: {err_text}")
                if ev_type == "session.created":
                    session_obj = msg.get("session")
                    if isinstance(session_obj, dict) and session_obj.get("id"):
                        self._session_id = str(session_obj["id"])
                    elif msg.get("session_id"):
                        self._session_id = str(msg["session_id"])
                    self._ws = ws
                    self._connected = True
                    for ev in self.parse_server_message(msg):
                        await self._queue.put(ev)
                    for ev in buffered_events:
                        await self._queue.put(ev)
                    self._recv_task = asyncio.create_task(self._recv_loop(), name="doubao-seeduplex-recv")
                    return
                buffered_events.extend(self.parse_server_message(msg))
        except Exception as exc:
            await self._safe_close_ws(ws)
            redacted = _redact_secrets(f"{type(exc).__name__}: {exc}", self._session_secrets)
            raise RuntimeError(f"Failed to initialize Doubao Seeduplex session: {redacted}") from None

    async def send_audio(self, chunk: RealtimeAudioChunk) -> None:
        if not self._connected or self._ws is None:
            raise RuntimeError("doubao_seeduplex session is not open")
        payload = {
            "type": "input_audio_buffer.append",
            "audio": base64.b64encode(chunk.data).decode("ascii"),
        }
        await self._ws.send(json.dumps(payload, ensure_ascii=False))


    async def commit_input_audio(self) -> None:
        """Force Seeduplex endpoint detection via ``input_audio_buffer.commit``."""
        if not self._connected or self._ws is None:
            return
        await self._ws.send(json.dumps({"type": "input_audio_buffer.commit"}, ensure_ascii=False))

    async def set_input_audio_muted(self, muted: bool) -> None:
        """Keep the duplex socket alive while the device mic is not streaming.

        Official docs: after the mic closes, send ``input_audio_mute.commit`` or the
        server times out with no reply. Send ``input_audio_unmute.commit`` when
        capture resumes.
        """
        if not self._connected or self._ws is None:
            return
        event_type = "input_audio_mute.commit" if muted else "input_audio_unmute.commit"
        await self._ws.send(json.dumps({"type": event_type}, ensure_ascii=False))

    async def interrupt(self) -> None:
        """Signal barge-in interruption via ``response.cancel`` (no-op if closed)."""
        if not self._connected or self._ws is None:
            return
        await self._ws.send(json.dumps({"type": "response.cancel"}, ensure_ascii=False))

    async def submit_tool_result(self, *, call_id: str, output: str, name: str = "") -> None:
        """Send function output back using Seeduplex v3 `items` role=tool protocol.

        Seeduplex v3 rejects the OpenAI Realtime `response.create` event with
        "unknown event name:response.create"; the server continues the model
        turn automatically after `conversation.item.create` carries the tool item.
        """
        if not self._connected or self._ws is None:
            raise RuntimeError("Doubao Seeduplex session is not connected")
        eff_call_id = (call_id or "").strip()
        if not eff_call_id:
            raise ValueError("call_id is required for tool result")
        out_text = (output or "").strip()
        item: dict[str, Any] = {
            "call_id": eff_call_id,
            "role": "tool",
            "content": [{"type": "input_text", "text": out_text}],
        }
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "event_id": f"event_tool_{eff_call_id}",
                    "items": [item],
                },
                ensure_ascii=False,
            )
        )

    def _extract_error_text(self, payload: dict[str, Any]) -> str:
        err = payload.get("error")
        if isinstance(err, dict):
            code = err.get("code") or err.get("type") or ""
            msg = err.get("message") or str(err)
            raw = f"[{code}] {msg}" if code else str(msg)
        else:
            raw = str(payload.get("message") or err or payload)
        return _redact_secrets(raw, self._session_secrets)

    def parse_server_message(self, payload: dict[str, Any]) -> list[RealtimeEvent]:
        """Map a decoded Doubao Seeduplex downlink JSON event into normalized RealtimeEvent objects."""
        ev_type = str(payload.get("type") or "").strip()
        if not ev_type:
            return []

        if ev_type == "session.created":
            session_obj = payload.get("session")
            sid = self._session_id
            if isinstance(session_obj, dict) and session_obj.get("id"):
                sid = str(session_obj["id"])
                self._session_id = sid
            elif payload.get("session_id"):
                sid = str(payload["session_id"])
                self._session_id = sid
            return [
                RealtimeEvent(
                    kind="session_ready",
                    text=f"doubao_seeduplex session.created{f' ({sid})' if sid else ''}",
                    metadata={
                        "provider": "doubao_seeduplex",
                        "event_type": ev_type,
                        "session_id": sid,
                        "model": self._active_model,
                        "voice": self._active_voice,
                        "output_format": self._output_format,
                        "output_sample_rate_hz": self._output_sample_rate_hz,
                    },
                )
            ]

        if ev_type == "session.closed":
            if self._close_ack_event is not None:
                self._close_ack_event.set()
            return [
                RealtimeEvent(
                    kind="session_closed",
                    text="doubao_seeduplex session.closed",
                    metadata={"provider": "doubao_seeduplex", "event_type": ev_type},
                )
            ]

        if ev_type in (
            "conversation.item.input_audio_transcription.delta",
            "conversation.item.input_audio_transcription.completed",
            "input_audio_transcription.delta",
            "input_audio_transcription.completed",
            "asr.delta",
            "asr.completed",
        ):
            text = str(payload.get("delta") or payload.get("transcript") or payload.get("text") or "")
            if not text:
                return []
            return [
                RealtimeEvent(
                    kind="user_transcript",
                    text=text,
                    metadata={
                        "provider": "doubao_seeduplex",
                        "event_type": ev_type,
                        "final": ev_type.endswith("completed"),
                    },
                )
            ]

        if ev_type in (
            "response.output_text.delta",
            "response.output_text.done",
            "response.output_audio_transcript.delta",
            "response.output_audio_transcript.done",
            "response.audio_transcript.delta",
            "response.audio_transcript.done",
            "response.text.delta",
            "response.text.done",
        ):
            text = str(payload.get("delta") or payload.get("transcript") or payload.get("text") or "")
            if not text:
                return []
            return [
                RealtimeEvent(
                    kind="assistant_text",
                    text=text,
                    metadata={
                        "provider": "doubao_seeduplex",
                        "event_type": ev_type,
                        "final": ev_type.endswith("done"),
                    },
                )
            ]

        if ev_type in ("response.output_audio.delta", "response.audio.delta"):
            b64 = payload.get("delta") or payload.get("audio")
            if not b64:
                return []
            raw_audio = base64.b64decode(str(b64))
            sample_rate = int(payload.get("sample_rate") or self._output_sample_rate_hz)
            return [
                RealtimeEvent(
                    kind="assistant_audio",
                    text="",
                    audio=RealtimeAudioChunk(
                        data=raw_audio,
                        sample_rate_hz=sample_rate,
                        channels=1,
                        codec=self._output_codec,
                    ),
                    metadata={
                        "provider": "doubao_seeduplex",
                        "event_type": ev_type,
                        "sample_rate_hz": sample_rate,
                        "format": self._output_format,
                    },
                )
            ]

        if ev_type in ("response.output_audio.done", "response.audio.done"):
            return [
                RealtimeEvent(
                    kind="assistant_audio_done",
                    text="",
                    metadata={"provider": "doubao_seeduplex", "event_type": ev_type},
                )
            ]

        if ev_type in (
            "input_audio_buffer.speech_stopped",
            "input_audio_buffer.committed",
        ):
            return [
                RealtimeEvent(
                    kind="user_speech_stopped",
                    text="",
                    metadata={"provider": "doubao_seeduplex", "event_type": ev_type},
                )
            ]

        if ev_type == "response.function_call_arguments.done":
            fn_name = str(payload.get("name") or "").strip()
            call_id = str(payload.get("call_id") or payload.get("item_id") or "")
            raw_args = payload.get("arguments")
            if isinstance(raw_args, dict):
                args_dict = dict(raw_args)
                raw_args_str = json.dumps(args_dict, ensure_ascii=False)
            else:
                raw_args_str = str(raw_args or "")
                try:
                    parsed_args = json.loads(raw_args_str) if raw_args_str.strip() else {}
                    args_dict = parsed_args if isinstance(parsed_args, dict) else {"value": parsed_args}
                except json.JSONDecodeError:
                    args_dict = {}
            return [
                RealtimeEvent(
                    kind="tool_call",
                    text=fn_name,
                    metadata={
                        "provider": "doubao_seeduplex",
                        "event_type": ev_type,
                        "call_id": call_id,
                        "name": fn_name,
                        "arguments": args_dict,
                        "raw_arguments": raw_args_str,
                    },
                )
            ]

        if ev_type in (
            "response.cancelled",
            "response.canceled",
            "response.interrupted",
            "interrupted",
        ):
            return [
                RealtimeEvent(
                    kind="interrupted",
                    text=ev_type,
                    metadata={"provider": "doubao_seeduplex", "event_type": ev_type},
                )
            ]

        if ev_type == "response.done":
            return [
                RealtimeEvent(
                    kind="turn_complete",
                    text="",
                    metadata={"provider": "doubao_seeduplex", "event_type": ev_type},
                )
            ]

        if ev_type == "error":
            err = payload.get("error")
            code = err.get("code") if isinstance(err, dict) else payload.get("code")
            return [
                RealtimeEvent(
                    kind="error",
                    text=self._extract_error_text(payload),
                    metadata={
                        "provider": "doubao_seeduplex",
                        "event_type": ev_type,
                        "code": code,
                    },
                )
            ]

        return []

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
                    if ev.kind == "session_closed":
                        self._connected = False
                        return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._closed:
                msg = _redact_secrets(f"{type(exc).__name__}: {exc}", self._session_secrets)
                if "ConnectionClosedOK" not in type(exc).__name__ and "StopAsyncIteration" not in type(exc).__name__:
                    await self._queue.put(
                        RealtimeEvent(
                            kind="error",
                            text=msg,
                            metadata={"provider": "doubao_seeduplex"},
                        )
                    )
        finally:
            self._connected = False
            if self._close_ack_event is not None:
                self._close_ack_event.set()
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
        ws = self._ws
        was_connected = self._connected or ws is not None
        self._closed = True

        ack_received = False
        if self._connected and ws is not None:
            try:
                await ws.send(json.dumps({"type": "session.close"}, ensure_ascii=False))
                if self._close_ack_event is not None and self._close_ack_timeout > 0:
                    try:
                        await asyncio.wait_for(self._close_ack_event.wait(), timeout=self._close_ack_timeout)
                        ack_received = True
                    except TimeoutError:
                        pass
            except Exception:
                pass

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

        self._ws = None
        await self._safe_close_ws(ws)

        if was_connected:
            if not ack_received:
                await self._queue.put(
                    RealtimeEvent(
                        kind="session_closed",
                        text="doubao_seeduplex closed",
                        metadata={"provider": "doubao_seeduplex"},
                    )
                )
            await self._queue.put(None)
        self._session_secrets = ()
