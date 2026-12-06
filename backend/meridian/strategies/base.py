"""Abstract base class for Meridian trading strategies."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional

from meridian.models import AssetClass, Bar, StrategyInfo, StrategySignal


class Strategy(ABC):
    """Base strategy interface."""

    strategy_id: str
    name: str
    category: str
    description: str
    supported_assets: list[AssetClass]
    default_params: dict[str, Any]
    param_grid: dict[str, list[Any]]
    default_version: int = 1

    def __init__(self, params: Optional[dict[str, Any]] = None, enabled: bool = True, version: Optional[int] = None) -> None:
        self.params: dict[str, Any] = {**self.default_params, **(params or {})}
        self.enabled: bool = enabled
        self.version: int = self.default_version if version is None else version

    def to_info(self) -> StrategyInfo:
        return StrategyInfo(
            strategy_id=self.strategy_id,
            name=self.name,
            category=self.category,
            description=self.description,
            enabled=self.enabled,
            version=self.version,
            params=dict(self.params),
            default_params=dict(self.default_params),
            param_grid={k: list(v) for k, v in self.param_grid.items()},
            supported_assets=list(self.supported_assets),
        )

    def update_params(self, new_params: dict[str, Any]) -> None:
        self.params = {**self.params, **new_params}

    @abstractmethod
    def evaluate(
        self,
        symbol: str,
        bars: list[Bar],
        params: Optional[dict[str, Any]] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> StrategySignal:
        """Evaluate OHLCV bars and emit a BUY, SELL, or HOLD signal."""
