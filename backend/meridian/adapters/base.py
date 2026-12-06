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

    async def partial_close_position(
        self,
        symbol: str,
        fraction: float = 0.60,
        reason: str = "risk:partial_take_profit",
    ) -> Optional[Order]:
        """Scale out part of an open position (implemented by adapters supporting fractional/multi-unit exits)."""
        return None

    async def sync_stop_order(
        self,
        symbol: str,
        side: str,
        qty: float,
        stop_price: float,
        existing_order_id: Optional[str] = None,
        asset_class: AssetClass = AssetClass.EQUITY,
    ) -> Optional[str]:
        """Replace or submit a broker-side protective stop order and return its order ID."""
        return existing_order_id

    async def place_multi_leg_order(
        self,
        legs: list[OrderRequest],
        limit_price: Optional[float] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> list[Order]:
        """Submit a multi-leg spread (falls back to sequential legs unless overridden)."""
        out: list[Order] = []
        for leg in legs:
            out.append(await self.place_order(leg))
        return out

    def descriptor(self, active_broker: str) -> dict[str, Any]:
        return {
            "adapter_id": self.adapter_id,
            "display_name": self.display_name,
            "configured": self.is_configured(),
            "active": self.adapter_id == active_broker,
            "supported_assets": [a.value for a in self.supported_assets],
            "capabilities": list(self.capabilities),
        }
