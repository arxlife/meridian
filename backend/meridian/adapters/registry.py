"""Registry managing all 7 broker adapters and active routing."""

from __future__ import annotations

from typing import Any, Optional

from meridian.adapters.alpaca import AlpacaAdapter
from meridian.adapters.base import BrokerAdapter
from meridian.adapters.ibkr import IBKRAdapter
from meridian.adapters.kraken import KrakenAdapter
from meridian.adapters.ninjatrader import NinjaTraderAdapter
from meridian.adapters.paper import PaperAdapter
from meridian.adapters.tastytrade import TastyTradeAdapter
from meridian.adapters.tradovate import TradovateAdapter
from meridian.config import Settings
from meridian.db import Database
from meridian.market_data import MarketDataHub


class AdapterRegistry:
    """Central registry for pluggable broker execution adapters."""

    def __init__(
        self,
        settings: Settings,
        market_data: MarketDataHub,
        db: Optional[Database] = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.paper = PaperAdapter(settings=settings, market_data=market_data, db=db)
        self._adapters: dict[str, BrokerAdapter] = {
            "paper": self.paper,
            "alpaca": AlpacaAdapter(),
            "kraken": KrakenAdapter(),
            "ibkr": IBKRAdapter(),
            "tradovate": TradovateAdapter(),
            "ninjatrader": NinjaTraderAdapter(),
            "tastytrade": TastyTradeAdapter(),
        }
        requested = settings.default_broker.lower()
        saved_active = db.get_state("active_broker") if db else None
        candidate = str(saved_active or requested).lower()
        self.active_broker: str = candidate if candidate in self._adapters else "paper"

    def list_adapters(self) -> list[dict[str, Any]]:
        return [a.descriptor(self.active_broker) for a in self._adapters.values()]

    def get(self, adapter_id: Optional[str] = None) -> BrokerAdapter:
        key = (adapter_id or self.active_broker).lower()
        if key not in self._adapters:
            raise KeyError(f"Unknown broker adapter: {key}")
        return self._adapters[key]

    def set_active(self, adapter_id: str) -> dict[str, Any]:
        key = adapter_id.lower()
        if key not in self._adapters:
            raise KeyError(f"Unknown broker adapter: {key}")
        self.active_broker = key
        if self.db:
            self.db.set_state("active_broker", key)
        return self._adapters[key].descriptor(self.active_broker)
