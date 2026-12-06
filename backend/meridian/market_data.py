"""Multi-asset market data hub with SQLite persistence, timeframe resampling, dynamic instruments, and live ticks."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Optional

import numpy as np

from meridian.models import AssetClass, Bar, Quote
from meridian.quant.indicators import atr

if TYPE_CHECKING:
    from meridian.db import Database


SUPPORTED_TIMEFRAMES: tuple[str, ...] = ("1m", "5m", "15m", "1h", "4h", "1d")
TIMEFRAME_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}


def floor_dt_to_timeframe(dt: datetime, tf_sec: int) -> datetime:
    utc = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    epoch = int(utc.timestamp())
    floored = epoch - (epoch % max(1, int(tf_sec)))
    return datetime.fromtimestamp(floored, tz=timezone.utc)


def infer_asset_class(symbol: str) -> AssetClass:
    up = (symbol or "").upper().strip()
    if "-USD" in up or (up.endswith("USD") and len(up) > 6 and "/" not in up):
        return AssetClass.CRYPTO
    if up in {"EUR-USD", "GBP-USD", "USD-JPY", "AUD-USD"}:
        return AssetClass.FOREX
    if up in {"ES", "NQ", "MES", "MNQ", "RTY", "YM", "GC", "SI", "CL", "NG", "ZB"}:
        return AssetClass.FUTURES
    if len(up) > 10 and ("C" in up or "P" in up):
        return AssetClass.OPTIONS
    return AssetClass.EQUITY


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
    SymbolSpec("AMD", AssetClass.EQUITY, 138.0, 0.44, 2.5, 1.0, 220_000.0, "QQQ", 154),
    SymbolSpec("IWM", AssetClass.EQUITY, 228.0, 0.22, 2.0, 1.0, 185_000.0, "SPY", 165),
    SymbolSpec("PLTR", AssetClass.EQUITY, 68.0, 0.56, 3.5, 1.0, 290_000.0, "QQQ", 176),
    SymbolSpec("MES", AssetClass.FUTURES, 6_045.0, 0.16, 1.5, 5.0, 140_000.0, "MNQ", 187),
    SymbolSpec("MNQ", AssetClass.FUTURES, 21_340.0, 0.22, 2.0, 2.0, 115_000.0, "MES", 198),
)


class MarketDataHub:
    """Multi-asset OHLCV & L1 quote hub with SQLite recording, live feeds, and real-time sub-bar ticks."""

    def __init__(
        self,
        initial_bars: int = 340,
        seed: int = 42,
        db: Optional["Database"] = None,
        mode: str = "simulated",
        bar_timeframe: str = "1h",
        sim_time_scale: float = 1.0,
    ) -> None:
        self._lock = threading.RLock()
        self._seed = seed
        self._initial_bars = initial_bars
        self.db = db
        self.mode: str = mode if mode in {"live", "simulated"} else "live"
        tf_norm = (bar_timeframe or "1h").lower()
        self.bar_timeframe: str = tf_norm if tf_norm in SUPPORTED_TIMEFRAMES else "1h"
        self.sim_time_scale: float = max(0.01, float(sim_time_scale))
        self._specs: dict[str, SymbolSpec] = {s.symbol: s for s in DEFAULT_UNIVERSE}
        self._bars: dict[str, list[Bar]] = {}
        self._tf_bars: dict[tuple[str, str], list[Bar]] = {}
        self._quotes: dict[str, Quote] = {}
        self._sources: dict[str, str] = {}
        self._prev_closes: dict[str, float] = {}
        self._live_bids: dict[str, float] = {}
        self._live_asks: dict[str, float] = {}
        self._prev_rets: dict[str, float] = {}
        self._rngs: dict[str, np.random.Generator] = {}
        self._quote_received_mono: dict[str, float] = {}
        self._tick_counter = 0
        self.last_live_sync_at: Optional[str] = None
        now_utc = datetime.now(timezone.utc)
        self._sim_clock_dt: datetime = now_utc
        self._last_step_wall: float = time.monotonic()
        tf_sec = TIMEFRAME_SECONDS.get(self.bar_timeframe, 3600)
        self._base_time = floor_dt_to_timeframe(now_utc, tf_sec) - timedelta(seconds=tf_sec * max(0, initial_bars - 1))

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
            "Small Account Core ($1K Fractional + Crypto)",
            "paper",
            "Liquid fractional equities, ETFs, and 24/7 crypto pairs optimized for $1,000+ autonomous accounts",
        )
        for s in ("SPY", "QQQ", "AAPL", "NVDA", "MSFT", "AMD", "IWM", "PLTR", "BTC-USD", "ETH-USD", "SOL-USD"):
            self.db.add_watchlist_symbol("wl-paper-core", s)

        self.db.upsert_watchlist(
            "wl-live-core",
            "Live Execution Basket",
            "live",
            "High-liquidity symbols approved for live broker routing",
        )
        for s in ("SPY", "QQQ", "NVDA", "AMD", "BTC-USD", "ES", "MES"):
            self.db.add_watchlist_symbol("wl-live-core", s)

        self.db.upsert_watchlist(
            "wl-custom-scalp",
            "Scalping & ORB Focus",
            "custom",
            "High-volatility intraday & 24/7 crypto scalping focus list",
        )
        for s in ("NVDA", "AMD", "PLTR", "BTC-USD", "SOL-USD", "ES", "NQ", "MES", "MNQ"):
            self.db.add_watchlist_symbol("wl-custom-scalp", s)

        self.db.upsert_watchlist(
            "wl-futures-fx",
            "Futures & Forex Desk",
            "custom",
            "Micro & standard CME futures and FX pairs",
        )
        for s in ("MES", "MNQ", "ES", "NQ", "GC", "CL", "EUR-USD"):
            self.db.add_watchlist_symbol("wl-futures-fx", s)

    def _generate_bars_for_spec(self, spec: SymbolSpec, n_bars: int, market_factor: Optional[np.ndarray] = None) -> list[Bar]:
        rng = np.random.default_rng(self._seed + spec.seed_offset)
        self._rngs[spec.symbol] = rng
        if market_factor is None:
            market_factor = np.random.default_rng(self._seed).normal(0.0, 1.0, size=n_bars + 2)

        tf_sec = TIMEFRAME_SECONDS.get(self.bar_timeframe, 3600)
        dt = float(tf_sec) / (252.0 * 86400.0)
        sigma_bar = spec.annual_vol * np.sqrt(dt)
        price = spec.base_price
        prev_ret = 0.0
        bars: list[Bar] = []

        for i in range(n_bars):
            ts = (self._base_time + timedelta(seconds=tf_sec * i)).isoformat()
            regime_wave = np.sin((i + spec.seed_offset) / 26.0) * 0.45
            corr_component = 0.48 * market_factor[i]
            idio_component = 0.85 * rng.normal(0.0, 1.0)
            drift = 0.00018 * (tf_sec / 3600.0) * regime_wave + 0.22 * prev_ret
            ret = drift + sigma_bar * (corr_component + idio_component)
            prev_ret = float(ret)

            open_px = price
            close_px = max(0.01, open_px * float(np.exp(ret)))
            wick_up = abs(float(rng.normal(0.0, sigma_bar * 0.35)))
            wick_dn = abs(float(rng.normal(0.0, sigma_bar * 0.35)))
            high_px = max(open_px, close_px) * (1.0 + wick_up)
            low_px = max(0.001, min(open_px, close_px) * (1.0 - wick_dn))
            vol_mult = 1.0 + abs(ret) / max(sigma_bar, 1e-6) * 0.55 + abs(float(rng.normal(0.0, 0.25)))
            volume = round(spec.base_volume * (tf_sec / 3600.0) * max(0.25, vol_mult), 2)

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
        self._prev_rets[spec.symbol] = prev_ret
        return bars

    def _bootstrap(self, n_bars: int) -> None:
        master_rng = np.random.default_rng(self._seed)
        market_factor = master_rng.normal(0.0, 1.0, size=n_bars + 2)

        for spec in self._specs.values():
            if self.db is not None:
                stored = self.db.list_market_bars(spec.symbol, "1h", limit=1000)
                if len(stored) >= min(n_bars, 120):
                    src = self.db.list_market_bars_latest_source(spec.symbol, "1h") or "recorded"
                    self._sources[spec.symbol] = "simulated" if src == "recorded" else src
                    self._rngs[spec.symbol] = np.random.default_rng(self._seed + spec.seed_offset)
                    self._bars[spec.symbol] = stored
                    self._quotes[spec.symbol] = self._build_quote(spec, stored)
                    self._quote_received_mono[spec.symbol] = time.monotonic()
                    if self._quotes[spec.symbol].is_live:
                        self.last_live_sync_at = stored[-1].timestamp
                    continue

            bars = self._generate_bars_for_spec(spec, n_bars, market_factor=market_factor)
            self._sources[spec.symbol] = "simulated"
            self._bars[spec.symbol] = bars
            self._quotes[spec.symbol] = self._build_quote(spec, bars)
            self._quote_received_mono[spec.symbol] = time.monotonic()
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
            self._sources[sym] = "simulated"
            self._bars[sym] = bars
            quote = self._build_quote(normalized, bars)
            self._quotes[sym] = quote
            self._quote_received_mono[sym] = time.monotonic()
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
            self._sources.pop(sym, None)
            self._prev_closes.pop(sym, None)
            self._live_bids.pop(sym, None)
            self._live_asks.pop(sym, None)
            self._rngs.pop(sym, None)
            self._quote_received_mono.pop(sym, None)
            if self.db is not None:
                self.db.delete_instrument(sym)
            return existed

    def _build_quote(self, spec: SymbolSpec, bars: list[Bar]) -> Quote:
        last_bar = bars[-1]
        last = float(last_bar.close)
        prev_close = self._prev_closes.get(spec.symbol)
        if not prev_close or prev_close <= 0.0:
            prev_close = bars[-24].close if len(bars) >= 24 else bars[0].open

        bid = self._live_bids.get(spec.symbol)
        ask = self._live_asks.get(spec.symbol)
        if bid is None or ask is None or bid <= 0.0 or ask < bid:
            half_spread = last * (spec.spread_bps / 10_000.0) * 0.5
            bid = max(0.0001, last - half_spread)
            ask = last + half_spread

        highs = np.array([b.high for b in bars[-60:]], dtype=float)
        lows = np.array([b.low for b in bars[-60:]], dtype=float)
        closes = np.array([b.close for b in bars[-60:]], dtype=float)
        atr_vals = atr(highs, lows, closes, period=14)
        latest_atr = float(atr_vals[-1]) if len(atr_vals) else max(last * 0.01, 1e-4)
        change_pct = ((last - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
        decimals = 4 if spec.asset_class == AssetClass.FOREX else 2
        src = self._sources.get(spec.symbol, "simulated")
        is_live = src not in {"simulated", "recorded"}
        return Quote(
            symbol=spec.symbol,
            asset_class=spec.asset_class,
            bid=round(float(bid), decimals),
            ask=round(float(ask), decimals),
            last=round(last, decimals),
            prev_close=round(float(prev_close), decimals),
            change_pct=round(change_pct, 3),
            volume=last_bar.volume,
            atr=round(max(latest_atr, last * 0.002), 4),
            contract_multiplier=spec.contract_multiplier,
            data_source=src,
            is_live=is_live,
            timestamp=last_bar.timestamp,
        )

    def live_quotes_count(self) -> int:
        with self._lock:
            return sum(1 for q in self._quotes.values() if q.is_live)

    def quote_age_ms(self, symbol: str) -> float:
        with self._lock:
            sym = symbol.upper()
            mono = self._quote_received_mono.get(sym)
            if mono is None or sym not in self._quotes:
                return float("inf")
            return round(max(0.0, (time.monotonic() - mono) * 1000.0), 3)

    def stale_symbols(self, max_age_sec: float = 90.0) -> dict[str, float]:
        with self._lock:
            now = time.monotonic()
            threshold = max(0.0, float(max_age_sec))
            stale: dict[str, float] = {}
            for sym, quote in self._quotes.items():
                if not quote.is_live:
                    continue
                mono = self._quote_received_mono.get(sym)
                if mono is None:
                    stale[sym] = float("inf")
                    continue
                age_sec = max(0.0, now - mono)
                if age_sec > threshold:
                    stale[sym] = round(age_sec, 4)
            return stale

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
        base_minutes = max(1, splits * step_minutes)
        for idx, b in enumerate(bars):
            try:
                end_dt = datetime.fromisoformat(b.timestamp.replace("Z", "+00:00"))
            except ValueError:
                end_dt = datetime.now(timezone.utc)
            start_dt = end_dt - timedelta(minutes=base_minutes)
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

    def bar_seconds_remaining(self, now_utc: Optional[datetime] = None) -> int:
        with self._lock:
            tf_sec = TIMEFRAME_SECONDS.get(self.bar_timeframe, 3600)
            ref = now_utc or (datetime.now(timezone.utc) if self.mode == "live" else self._sim_clock_dt)
            bucket_start = floor_dt_to_timeframe(ref, tf_sec)
            elapsed = max(0.0, (ref - bucket_start).total_seconds())
            return max(0, int(round(tf_sec - elapsed)))

    def set_timing(
        self,
        *,
        bar_timeframe: Optional[str] = None,
        sim_time_scale: Optional[float] = None,
    ) -> dict[str, Any]:
        """Hot-reconfigure active bar timeframe and simulated speed scale without interrupting streams."""
        with self._lock:
            if bar_timeframe is not None:
                tf = bar_timeframe.strip().lower()
                if tf not in SUPPORTED_TIMEFRAMES:
                    raise ValueError(f"Unsupported timeframe '{bar_timeframe}'; choose from {', '.join(SUPPORTED_TIMEFRAMES)}")
                if tf != self.bar_timeframe:
                    new_bars_map: dict[str, list[Bar]] = {}
                    for sym in self._specs:
                        cur = self.get_bars(sym, limit=340, timeframe=tf)
                        if cur:
                            new_bars_map[sym] = cur
                    for sym, resampled in new_bars_map.items():
                        self._bars[sym] = resampled
                    self._tf_bars.clear()
                    self.bar_timeframe = tf
                    now_utc = datetime.now(timezone.utc)
                    self._sim_clock_dt = now_utc
                    tf_sec = TIMEFRAME_SECONDS.get(tf, 3600)
                    # Align latest bar bucket so forming ticks continue smoothly inside current bucket
                    cur_bucket_iso = floor_dt_to_timeframe(now_utc, tf_sec).isoformat()
                    for sym, sym_bars in self._bars.items():
                        if sym_bars:
                            sym_bars[-1] = sym_bars[-1].model_copy(update={"timestamp": cur_bucket_iso})
            if sim_time_scale is not None:
                scale = float(sim_time_scale)
                self.sim_time_scale = max(0.01, min(3600.0, scale))
            self._last_step_wall = time.monotonic()
            return {
                "bar_timeframe": self.bar_timeframe,
                "sim_time_scale": self.sim_time_scale,
                "bar_seconds_remaining": self.bar_seconds_remaining(),
            }

    def get_bars(self, symbol: str, limit: int = 240, timeframe: str = "1h") -> list[Bar]:
        with self._lock:
            sym = symbol.upper()
            tf = (timeframe or self.bar_timeframe or "1h").lower()
            if tf not in SUPPORTED_TIMEFRAMES:
                tf = self.bar_timeframe

            base_tf = self.bar_timeframe or "1h"
            base_sec = TIMEFRAME_SECONDS.get(base_tf, 3600)
            req_sec = TIMEFRAME_SECONDS.get(tf, 3600)

            # Check SQLite persisted dataset for non-active real-data timeframes first
            if self.db is not None and tf != base_tf:
                stored = self.db.list_market_bars(sym, tf, limit=limit if limit > 0 else 5000)
                if stored:
                    return stored

            base = self._bars.get(sym, [])
            if not base and self.db is not None:
                base = self.db.list_market_bars(sym, base_tf, limit=1000)

            if not base:
                return []

            if req_sec == base_sec:
                return list(base[-limit:]) if limit > 0 else list(base)
            if req_sec > base_sec:
                group = max(2, req_sec // base_sec)
                agg = self._aggregate_higher_tf(base, group)
                return agg[-limit:] if limit > 0 else agg

            splits = max(2, base_sec // req_sec)
            step_min = max(1, req_sec // 60)
            needed_base = max(4, (limit // splits) + 3) if limit > 0 else len(base)
            sub = self._subdivide_lower_tf(base[-needed_base:], splits=splits, step_minutes=step_min)
            return sub[-limit:] if limit > 0 else sub

    def step_all(self, elapsed_wall_sec: Optional[float] = None) -> dict[str, Quote]:
        """Advance simulated markets in real-time sub-bar increments; roll over candles only at timeframe boundaries."""
        with self._lock:
            self._tick_counter += 1
            now_wall = time.monotonic()
            if elapsed_wall_sec is not None:
                dt_wall = max(0.05, float(elapsed_wall_sec))
            else:
                dt_wall = max(0.25, min(60.0, now_wall - self._last_step_wall))
            self._last_step_wall = now_wall

            sim_dt_sec = max(0.05, dt_wall * self.sim_time_scale)
            if elapsed_wall_sec is None and abs(self.sim_time_scale - 1.0) < 1e-6:
                now_real = datetime.now(timezone.utc)
                self._sim_clock_dt = now_real if now_real > self._sim_clock_dt else (self._sim_clock_dt + timedelta(seconds=sim_dt_sec))
            else:
                self._sim_clock_dt = self._sim_clock_dt + timedelta(seconds=sim_dt_sec)

            tf_sec = TIMEFRAME_SECONDS.get(self.bar_timeframe, 3600)
            bucket_dt = floor_dt_to_timeframe(self._sim_clock_dt, tf_sec)
            bucket_iso = bucket_dt.isoformat()
            shared_shock = float(np.random.default_rng(self._seed + self._tick_counter * 17).normal(0.0, 1.0))
            updated: dict[str, Quote] = {}
            dt_years = sim_dt_sec / (252.0 * 86400.0)
            frac_of_bar = max(0.0005, min(1.0, sim_dt_sec / float(tf_sec)))

            for symbol, spec in self._specs.items():
                rng = self._rngs[symbol]
                bars = self._bars[symbol]
                prev_close = bars[-1].close
                sigma_tick = spec.annual_vol * np.sqrt(dt_years)
                regime = np.sin((len(bars) + spec.seed_offset) / 24.0) * 0.4
                prev_ret = self._prev_rets.get(symbol, 0.0)
                ret = (
                    0.00015 * (sim_dt_sec / 3600.0) * regime
                    + 0.15 * prev_ret
                    + sigma_tick * (0.45 * shared_shock + 0.85 * float(rng.normal(0.0, 1.0)))
                )
                self._prev_rets[symbol] = float(ret)

                px_prec = 5 if spec.asset_class == AssetClass.FOREX else 4
                close_px = max(0.0001, round(prev_close * float(np.exp(ret)), px_prec))
                tick_vol = round(
                    spec.base_volume * (tf_sec / 3600.0) * frac_of_bar * max(0.3, 1.0 + abs(float(rng.normal(0.0, 0.35)))),
                    2,
                )

                same_bucket = False
                if bars:
                    try:
                        last_dt = datetime.fromisoformat(bars[-1].timestamp.replace("Z", "+00:00"))
                        same_bucket = floor_dt_to_timeframe(last_dt, tf_sec) == bucket_dt
                    except ValueError:
                        same_bucket = False

                if bars and same_bucket:
                    cur = bars[-1]
                    cur.high = round(max(cur.high, close_px), px_prec)
                    cur.low = round(min(cur.low, close_px), px_prec)
                    cur.close = close_px
                    cur.volume = round(cur.volume + tick_vol, 2)
                    cur.timestamp = bucket_iso
                    persisted_bar = cur
                else:
                    wick_up = abs(float(rng.normal(0.0, sigma_tick * 0.35)))
                    wick_dn = abs(float(rng.normal(0.0, sigma_tick * 0.35)))
                    high_px = round(max(prev_close, close_px) * (1.0 + wick_up), px_prec)
                    low_px = round(max(0.0001, min(prev_close, close_px) * (1.0 - wick_dn)), px_prec)
                    persisted_bar = Bar(
                        symbol=symbol,
                        timestamp=bucket_iso,
                        open=round(prev_close, px_prec),
                        high=high_px,
                        low=low_px,
                        close=close_px,
                        volume=max(0.01, tick_vol),
                    )
                    bars.append(persisted_bar)
                    if len(bars) > 1000:
                        del bars[: len(bars) - 1000]

                self._sources[symbol] = "simulated"
                self._live_bids.pop(symbol, None)
                self._live_asks.pop(symbol, None)
                self._prev_closes.pop(symbol, None)

                if self.db is not None:
                    self.db.upsert_market_bars(symbol, self.bar_timeframe, [persisted_bar], source="recorded")

                quote = self._build_quote(spec, bars)
                self._quotes[symbol] = quote
                self._quote_received_mono[symbol] = time.monotonic()
                updated[symbol] = quote

            return updated

    def replace_bars_from_live(
        self,
        symbol: str,
        bars: list[Bar],
        source: str,
        live_price: Optional[float] = None,
        bid: Optional[float] = None,
        ask: Optional[float] = None,
        prev_close: Optional[float] = None,
    ) -> Optional[Quote]:
        """Replace a symbol's bar history and live quote cleanly from a real external market feed."""
        if not bars:
            return None
        with self._lock:
            sym = symbol.upper()
            spec = self._specs.get(sym)
            if not spec:
                return None

            clean = sorted(bars, key=lambda b: b.timestamp)[-1000:]
            self._bars[sym] = clean
            self._sources[sym] = source

            if bid is not None and bid > 0.0 and ask is not None and ask >= bid:
                self._live_bids[sym] = float(bid)
                self._live_asks[sym] = float(ask)
            else:
                self._live_bids.pop(sym, None)
                self._live_asks.pop(sym, None)

            if prev_close is not None and prev_close > 0.0:
                self._prev_closes[sym] = float(prev_close)
            else:
                self._prev_closes.pop(sym, None)

            if self.db is not None:
                self.db.delete_market_bars_by_source(sym, self.bar_timeframe, ("recorded", "simulated"))
                self.db.upsert_market_bars(sym, self.bar_timeframe, clean, source=source)

            if live_price is not None and live_price > 0.0:
                self.apply_live_quote(
                    symbol=sym,
                    last=live_price,
                    bid=bid,
                    ask=ask,
                    prev_close=prev_close,
                    source=source,
                )

            quote = self._build_quote(spec, self._bars[sym])
            self._quotes[sym] = quote
            self._quote_received_mono[sym] = time.monotonic()
            self.last_live_sync_at = datetime.now(timezone.utc).isoformat()
            return quote

    def apply_live_quote(
        self,
        symbol: str,
        last: float,
        bid: Optional[float] = None,
        ask: Optional[float] = None,
        prev_close: Optional[float] = None,
        volume: Optional[float] = None,
        source: str = "yahoo",
        timestamp: Optional[str] = None,
    ) -> Optional[Quote]:
        """Update live bid/ask/last quote & current forming candle from external market telemetry without random drift."""
        if last <= 0.0:
            return None
        with self._lock:
            sym = symbol.upper()
            spec = self._specs.get(sym)
            if not spec:
                return None

            ts_str = timestamp or datetime.now(timezone.utc).isoformat()
            try:
                now_dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            except ValueError:
                now_dt = datetime.now(timezone.utc)
                ts_str = now_dt.isoformat()

            self._sources[sym] = source
            if bid is not None and bid > 0.0 and ask is not None and ask >= bid:
                self._live_bids[sym] = float(bid)
                self._live_asks[sym] = float(ask)
            else:
                self._live_bids.pop(sym, None)
                self._live_asks.pop(sym, None)

            if prev_close is not None and prev_close > 0.0:
                self._prev_closes[sym] = float(prev_close)

            bars = self._bars.setdefault(sym, [])
            tf_sec = TIMEFRAME_SECONDS.get(self.bar_timeframe, 3600)
            now_bucket = floor_dt_to_timeframe(now_dt, tf_sec)
            same_bucket = False
            if bars:
                try:
                    last_dt = datetime.fromisoformat(bars[-1].timestamp.replace("Z", "+00:00"))
                    same_bucket = floor_dt_to_timeframe(last_dt, tf_sec) == now_bucket
                except ValueError:
                    same_bucket = False

            if bars and same_bucket:
                cur = bars[-1]
                cur.high = round(max(cur.high, last), 4)
                cur.low = round(min(cur.low, last), 4)
                cur.close = round(float(last), 4)
                if volume is not None and volume > 0.0:
                    cur.volume = round(max(cur.volume, float(volume)), 2)
                cur.timestamp = now_bucket.isoformat()
                persisted_bar = cur
            else:
                prev_px = bars[-1].close if bars else float(last)
                new_bar = Bar(
                    symbol=sym,
                    timestamp=now_bucket.isoformat(),
                    open=round(prev_px, 4),
                    high=round(max(prev_px, last), 4),
                    low=round(min(prev_px, last), 4),
                    close=round(float(last), 4),
                    volume=round(float(volume), 2) if (volume is not None and volume > 0.0) else spec.base_volume,
                )
                bars.append(new_bar)
                if len(bars) > 1000:
                    del bars[: len(bars) - 1000]
                persisted_bar = new_bar

            if self.db is not None:
                self.db.upsert_market_bars(sym, self.bar_timeframe, [persisted_bar], source=source)

            quote = self._build_quote(spec, bars)
            self._quotes[sym] = quote
            self._quote_received_mono[sym] = time.monotonic()
            self.last_live_sync_at = ts_str
            return quote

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
            self._quote_received_mono[up] = time.monotonic()
            return quote
