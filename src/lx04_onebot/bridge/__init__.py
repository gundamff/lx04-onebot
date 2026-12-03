"""Reserved OneBot -> Daily Management forwarding bridge package (placeholder)."""

from lx04_onebot.bridge.base import (
    BridgeHealth,
    BridgeRequest,
    BridgeResponse,
    DailyManagementBridge,
    should_route_to_bridge,
)
from lx04_onebot.bridge.daily_mgmt_stub import DailyManagementBridgeStub

__all__ = [
    "BridgeHealth",
    "BridgeRequest",
    "BridgeResponse",
    "DailyManagementBridge",
    "DailyManagementBridgeStub",
    "should_route_to_bridge",
]
