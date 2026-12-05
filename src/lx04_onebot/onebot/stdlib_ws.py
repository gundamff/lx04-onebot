"""Pure-stdlib RFC 6455 WebSocket client and server for ws:// OneBot v11 transport.

Allows lx04-onebot to speak real wire-level OneBot v11 WebSocket frames out of the box
on Python 3.11+ without requiring external dependencies. If the optional `websockets`
package is installed, reverse_ws uses it automatically (and wss:// requires `websockets`).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import struct
from collections.abc import Awaitable, Callable
from urllib.parse import urlparse

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _compute_accept_key(sec_key: str) -> str:
    digest = hashlib.sha1((sec_key.strip() + _WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def _mask_payload(payload: bytes, mask_key: bytes) -> bytes:
    return bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))


class StdlibWebSocketConnection:
    """Minimal RFC 6455 text WebSocket connection over asyncio streams."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        is_client: bool,
        request_headers: dict[str, str] | None = None,
        request_path: str = "/",
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._is_client = is_client
        self.request_headers = request_headers or {}
        self.request_path = request_path
        self._closed = False
        self._write_lock = asyncio.Lock()

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._closed:
            raise ConnectionError("WebSocket connection is closed.")
        async with self._write_lock:
            first_byte = 0x80 | (opcode & 0x0F)
            length = len(payload)
            mask_bit = 0x80 if self._is_client else 0x00

            header = bytearray([first_byte])
            if length < 126:
                header.append(mask_bit | length)
            elif length < 65536:
                header.append(mask_bit | 126)
                header.extend(struct.pack("!H", length))
            else:
                header.append(mask_bit | 127)
                header.extend(struct.pack("!Q", length))

            if self._is_client:
                mask_key = os.urandom(4)
                header.extend(mask_key)
                body = _mask_payload(payload, mask_key)
            else:
                body = payload

            self._writer.write(bytes(header) + body)
            await self._writer.drain()

    async def send(self, data: str) -> None:
        await self._send_frame(0x1, data.encode("utf-8"))

    async def recv(self) -> str:
        fragments: list[bytes] = []
        while True:
            hdr = await self._reader.readexactly(2)
            b0, b1 = hdr[0], hdr[1]
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F

            if length == 126:
                (length,) = struct.unpack("!H", await self._reader.readexactly(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", await self._reader.readexactly(8))

            mask_key = await self._reader.readexactly(4) if masked else b""
            payload = await self._reader.readexactly(length) if length else b""
            if masked:
                payload = _mask_payload(payload, mask_key)

            if opcode == 0x8:  # Close
                await self.close()
                raise ConnectionError("WebSocket closed by peer.")
            if opcode == 0x9:  # Ping -> reply Pong
                await self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode in {0x1, 0x0}:  # Text or Continuation
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8")
                continue
            # Ignore binary frames in text-only OneBot JSON channel

    async def close(self) -> None:
        if self._closed:
            return
        try:
            await self._send_frame(0x8, b"")
        except Exception:
            pass
        self._closed = True
        try:
            self._writer.close()
            await self._writer.wait_closed()
        except Exception:
            pass


async def connect_stdlib_ws(
    url: str,
    headers: dict[str, str] | None = None,
    *,
    timeout: float = 10.0,
) -> StdlibWebSocketConnection:
    """Connect to a ws:// WebSocket server using pure Python standard library."""
    parsed = urlparse(url)
    if parsed.scheme == "wss":
        raise RuntimeError(
            "wss:// connections require the optional `websockets` package. "
            "Install with: pip install websockets"
        )
    if parsed.scheme != "ws":
        raise ValueError(f"Unsupported WebSocket URL scheme: {url!r}")

    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise TimeoutError(f"WebSocket TCP connect timed out after {timeout:.1f}s ({url})") from exc
    sec_key = base64.b64encode(os.urandom(16)).decode("ascii")
    req_lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {host}:{port}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {sec_key}",
        "Sec-WebSocket-Version: 13",
    ]
    for k, v in (headers or {}).items():
        req_lines.append(f"{k}: {v}")
    req_lines.append("")
    req_lines.append("")

    writer.write("\r\n".join(req_lines).encode("utf-8"))
    await writer.drain()

    try:
        status_line = (await asyncio.wait_for(reader.readline(), timeout=timeout)).decode(
            "latin-1", errors="replace"
        ).strip()
    except asyncio.TimeoutError as exc:
        writer.close()
        raise TimeoutError(f"WebSocket handshake response timed out after {timeout:.1f}s ({url})") from exc
    # Hypercorn/h11 may reply "HTTP/1.1 101" with no reason phrase.
    status_parts = status_line.split()
    if len(status_parts) < 2 or status_parts[1] != "101":
        writer.close()
        raise ConnectionError(f"WebSocket handshake failed: {status_line!r}")

    resp_headers: dict[str, str] = {}
    while True:
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            writer.close()
            raise TimeoutError(f"WebSocket handshake headers timed out after {timeout:.1f}s ({url})") from exc
        if line in {b"\r\n", b"\n", b""}:
            break
        decoded = line.decode("latin-1", errors="replace").strip()
        if ":" in decoded:
            k, v = decoded.split(":", 1)
            resp_headers[k.strip().lower()] = v.strip()

    expected_accept = _compute_accept_key(sec_key)
    if resp_headers.get("sec-websocket-accept") != expected_accept:
        writer.close()
        raise ConnectionError("Invalid Sec-WebSocket-Accept header in server response.")

    return StdlibWebSocketConnection(reader, writer, is_client=True, request_path=path)


WSServerHandler = Callable[[StdlibWebSocketConnection], Awaitable[None]]


class StdlibWebSocketServer:
    """Minimal RFC 6455 asyncio WebSocket server (pure stdlib)."""

    def __init__(self, host: str, port: int, handler: WSServerHandler) -> None:
        self._host = host
        self._port = port
        self._handler = handler
        self._server: asyncio.AbstractServer | None = None
        self.bound_port: int = port

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle_tcp, self._host, self._port)
        sockets = self._server.sockets
        if sockets:
            self.bound_port = int(sockets[0].getsockname()[1])
        return self.bound_port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle_tcp(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            req_line = (await asyncio.wait_for(reader.readline(), timeout=5.0)).decode(
                "latin-1", errors="replace"
            ).strip()
            parts = req_line.split(" ")
            if len(parts) < 2 or parts[0] != "GET":
                writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                await writer.drain()
                writer.close()
                return
            path = parts[1]
            headers: dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                if line in {b"\r\n", b"\n", b""}:
                    break
                decoded = line.decode("latin-1", errors="replace").strip()
                if ":" in decoded:
                    k, v = decoded.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            sec_key = headers.get("sec-websocket-key")
            if not sec_key:
                writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\nMissing Sec-WebSocket-Key")
                await writer.drain()
                writer.close()
                return

            accept = _compute_accept_key(sec_key)
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            )
            writer.write(resp.encode("ascii"))
            await writer.drain()

            conn = StdlibWebSocketConnection(
                reader,
                writer,
                is_client=False,
                request_headers=headers,
                request_path=path,
            )
            await self._handler(conn)
        except Exception:
            try:
                writer.close()
            except Exception:
                pass
