"""Multi-asset market data hub with SQLite persistence, timeframe resampling, dynamic instruments, and live ticks."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Optional

import numpy as np

from meridian.models import AssetClass, Bar, Quote
from meridian.quant.indicators import atr

if TYPE_CHECKING:
    from meridian.db import Database


SUPPORTED_TIMEFRAMES: tuple[str, ...] = ("1m", "5m", "15m", "1h", "4h", "1d")


@dataclass(frozen=True)
class SymbolSpec:
    symbol: str
    asset_class: AssetClass
    base_price: float
    annual_vol: float
    spread_bps: float
    contract_multiplier: float = 1.0
    base_volume: float = 50_000.0
    pair_benchmark: Optional[str] = None
    seed_offset: int = 0


DEFAULT_UNIVERSE: tuple[SymbolSpec, ...] = (
    SymbolSpec("SPY", AssetClass.EQUITY, 588.50, 0.16, 1.5, 1.0, 240_000.0, "QQQ", 11),
    SymbolSpec("QQQ", AssetClass.EQUITY, 508.20, 0.21, 2.0, 1.0, 195_000.0, "SPY", 22),
    SymbolSpec("AAPL", AssetClass.EQUITY, 238.40, 0.24, 2.5, 1.0, 160_000.0, "QQQ", 33),
    SymbolSpec("NVDA", AssetClass.EQUITY, 142.80, 0.42, 3.0, 1.0, 410_000.0, "QQQ", 44),
    SymbolSpec("MSFT", AssetClass.EQUITY, 441.60, 0.22, 2.5, 1.0, 125_000.0, "QQQ", 55),
    SymbolSpec("BTC-USD", AssetClass.CRYPTO, 96_400.0, 0.58, 6.0, 1.0, 420.0, "ETH-USD", 66),
    SymbolSpec("ETH-USD", AssetClass.CRYPTO, 3_680.0, 0.66, 7.5, 1.0, 3_200.0, "BTC-USD", 77),
    SymbolSpec("SOL-USD", AssetClass.CRYPTO, 224.50, 0.80, 9.0, 1.0, 28_000.0, "ETH-USD", 88),
    SymbolSpec("ES", AssetClass.FUTURES, 6_045.0, 0.16, 1.5, 50.0, 95_000.0, "NQ", 99),
    SymbolSpec("NQ", AssetClass.FUTURES, 21_340.0, 0.22, 2.0, 20.0, 80_000.0, "ES", 110),
    SymbolSpec("GC", AssetClass.FUTURES, 2_665.0, 0.17, 2.5, 100.0, 32_000.0, "CL", 121),
    SymbolSpec("CL", AssetClass.FUTURES, 70.40, 0.34, 3.5, 1000.0, 48_000.0, "GC", 132),
    SymbolSpec("EUR-USD", AssetClass.FOREX, 1.0580, 0.09, 1.2, 10_000.0, 120_000.0, None, 143),
)


class MarketDataHub:
    """Multi-asset OHLCV & L1 quote hub with SQLite recording and multi-timeframe resampling."""

    def __init__(
        self,
        initial_bars: int = 340,
        seed: int = 42,
        db: Optional["Database"] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._seed = seed
        self._initial_bars = initial_bars
        self.db = db
        self._specs: dict[str, SymbolSpec] = {s.symbol: s for s in DEFAULT_UNIVERSE}
        self._bars: dict[str, list[Bar]] = {}
        self._quotes: dict[str, Quote] = {}
        self._rngs: dict[str, np.random.Generator] = {}
        self._tick_counter = 0
        self._base_time = datetime.now(timezone.utc) - timedelta(hours=initial_bars)

        if self.db is not None:
            self._load_saved_instruments()
            self._seed_default_watchlists()

        self._bootstrap(initial_bars)

    def _load_saved_instruments(self) -> None:
        assert self.db is not None
        for row in self.db.list_instruments():
            sym = row["symbol"].upper()
            if sym in self._specs:
                continue
            self._specs[sym] = SymbolSpec(
                symbol=sym,
                asset_class=AssetClass(row["asset_class"]),
                base_price=float(row.get("base_price") or 100.0),
                annual_vol=float(row.get("annual_vol") or 0.25),
                spread_bps=float(row.get("spread_bps") or 2.5),
                contract_multiplier=float(row.get("contract_multiplier") or 1.0),
                pair_benchmark=row.get("pair_benchmark"),
                seed_offset=abs(hash(sym)) % 900 + 200,
            )

    def _seed_default_watchlists(self) -> None:
        assert self.db is not None
        if self.db.list_watchlists():
            return
        self.db.upsert_watchlist(
            "wl-paper-core",
            "Paper Core Universe",
            "paper",
            "Default multi-asset paper trading universe",
        )
        for s in DEFAULT_UNIVERSE:
            self.db.add_watchlist_symbol("wl-paper-core", s.symbol)

        self.db.upsert_watchlist(
            "wl-live-core",
            "Live Execution Basket",
            "live",
            "High-liquidity symbols approved for live broker routing",
        )
        for s in ("SPY", "QQQ", "NVDA", "BTC-USD", "ES"):
            self.db.add_watchlist_symbol("wl-live-core", s)

        self.db.upsert_watchlist(
            "wl-custom-scalp",
            "Scalping & ORB Focus",
            "custom",
            "High-volatility intraday & 24/7 crypto scalping focus list",
        )
        for s in ("NVDA", "BTC-USD", "SOL-USD", "ES", "NQ"):
            self.db.add_watchlist_symbol("wl-custom-scalp", s)

    def _generate_bars_for_spec(self, spec: SymbolSpec, n_bars: int, market_factor: Optional[np.ndarray] = None) -> list[Bar]:
        rng = np.random.default_rng(self._seed + spec.seed_offset)
        self._rngs[spec.symbol] = rng
        if market_factor is None:
            market_factor = np.random.default_rng(self._seed).normal(0.0, 1.0, size=n_bars + 2)

        dt = 1.0 / (252.0 * 24.0)
        sigma_bar = spec.annual_vol * np.sqrt(dt)
        price = spec.base_price
        bars: list[Bar] = []

        for i in range(n_bars):
            ts = (self._base_time + timedelta(hours=i)).isoformat()
            regime_wave = np.sin((i + spec.seed_offset) / 26.0) * 0.45
            corr_component = 0.48 * market_factor[i]
            idio_component = 0.88 * rng.normal(0.0, 1.0)
            drift = 0.00018 * regime_wave
            ret = drift + sigma_bar * (corr_component + idio_component)

            open_px = price
            close_px = max(0.01, open_px * float(np.exp(ret)))
            wick_up = abs(float(rng.normal(0.0, sigma_bar * 0.7)))
            wick_dn = abs(float(rng.normal(0.0, sigma_bar * 0.7)))
            high_px = max(open_px, close_px) * (1.0 + wick_up)
            low_px = max(0.001, min(open_px, close_px) * (1.0 - wick_dn))
            vol_mult = 1.0 + abs(ret) / max(sigma_bar, 1e-6) * 0.55 + abs(float(rng.normal(0.0, 0.25)))
            volume = round(spec.base_volume * max(0.25, vol_mult), 2)

            bars.append(
                Bar(
                    symbol=spec.symbol,
                    timestamp=ts,
                    open=round(open_px, 4),
                    high=round(high_px, 4),
                    low=round(low_px, 4),
                    close=round(close_px, 4),
                    volume=volume,
                )
            )
            price = close_px
        return bars

    def _bootstrap(self, n_bars: int) -> None:
        master_rng = np.random.default_rng(self._seed)
        market_factor = master_rng.normal(0.0, 1.0, size=n_bars + 2)

        for spec in self._specs.values():
            if self.db is not None:
                stored = self.db.list_market_bars(spec.symbol, "1h", limit=1000)
                if len(stored) >= min(n_bars, 120):
                    self._rngs[spec.symbol] = np.random.default_rng(self._seed + spec.seed_offset)
                    self._bars[spec.symbol] = stored
                    self._quotes[spec.symbol] = self._build_quote(spec, stored)
                    continue

            bars = self._generate_bars_for_spec(spec, n_bars, market_factor=market_factor)
            self._bars[spec.symbol] = bars
            self._quotes[spec.symbol] = self._build_quote(spec, bars)
            if self.db is not None:
                self.db.upsert_market_bars(spec.symbol, "1h", bars, source="recorded")

    def add_symbol(
        self,
        spec: SymbolSpec,
        persist: bool = True,
        name: Optional[str] = None,
        exchange: str = "CUSTOM",
    ) -> Quote:
        """Dynamically add a new symbol/instrument to the live hub and optionally persist to SQLite."""
        with self._lock:
            sym = spec.symbol.upper()
            normalized = SymbolSpec(
                symbol=sym,
                asset_class=spec.asset_class,
                base_price=max(0.001, float(spec.base_price)),
                annual_vol=max(0.05, float(spec.annual_vol)),
                spread_bps=max(0.2, float(spec.spread_bps)),
                contract_multiplier=max(0.0001, float(spec.contract_multiplier)),
                base_volume=float(spec.base_volume or 50_000.0),
                pair_benchmark=spec.pair_benchmark,
                seed_offset=spec.seed_offset or (abs(hash(sym)) % 900 + 200),
            )
            self._specs[sym] = normalized
            bars = self._generate_bars_for_spec(normalized, self._initial_bars)
            self._bars[sym] = bars
            quote = self._build_quote(normalized, bars)
            self._quotes[sym] = quote
            if persist and self.db is not None:
                self.db.upsert_instrument(
                    symbol=sym,
                    name=name or sym,
                    asset_class=normalized.asset_class.value,
                    exchange=exchange,
                    contract_multiplier=normalized.contract_multiplier,
                    spread_bps=normalized.spread_bps,
                    base_price=normalized.base_price,
                    annual_vol=normalized.annual_vol,
                    pair_benchmark=normalized.pair_benchmark,
                    source="custom",
                )
                self.db.upsert_market_bars(sym, "1h", bars, source="recorded")
            return quote

    def remove_symbol(self, symbol: str) -> bool:
        with self._lock:
            sym = symbol.upper()
            existed = sym in self._specs
            self._specs.pop(sym, None)
            self._bars.pop(sym, None)
            self._quotes.pop(sym, None)
            self._rngs.pop(sym, None)
            if self.db is not None:
                self.db.delete_instrument(sym)
            return existed

    def _build_quote(self, spec: SymbolSpec, bars: list[Bar]) -> Quote:
        last_bar = bars[-1]
        prev_close = bars[-24].close if len(bars) >= 24 else bars[0].open
        last = last_bar.close
        half_spread = last * (spec.spread_bps / 10_000.0) * 0.5
        highs = np.array([b.high for b in bars[-60:]], dtype=float)
        lows = np.array([b.low for b in bars[-60:]], dtype=float)
        closes = np.array([b.close for b in bars[-60:]], dtype=float)
        atr_vals = atr(highs, lows, closes, period=14)
        latest_atr = float(atr_vals[-1]) if len(atr_vals) else max(last * 0.01, 1e-4)
        change_pct = ((last - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
        decimals = 4 if spec.asset_class == AssetClass.FOREX else 2
        return Quote(
            symbol=spec.symbol,
            asset_class=spec.asset_class,
            bid=round(max(0.0001, last - half_spread), decimals),
            ask=round(last + half_spread, decimals),
            last=round(last, decimals),
            prev_close=round(prev_close, decimals),
            change_pct=round(change_pct, 3),
            volume=last_bar.volume,
            atr=round(max(latest_atr, last * 0.002), 4),
            contract_multiplier=spec.contract_multiplier,
            timestamp=last_bar.timestamp,
        )

    def symbols(self) -> list[str]:
        with self._lock:
            return list(self._specs.keys())

    def get_spec(self, symbol: str) -> Optional[SymbolSpec]:
        with self._lock:
            return self._specs.get(symbol.upper())

    def get_asset_class(self, symbol: str) -> AssetClass:
        spec = self.get_spec(symbol)
        if spec:
            return spec.asset_class
        up = symbol.upper()
        if "-USD" in up or up.endswith("USD") and len(up) > 6:
            return AssetClass.CRYPTO
        if up in {"ES", "NQ", "MES", "MNQ", "RTY", "YM", "GC", "SI", "CL", "NG", "ZB"}:
            return AssetClass.FUTURES
        if len(up) > 10 and ("C" in up or "P" in up):
            return AssetClass.OPTIONS
        return AssetClass.EQUITY

    def get_contract_multiplier(self, symbol: str) -> float:
        spec = self.get_spec(symbol)
        return spec.contract_multiplier if spec else 1.0

    def get_pair_benchmark(self, symbol: str) -> Optional[str]:
        spec = self.get_spec(symbol)
        return spec.pair_benchmark if spec else None

    def get_quote(self, symbol: str) -> Optional[Quote]:
        with self._lock:
            return self._quotes.get(symbol.upper())

    def list_quotes(self, asset_class: Optional[AssetClass] = None) -> list[Quote]:
        with self._lock:
            quotes = list(self._quotes.values())
            if asset_class:
                quotes = [q for q in quotes if q.asset_class == asset_class]
            return quotes

    @staticmethod
    def _aggregate_higher_tf(bars: list[Bar], group_size: int) -> list[Bar]:
        if not bars or group_size <= 1:
            return list(bars)
        out: list[Bar] = []
        for i in range(0, len(bars), group_size):
            chunk = bars[i : i + group_size]
            if not chunk:
                continue
            out.append(
                Bar(
                    symbol=chunk[0].symbol,
                    timestamp=chunk[-1].timestamp,
                    open=chunk[0].open,
                    high=max(b.high for b in chunk),
                    low=min(b.low for b in chunk),
                    close=chunk[-1].close,
                    volume=round(sum(b.volume for b in chunk), 2),
                )
            )
        return out

    @staticmethod
    def _subdivide_lower_tf(bars: list[Bar], splits: int, step_minutes: int) -> list[Bar]:
        if not bars or splits <= 1:
            return list(bars)
        out: list[Bar] = []
        for idx, b in enumerate(bars):
            try:
                end_dt = datetime.fromisoformat(b.timestamp.replace("Z", "+00:00"))
            except ValueError:
                end_dt = datetime.now(timezone.utc)
            start_dt = end_dt - timedelta(minutes=60)
            rng = np.random.default_rng(abs(hash((b.symbol, b.timestamp, idx))) % (2**32))
            path = np.linspace(b.open, b.close, splits + 1)
            jitter = rng.normal(0.0, max(1e-6, (b.high - b.low) * 0.22), size=splits + 1)
            path[1:-1] = np.clip(path[1:-1] + jitter[1:-1], b.low, b.high)
            vol_weights = rng.dirichlet(np.ones(splits))
            for k in range(splits):
                o = float(path[k])
                c = float(path[k + 1])
                lo = min(o, c)
                hi = max(o, c)
                wick = abs(float(rng.normal(0.0, max(1e-6, (b.high - b.low) * 0.15))))
                lo = max(b.low, lo - wick)
                hi = min(b.high, hi + wick)
                ts = (start_dt + timedelta(minutes=step_minutes * (k + 1))).isoformat()
                out.append(
                    Bar(
                        symbol=b.symbol,
                        timestamp=ts,
                        open=round(o, 4),
                        high=round(max(o, c, hi), 4),
                        low=round(min(o, c, lo), 4),
                        close=round(c, 4),
                        volume=round(max(0.01, b.volume * float(vol_weights[k])), 2),
                    )
                )
        return out

    def get_bars(self, symbol: str, limit: int = 240, timeframe: str = "1h") -> list[Bar]:
        with self._lock:
            sym = symbol.upper()
            tf = (timeframe or "1h").lower()
            if tf not in SUPPORTED_TIMEFRAMES:
                tf = "1h"

            # Check SQLite persisted dataset for non-default or explicit real-data timeframes first
            if self.db is not None and tf != "1h":
                stored = self.db.list_market_bars(sym, tf, limit=limit if limit > 0 else 5000)
                if stored:
                    return stored

            base = self._bars.get(sym, [])
            if not base and self.db is not None:
                base = self.db.list_market_bars(sym, "1h", limit=1000)

            if not base:
                return []

            if tf == "1h":
                return list(base[-limit:]) if limit > 0 else list(base)
            if tf == "4h":
                agg = self._aggregate_higher_tf(base, 4)
                return agg[-limit:] if limit > 0 else agg
            if tf == "1d":
                agg = self._aggregate_higher_tf(base, 24)
                return agg[-limit:] if limit > 0 else agg

            sub_cfg = {"15m": (4, 15), "5m": (12, 5), "1m": (60, 1)}
            splits, step_min = sub_cfg[tf]
            needed_base = max(4, (limit // splits) + 3) if limit > 0 else len(base)
            sub = self._subdivide_lower_tf(base[-needed_base:], splits=splits, step_minutes=step_min)
            return sub[-limit:] if limit > 0 else sub

    def step_all(self) -> dict[str, Quote]:
        """Advance all symbols by one bar/tick in simulation and persist recorded bars."""
        with self._lock:
            self._tick_counter += 1
            now = datetime.now(timezone.utc)
            shared_shock = float(np.random.default_rng(self._seed + self._tick_counter * 17).normal(0.0, 1.0))
            updated: dict[str, Quote] = {}
            dt = 1.0 / (252.0 * 24.0)

            for symbol, spec in self._specs.items():
                rng = self._rngs[symbol]
                bars = self._bars[symbol]
                prev_close = bars[-1].close
                sigma_bar = spec.annual_vol * np.sqrt(dt)
                regime = np.sin((len(bars) + spec.seed_offset) / 24.0) * 0.4
                ret = 0.00015 * regime + sigma_bar * (0.45 * shared_shock + 0.89 * float(rng.normal(0.0, 1.0)))

                open_px = prev_close
                close_px = max(0.01, open_px * float(np.exp(ret)))
                wick_up = abs(float(rng.normal(0.0, sigma_bar * 0.65)))
                wick_dn = abs(float(rng.normal(0.0, sigma_bar * 0.65)))
                high_px = max(open_px, close_px) * (1.0 + wick_up)
                low_px = max(0.001, min(open_px, close_px) * (1.0 - wick_dn))
                vol = round(spec.base_volume * max(0.3, 1.0 + abs(float(rng.normal(0.0, 0.35)))), 2)

                bar = Bar(
                    symbol=symbol,
                    timestamp=now.isoformat(),
                    open=round(open_px, 4),
                    high=round(high_px, 4),
                    low=round(low_px, 4),
                    close=round(close_px, 4),
                    volume=vol,
                )
                bars.append(bar)
                if len(bars) > 1000:
                    del bars[: len(bars) - 1000]

                if self.db is not None:
                    self.db.upsert_market_bars(symbol, "1h", [bar], source="recorded")

                quote = self._build_quote(spec, bars)
                self._quotes[symbol] = quote
                updated[symbol] = quote

            return updated

    def set_synthetic_price(self, symbol: str, new_price: float) -> Optional[Quote]:
        """Inject an explicit market price tick (useful for testing & replay)."""
        with self._lock:
            up = symbol.upper()
            spec = self._specs.get(up)
            if not spec:
                return None
            bars = self._bars[up]
            prev = bars[-1].close
            now = datetime.now(timezone.utc).isoformat()
            bar = Bar(
                symbol=up,
                timestamp=now,
                open=round(prev, 4),
                high=round(max(prev, new_price), 4),
                low=round(min(prev, new_price), 4),
                close=round(max(0.001, new_price), 4),
                volume=spec.base_volume,
            )
            bars.append(bar)
            if self.db is not None:
                self.db.upsert_market_bars(up, "1h", [bar], source="recorded")
            quote = self._build_quote(spec, bars)
            self._quotes[up] = quote
            return quote
