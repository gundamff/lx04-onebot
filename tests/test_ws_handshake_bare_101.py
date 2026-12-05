"""Regression: Hypercorn may return HTTP/1.1 101 without a reason phrase."""

from __future__ import annotations

import asyncio
import base64
import hashlib

import pytest

from lx04_onebot.onebot.stdlib_ws import _WS_GUID, connect_stdlib_ws


def _accept(sec_key: str) -> str:
    digest = hashlib.sha1((sec_key.strip() + _WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def test_connect_stdlib_ws_accepts_101_without_reason_phrase() -> None:
    async def _run() -> None:
        async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            req = b""
            while b"\r\n\r\n" not in req:
                chunk = await reader.read(1024)
                if not chunk:
                    break
                req += chunk
            key = "dGhlIHNhbXBsZSBub25jZQ=="
            for line in req.decode("latin-1", errors="replace").split("\r\n"):
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
                    break
            resp = (
                "HTTP/1.1 101\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {_accept(key)}\r\n\r\n"
            )
            writer.write(resp.encode("ascii"))
            await writer.drain()
            await asyncio.sleep(0.2)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            ws = await connect_stdlib_ws(f"ws://127.0.0.1:{port}/")
            assert ws is not None
            await ws.close()
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(_run())
