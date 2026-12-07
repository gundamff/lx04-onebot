"""OneBot v11 protocol adapter package."""

from __future__ import annotations

import asyncio
from typing import Any

from lx04_onebot.config import OneBotConfig
from lx04_onebot.onebot.base import AgentGateway
from lx04_onebot.onebot.forward_ws import OneBotForwardWSServer
from lx04_onebot.onebot.local_echo_server import (
    LocalEchoOneBotGateway,
    LocalOneBotEchoServer,
    default_echo_responder,
)
from lx04_onebot.onebot.mock_client import MockOneBotClient
from lx04_onebot.onebot.protocol import (
    LX04_TURN_COMPLETE_MARKER,
    LX04_TURN_INTERMEDIATE_MARKER,
    OneBotApiRequest,
    build_api_response,
    build_heartbeat_event,
    build_lifecycle_connect_event,
    build_message_event,
    build_reverse_ws_headers,
    extract_plain_text,
    parse_api_request,
    parse_turn_control,
    strip_lx04_control_markers,
)
from lx04_onebot.onebot.reverse_ws import OneBotReverseWSClient, WebSocketTransport
from lx04_onebot.onebot.stdlib_ws import (
    StdlibWebSocketConnection,
    StdlibWebSocketServer,
    connect_stdlib_ws,
)


def create_onebot_gateway(config: OneBotConfig) -> AgentGateway:
    """Create the configured OneBot v11 AgentGateway."""
    if config.mode == "mock":
        return MockOneBotClient()
    if config.mode == "local_echo_ws":
        return LocalEchoOneBotGateway(config)
    if config.mode == "reverse_ws":
        return OneBotReverseWSClient(config)
    if config.mode == "forward_ws":
        return OneBotForwardWSServer(config)
    raise ValueError(f"Unsupported OneBot mode: {config.mode!r}")


async def test_onebot_connectivity(config: OneBotConfig, *, timeout: float = 4.0) -> dict[str, Any]:
    """Actively verify OneBot backend reachability for the Settings UI '测试连通' button."""
    if config.mode == "mock":
        return {
            "ok": True,
            "mode": "mock",
            "detail": "进程内本地 Mock 模式就绪（不依赖外部网络或 AstrBot）。",
        }

    if config.mode == "local_echo_ws":
        gw = LocalEchoOneBotGateway(config)
        try:
            await gw.start()
            return {
                "ok": True,
                "mode": "local_echo_ws",
                "endpoint": gw.server_url,
                "detail": f"本机标准 OneBot v11 WebSocket 回声通道连通正常（{gw.server_url}）。",
            }
        finally:
            await gw.stop()

    if config.mode == "reverse_ws":
        url = config.reverse_ws_url or f"ws://{config.host}:{config.port}/ws"
        client = OneBotReverseWSClient(config)
        try:
            await asyncio.wait_for(client.start(), timeout=timeout)
            return {
                "ok": True,
                "mode": "reverse_ws",
                "endpoint": url,
                "detail": f"已成功建立 OneBot v11 反向 WebSocket 连接：{url}",
            }
        except Exception as exc:
            return {
                "ok": False,
                "mode": "reverse_ws",
                "endpoint": url,
                "detail": f"无法连接反向 WebSocket ({url})：{exc}",
            }
        finally:
            try:
                await client.stop()
            except Exception:
                pass

    if config.mode == "forward_ws":
        return {
            "ok": True,
            "mode": "forward_ws",
            "endpoint": f"ws://{config.forward_ws_host}:{config.forward_ws_port}/",
            "detail": (
                f"正向 WebSocket 配置有效（将在 ws://{config.forward_ws_host}:{config.forward_ws_port}/ "
                "监听外部机器人框架连入）。"
            ),
        }

    return {"ok": False, "mode": config.mode, "detail": f"未知 OneBot 模式：{config.mode}"}


__all__ = [
    "AgentGateway",
    "LX04_TURN_COMPLETE_MARKER",
    "LX04_TURN_INTERMEDIATE_MARKER",
    "LocalEchoOneBotGateway",
    "LocalOneBotEchoServer",
    "MockOneBotClient",
    "OneBotApiRequest",
    "OneBotForwardWSServer",
    "OneBotReverseWSClient",
    "StdlibWebSocketConnection",
    "StdlibWebSocketServer",
    "WebSocketTransport",
    "build_api_response",
    "build_heartbeat_event",
    "build_lifecycle_connect_event",
    "build_message_event",
    "build_reverse_ws_headers",
    "connect_stdlib_ws",
    "create_onebot_gateway",
    "default_echo_responder",
    "extract_plain_text",
    "parse_api_request",
    "parse_turn_control",
    "strip_lx04_control_markers",
    "test_onebot_connectivity",
]
