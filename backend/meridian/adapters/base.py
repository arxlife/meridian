"""Abstract base interface for pluggable execution broker adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional

from meridian.models import AccountSnapshot, AssetClass, Fill, Order, OrderRequest, Position


class BrokerAdapter(ABC):
    """Unified multi-asset broker adapter interface."""

    adapter_id: str
    display_name: str
    supported_assets: list[AssetClass]
    capabilities: list[str]

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if credentials/runtime config allow live or simulated execution."""

    @abstractmethod
    async def health_check(self) -> dict[str, Any]:
        """Verify adapter connectivity and readiness."""

    @abstractmethod
    async def get_account(self) -> AccountSnapshot:
        """Return current account balances & exposure."""

    @abstractmethod
    async def get_positions(self) -> list[Position]:
        """Return open positions."""

    @abstractmethod
    async def get_orders(self, limit: int = 100) -> list[Order]:
        """Return recent orders."""

    @abstractmethod
    async def get_fills(self, limit: int = 100) -> list[Fill]:
        """Return recent trade fills."""

    @abstractmethod
    async def place_order(self, req: OrderRequest) -> Order:
        """Submit a new order."""

    @abstractmethod
    async def cancel_order(self, order_id: str) -> Order:
        """Cancel an open order."""

    @abstractmethod
    async def close_position(self, symbol: str, reason: str = "manual_close") -> Optional[Order]:
        """Flatten an existing position by symbol."""

    def descriptor(self, active_broker: str) -> dict[str, Any]:
        return {
            "adapter_id": self.adapter_id,
            "display_name": self.display_name,
            "configured": self.is_configured(),
            "active": self.adapter_id == active_broker,
            "supported_assets": [a.value for a in self.supported_assets],
            "capabilities": list(self.capabilities),
        }
