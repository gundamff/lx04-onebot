"""Reserved interface contract for a future OneBot -> '日常管理' forwarding bridge.

IMPORTANT:
The '日常管理' (daily management) system itself does NOT consume OneBot natively.
This module only defines the contract and routing boundary for a future
protocol-translation hop. It is intentionally NOT wired up yet.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BridgeRequest:
    """Normalized turn payload passed from OneBot layer into the forwarding bridge."""

    text: str
    device_id: str
    user_id: int
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BridgeResponse:
    """Result returned by a future Daily Management bridge."""

    handled: bool
    reply_text: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BridgeHealth:
    """Explicit readiness/connectivity state for diagnostics."""

    connected: bool
    implemented: bool
    detail: str


def should_route_to_bridge(text: str, prefixes: Sequence[str]) -> bool:
    """Check whether an utterance matches reserved bridge trigger prefixes."""
    cleaned = text.strip()
    if not cleaned:
        return False
    return any(prefix and cleaned.startswith(prefix) for prefix in prefixes)


class DailyManagementBridge(ABC):
    """Abstract contract for translating OneBot Q&A into native Daily Management calls."""

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        """Whether a real upstream Daily Management integration is active."""
        raise NotImplementedError

    @abstractmethod
    async def health_check(self) -> BridgeHealth:
        """Report bridge implementation and connectivity status."""
        raise NotImplementedError

    @abstractmethod
    async def forward(self, request: BridgeRequest) -> BridgeResponse:
        """Translate and forward a request to the Daily Management service."""
        raise NotImplementedError
