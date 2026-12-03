"""UNIMPLEMENTED PLACEHOLDER for future OneBot -> '日常管理' forwarding bridge.

Does NOT pretend to be connected or integrated.
"""

from __future__ import annotations

from lx04_onebot.bridge.base import (
    BridgeHealth,
    BridgeRequest,
    BridgeResponse,
    DailyManagementBridge,
)
from lx04_onebot.config import DailyManagementBridgeConfig


class DailyManagementBridgeStub(DailyManagementBridge):
    """Explicit placeholder stub for the future Daily Management forwarding hop."""

    IMPLEMENTED: bool = False

    def __init__(self, config: DailyManagementBridgeConfig) -> None:
        self._config = config

    @property
    def is_connected(self) -> bool:
        return False

    async def health_check(self) -> BridgeHealth:
        return BridgeHealth(
            connected=False,
            implemented=False,
            detail=(
                "Daily Management forwarding bridge is an unimplemented placeholder; "
                "'日常管理' does not speak OneBot directly and has not been wired up yet."
            ),
        )

    async def forward(self, request: BridgeRequest) -> BridgeResponse:
        raise NotImplementedError(
            "DailyManagementBridgeStub is a reserved interface placeholder only. "
            "The forwarding bridge to '日常管理' has NOT been implemented or connected yet."
        )
