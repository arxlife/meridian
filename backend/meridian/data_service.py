"""Dynamic broker instrument lookup, historical real-data fetching, and CSV/JSON import/export."""

from __future__ import annotations

import csv
import io
import math
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from meridian.adapters.registry import AdapterRegistry
from meridian.db import Database
from meridian.market_data import DEFAULT_UNIVERSE, MarketDataHub, SymbolSpec
from meridian.models import AssetClass, Bar


CATALOG_INSTRUMENTS: tuple[dict[str, Any], ...] = (
    # Equities & ETFs
    {"symbol": "TSLA", "name": "Tesla Inc.", "asset_class": "equity", "exchange": "NASDAQ", "contract_multiplier": 1.0, "spread_bps": 2.5, "base_price": 365.0, "annual_vol": 0.55, "pair_benchmark": "QQQ"},
    {"symbol": "AMD", "name": "Advanced Micro Devices", "asset_class": "equity", "exchange": "NASDAQ", "contract_multiplier": 1.0, "spread_bps": 2.5, "base_price": 142.0, "annual_vol": 0.48, "pair_benchmark": "NVDA"},
    {"symbol": "META", "name": "Meta Platforms Inc.", "asset_class": "equity", "exchange": "NASDAQ", "contract_multiplier": 1.0, "spread_bps": 2.0, "base_price": 612.0, "annual_vol": 0.34, "pair_benchmark": "QQQ"},
    {"symbol": "AMZN", "name": "Amazon.com Inc.", "asset_class": "equity", "exchange": "NASDAQ", "contract_multiplier": 1.0, "spread_bps": 2.0, "base_price": 218.0, "annual_vol": 0.30, "pair_benchmark": "QQQ"},
    {"symbol": "GOOGL", "name": "Alphabet Inc.", "asset_class": "equity", "exchange": "NASDAQ", "contract_multiplier": 1.0, "spread_bps": 2.0, "base_price": 176.0, "annual_vol": 0.28, "pair_benchmark": "QQQ"},
    {"symbol": "COIN", "name": "Coinbase Global Inc.", "asset_class": "equity", "exchange": "NASDAQ", "contract_multiplier": 1.0, "spread_bps": 4.0, "base_price": 312.0, "annual_vol": 0.72, "pair_benchmark": "BTC-USD"},
    {"symbol": "PLTR", "name": "Palantir Technologies", "asset_class": "equity", "exchange": "NASDAQ", "contract_multiplier": 1.0, "spread_bps": 3.5, "base_price": 71.0, "annual_vol": 0.62, "pair_benchmark": "QQQ"},
    {"symbol": "IWM", "name": "iShares Russell 2000 ETF", "asset_class": "equity", "exchange": "NYSE ARCA", "contract_multiplier": 1.0, "spread_bps": 2.0, "base_price": 241.0, "annual_vol": 0.22, "pair_benchmark": "SPY"},
    {"symbol": "DIA", "name": "SPDR Dow Jones ETF", "asset_class": "equity", "exchange": "NYSE ARCA", "contract_multiplier": 1.0, "spread_bps": 2.0, "base_price": 448.0, "annual_vol": 0.15, "pair_benchmark": "SPY"},
    {"symbol": "TLT", "name": "iShares 20+ Year Treasury ETF", "asset_class": "equity", "exchange": "NASDAQ", "contract_multiplier": 1.0, "spread_bps": 2.5, "base_price": 93.5, "annual_vol": 0.16, "pair_benchmark": "SPY"},
    {"symbol": "MSTR", "name": "MicroStrategy Inc.", "asset_class": "equity", "exchange": "NASDAQ", "contract_multiplier": 1.0, "spread_bps": 5.0, "base_price": 388.0, "annual_vol": 0.92, "pair_benchmark": "BTC-USD"},
    {"symbol": "SMCI", "name": "Super Micro Computer", "asset_class": "equity", "exchange": "NASDAQ", "contract_multiplier": 1.0, "spread_bps": 5.5, "base_price": 44.0, "annual_vol": 0.85, "pair_benchmark": "NVDA"},
    # Crypto
    {"symbol": "AVAX-USD", "name": "Avalanche / USD", "asset_class": "crypto", "exchange": "KRAKEN", "contract_multiplier": 1.0, "spread_bps": 9.0, "base_price": 49.5, "annual_vol": 0.82, "pair_benchmark": "ETH-USD"},
    {"symbol": "DOGE-USD", "name": "Dogecoin / USD", "asset_class": "crypto", "exchange": "KRAKEN", "contract_multiplier": 1.0, "spread_bps": 10.0, "base_price": 0.42, "annual_vol": 0.95, "pair_benchmark": "BTC-USD"},
    {"symbol": "XRP-USD", "name": "XRP / USD", "asset_class": "crypto", "exchange": "KRAKEN", "contract_multiplier": 1.0, "spread_bps": 8.5, "base_price": 2.45, "annual_vol": 0.88, "pair_benchmark": "BTC-USD"},
    {"symbol": "LINK-USD", "name": "Chainlink / USD", "asset_class": "crypto", "exchange": "KRAKEN", "contract_multiplier": 1.0, "spread_bps": 9.0, "base_price": 24.8, "annual_vol": 0.78, "pair_benchmark": "ETH-USD"},
    {"symbol": "ADA-USD", "name": "Cardano / USD", "asset_class": "crypto", "exchange": "KRAKEN", "contract_multiplier": 1.0, "spread_bps": 9.5, "base_price": 1.18, "annual_vol": 0.84, "pair_benchmark": "BTC-USD"},
    # Futures
    {"symbol": "MES", "name": "Micro E-mini S&P 500", "asset_class": "futures", "exchange": "CME", "contract_multiplier": 5.0, "spread_bps": 1.5, "base_price": 6045.0, "annual_vol": 0.16, "pair_benchmark": "MNQ"},
    {"symbol": "MNQ", "name": "Micro E-mini Nasdaq 100", "asset_class": "futures", "exchange": "CME", "contract_multiplier": 2.0, "spread_bps": 2.0, "base_price": 21340.0, "annual_vol": 0.22, "pair_benchmark": "MES"},
    {"symbol": "RTY", "name": "E-mini Russell 2000", "asset_class": "futures", "exchange": "CME", "contract_multiplier": 50.0, "spread_bps": 2.5, "base_price": 2415.0, "annual_vol": 0.22, "pair_benchmark": "ES"},
    {"symbol": "YM", "name": "E-mini Dow ($5)", "asset_class": "futures", "exchange": "CBOT", "contract_multiplier": 5.0, "spread_bps": 2.0, "base_price": 44820.0, "annual_vol": 0.15, "pair_benchmark": "ES"},
    {"symbol": "SI", "name": "Silver Futures", "asset_class": "futures", "exchange": "COMEX", "contract_multiplier": 5000.0, "spread_bps": 3.5, "base_price": 31.4, "annual_vol": 0.28, "pair_benchmark": "GC"},
    {"symbol": "NG", "name": "Henry Hub Natural Gas", "asset_class": "futures", "exchange": "NYMEX", "contract_multiplier": 10000.0, "spread_bps": 5.0, "base_price": 3.18, "annual_vol": 0.52, "pair_benchmark": "CL"},
    {"symbol": "ZB", "name": "30-Year U.S. Treasury Bond", "asset_class": "futures", "exchange": "CBOT", "contract_multiplier": 1000.0, "spread_bps": 2.0, "base_price": 117.5, "annual_vol": 0.14, "pair_benchmark": "ES"},
    # Forex
    {"symbol": "GBP-USD", "name": "British Pound / USD", "asset_class": "forex", "exchange": "FX", "contract_multiplier": 10000.0, "spread_bps": 1.4, "base_price": 1.274, "annual_vol": 0.09, "pair_benchmark": "EUR-USD"},
    {"symbol": "USD-JPY", "name": "USD / Japanese Yen", "asset_class": "forex", "exchange": "FX", "contract_multiplier": 1000.0, "spread_bps": 1.5, "base_price": 150.2, "annual_vol": 0.10, "pair_benchmark": "EUR-USD"},
)


def _infer_asset_class(symbol: str) -> str:
    up = symbol.upper()
    if "-USD" in up or "/USD" in up or up.endswith("USDT"):
        if up in {"EUR-USD", "GBP-USD", "USD-JPY", "AUD-USD", "USD-CAD", "USD-CHF"}:
            return "forex"
        return "crypto"
    if up in {"ES", "NQ", "MES", "MNQ", "RTY", "YM", "GC", "SI", "CL", "NG", "ZB", "ZN"}:
        return "futures"
    return "equity"


async def lookup_instruments(
    query: str,
    broker: str = "auto",
    adapters: Optional[AdapterRegistry] = None,
    market_data: Optional[MarketDataHub] = None,
) -> list[dict[str, Any]]:
    """Search instruments dynamically across active/configured brokers + multi-asset catalog."""
    q = query.strip()
    q_up = q.upper()
    results_by_sym: dict[str, dict[str, Any]] = {}

    def _add(item: dict[str, Any]) -> None:
        sym = str(item["symbol"]).upper()
        if sym not in results_by_sym:
            results_by_sym[sym] = {**item, "symbol": sym}

    # 1) Include currently active universe specs
    for spec in DEFAULT_UNIVERSE:
        if not q_up or q_up in spec.symbol:
            _add(
                {
                    "symbol": spec.symbol,
                    "name": spec.symbol,
                    "asset_class": spec.asset_class.value,
                    "exchange": "MERIDIAN",
                    "contract_multiplier": spec.contract_multiplier,
                    "spread_bps": spec.spread_bps,
                    "base_price": spec.base_price,
                    "annual_vol": spec.annual_vol,
                    "pair_benchmark": spec.pair_benchmark,
                    "source": "meridian-universe",
                }
            )

    if market_data:
        for sym in market_data.symbols():
            sp = market_data.get_spec(sym)
            if sp and (not q_up or q_up in sp.symbol):
                _add(
                    {
                        "symbol": sp.symbol,
                        "name": sp.symbol,
                        "asset_class": sp.asset_class.value,
                        "exchange": "ACTIVE",
                        "contract_multiplier": sp.contract_multiplier,
                        "spread_bps": sp.spread_bps,
                        "base_price": sp.base_price,
                        "annual_vol": sp.annual_vol,
                        "pair_benchmark": sp.pair_benchmark,
                        "source": "active-universe",
                    }
                )

    # 2) Search curated multi-asset catalog
    for entry in CATALOG_INSTRUMENTS:
        if not q_up or q_up in entry["symbol"] or q_up in entry["name"].upper():
            _add({**entry, "source": "catalog"})

    # 3) Dynamic live broker lookup when query >= 2 chars (short timeout, never breaks offline)
    broker_clean = (broker or "auto").lower()
    if len(q_up) >= 2 and adapters is not None:
        # Kraken public AssetPairs lookup
        if broker_clean in {"auto", "kraken"}:
            try:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    r = await client.get("https://api.kraken.com/0/public/AssetPairs")
                    if r.status_code == 200:
                        pairs = r.json().get("result", {})
                        count = 0
                        for _, info in pairs.items():
                            wsname = str(info.get("wsname", ""))
                            alt = str(info.get("altname", ""))
                            norm = wsname.replace("/", "-") if "/" in wsname else alt
                            if q_up in norm.upper() or q_up in alt.upper():
                                _add(
                                    {
                                        "symbol": norm.upper(),
                                        "name": f"Kraken {wsname or alt}",
                                        "asset_class": "crypto",
                                        "exchange": "KRAKEN",
                                        "contract_multiplier": 1.0,
                                        "spread_bps": 8.0,
                                        "base_price": 100.0,
                                        "annual_vol": 0.65,
                                        "pair_benchmark": "BTC-USD",
                                        "source": "broker:kraken",
                                    }
                                )
                                count += 1
                                if count >= 8:
                                    break
            except Exception:
                pass

        # Alpaca configured asset lookup
        if broker_clean in {"auto", "alpaca"}:
            try:
                alpaca = adapters.get("alpaca")
                if alpaca.is_configured():
                    async with httpx.AsyncClient(timeout=3.0) as client:
                        r = await client.get(
                            f"{alpaca.base_url}/v2/assets",
                            params={"status": "active"},
                            headers=alpaca._headers(),  # type: ignore[attr-defined]
                        )
                        if r.status_code == 200:
                            matches = 0
                            for a in r.json():
                                sym = str(a.get("symbol", "")).upper()
                                name = str(a.get("name", sym))
                                if q_up in sym or q_up in name.upper():
                                    ac = "crypto" if a.get("class") == "crypto" else "equity"
                                    _add(
                                        {
                                            "symbol": sym.replace("/", "-"),
                                            "name": name,
                                            "asset_class": ac,
                                            "exchange": str(a.get("exchange", "ALPACA")),
                                            "contract_multiplier": 1.0,
                                            "spread_bps": 2.5,
                                            "base_price": 100.0,
                                            "annual_vol": 0.30,
                                            "source": "broker:alpaca",
                                        }
                                    )
                                    matches += 1
                                    if matches >= 8:
                                        break
            except Exception:
                pass

        # IBKR Client Portal search
        if broker_clean in {"auto", "ibkr"}:
            try:
                ibkr = adapters.get("ibkr")
                if ibkr.is_configured():
                    async with httpx.AsyncClient(timeout=3.0, verify=False) as client:
                        r = await client.get(
                            f"{ibkr.base_url}/iserver/secdef/search",  # type: ignore[attr-defined]
                            params={"symbol": q_up},
                        )
                        if r.status_code == 200 and isinstance(r.json(), list):
                            for row in r.json()[:6]:
                                sym = str(row.get("symbol", q_up)).upper()
                                _add(
                                    {
                                        "symbol": sym,
                                        "name": str(row.get("companyName", sym)),
                                        "asset_class": _infer_asset_class(sym),
                                        "exchange": str(row.get("description", "IBKR")),
                                        "contract_multiplier": 1.0,
                                        "spread_bps": 2.5,
                                        "base_price": 100.0,
                                        "annual_vol": 0.25,
                                        "source": "broker:ibkr",
                                    }
                                )
            except Exception:
                pass

    # 4) Always provide exact typed ticker as custom addable option if not already matched
    if q_up and q_up not in results_by_sym:
        inferred = _infer_asset_class(q_up)
        _add(
            {
                "symbol": q_up,
                "name": f"Custom {q_up}",
                "asset_class": inferred,
                "exchange": broker_clean.upper() if broker_clean != "auto" else "CUSTOM",
                "contract_multiplier": 50.0 if inferred == "futures" else (10000.0 if inferred == "forex" else 1.0),
                "spread_bps": 6.0 if inferred == "crypto" else 2.5,
                "base_price": 100.0,
                "annual_vol": 0.55 if inferred == "crypto" else 0.28,
                "pair_benchmark": None,
                "source": "custom-entry",
            }
        )

    ordered = sorted(
        results_by_sym.values(),
        key=lambda item: (
            0 if item["symbol"] == q_up else 1,
            0 if str(item.get("source", "")).startswith("broker:") else 1,
            item["symbol"],
        ),
    )
    return ordered[:25]


async def fetch_historical_bars(
    symbol: str,
    timeframe: str = "1h",
    limit: int = 300,
    source: str = "auto",
    db: Optional[Database] = None,
    market_data: Optional[MarketDataHub] = None,
    adapters: Optional[AdapterRegistry] = None,
) -> dict[str, Any]:
    """Fetch real historical OHLCV from Kraken/Alpaca/Yahoo (with local fallback) and persist to SQLite."""
    sym = symbol.upper()
    tf = timeframe.lower()
    src = source.lower()
    bars: list[Bar] = []
    used_source = src

    if src == "auto":
        if "-USD" in sym and sym != "EUR-USD":
            src = "kraken"
        elif adapters is not None and adapters.get("alpaca").is_configured():
            src = "alpaca"
        else:
            src = "yahoo"

    # 1) Kraken Public OHLC (no API key required for crypto)
    if src == "kraken":
        interval_map = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440}
        interval = interval_map.get(tf, 60)
        pair_map = {"BTC-USD": "XXBTZUSD", "ETH-USD": "XETHZUSD", "SOL-USD": "SOLUSD"}
        pair = pair_map.get(sym, sym.replace("-", ""))
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                r = await client.get(
                    "https://api.kraken.com/0/public/OHLC",
                    params={"pair": pair, "interval": interval},
                )
                r.raise_for_status()
                data = r.json()
                res = data.get("result", {})
                key = next((k for k in res.keys() if k != "last"), None)
                if key and isinstance(res[key], list):
                    for row in res[key][-limit:]:
                        ts = datetime.fromtimestamp(int(row[0]), tz=timezone.utc).isoformat()
                        bars.append(
                            Bar(
                                symbol=sym,
                                timestamp=ts,
                                open=float(row[1]),
                                high=float(row[2]),
                                low=float(row[3]),
                                close=float(row[4]),
                                volume=float(row[6]),
                            )
                        )
                    used_source = "kraken"
        except Exception:
            bars = []

    # 2) Alpaca Data v2 Bars (requires Alpaca credentials)
    if not bars and src == "alpaca" and adapters is not None:
        alpaca = adapters.get("alpaca")
        if alpaca.is_configured():
            tf_map = {"1m": "1Min", "5m": "5Min", "15m": "15Min", "1h": "1Hour", "4h": "4Hour", "1d": "1Day"}
            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    r = await client.get(
                        "https://data.alpaca.markets/v2/stocks/bars",
                        params={"symbols": sym, "timeframe": tf_map.get(tf, "1Hour"), "limit": min(1000, limit)},
                        headers=alpaca._headers(),  # type: ignore[attr-defined]
                    )
                    r.raise_for_status()
                    rows = r.json().get("bars", {}).get(sym, [])
                    for row in rows:
                        bars.append(
                            Bar(
                                symbol=sym,
                                timestamp=str(row["t"]),
                                open=float(row["o"]),
                                high=float(row["h"]),
                                low=float(row["l"]),
                                close=float(row["c"]),
                                volume=float(row["v"]),
                            )
                        )
                    used_source = "alpaca"
            except Exception:
                bars = []

    # 3) Yahoo Finance Public Chart Endpoint
    if not bars and src in {"yahoo", "kraken", "alpaca"}:
        y_sym = sym
        if sym in {"ES", "NQ", "GC", "CL", "MES", "MNQ", "SI", "NG", "ZB"}:
            y_sym = f"{sym}=F"
        elif sym == "EUR-USD":
            y_sym = "EURUSD=X"
        tf_cfg = {
            "1m": ("1m", "5d"),
            "5m": ("5m", "1mo"),
            "15m": ("15m", "1mo"),
            "1h": ("60m", "3mo"),
            "4h": ("60m", "6mo"),
            "1d": ("1d", "2y"),
        }
        y_int, y_range = tf_cfg.get(tf, ("60m", "3mo"))
        try:
            async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": "Meridian/0.1"}) as client:
                r = await client.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{y_sym}",
                    params={"interval": y_int, "range": y_range},
                )
                if r.status_code == 200:
                    chart = r.json().get("chart", {}).get("result", [])
                    if chart:
                        timestamps = chart[0].get("timestamp", []) or []
                        quote = chart[0].get("indicators", {}).get("quote", [{}])[0]
                        opens = quote.get("open", [])
                        highs = quote.get("high", [])
                        lows = quote.get("low", [])
                        closes = quote.get("close", [])
                        vols = quote.get("volume", [])
                        for i, ts_sec in enumerate(timestamps):
                            o, h, l, c = opens[i], highs[i], lows[i], closes[i]
                            if None in (o, h, l, c):
                                continue
                            v = vols[i] if i < len(vols) and vols[i] is not None else 0.0
                            bars.append(
                                Bar(
                                    symbol=sym,
                                    timestamp=datetime.fromtimestamp(int(ts_sec), tz=timezone.utc).isoformat(),
                                    open=round(float(o), 4),
                                    high=round(float(h), 4),
                                    low=round(float(l), 4),
                                    close=round(float(c), 4),
                                    volume=round(float(v), 2),
                                )
                            )
                        bars = bars[-limit:]
                        used_source = "yahoo"
        except Exception:
            bars = []

    # 4) Fallback to local / recorded Meridian feed snapshot if offline or explicitly requested
    if not bars and market_data is not None:
        bars = market_data.get_bars(sym, limit=limit, timeframe=tf)
        used_source = "recorded"

    if bars and db is not None:
        db.upsert_market_bars(sym, tf, bars, source=used_source)

    return {
        "symbol": sym,
        "timeframe": tf,
        "source": used_source,
        "bar_count": len(bars),
        "start_ts": bars[0].timestamp if bars else None,
        "end_ts": bars[-1].timestamp if bars else None,
    }


def parse_ohlcv_csv(csv_text: str, symbol: str) -> list[Bar]:
    """Parse standard OHLCV CSV (timestamp,open,high,low,close,volume) into Bar models."""
    sym = symbol.upper()
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    if not reader.fieldnames:
        raise ValueError("CSV missing header row (expected timestamp,open,high,low,close,volume)")
    norm_fields = {f.strip().lower(): f for f in reader.fieldnames}
    required = ("timestamp", "open", "high", "low", "close")
    for req in required:
        if req not in norm_fields:
            raise ValueError(f"CSV missing required column '{req}'")

    bars: list[Bar] = []
    for row in reader:
        ts = str(row[norm_fields["timestamp"]]).strip()
        o = float(row[norm_fields["open"]])
        h = float(row[norm_fields["high"]])
        l = float(row[norm_fields["low"]])
        c = float(row[norm_fields["close"]])
        v = float(row[norm_fields["volume"]]) if "volume" in norm_fields and row[norm_fields["volume"]] else 0.0
        if any(math.isnan(x) for x in (o, h, l, c, v)):
            continue
        bars.append(Bar(symbol=sym, timestamp=ts, open=o, high=h, low=l, close=c, volume=v))
    if not bars:
        raise ValueError("No valid OHLCV rows found in CSV")
    return bars


def export_bars_csv(bars: list[Bar]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["symbol", "timestamp", "open", "high", "low", "close", "volume"])
    for b in bars:
        writer.writerow([b.symbol, b.timestamp, b.open, b.high, b.low, b.close, b.volume])
    return buf.getvalue()
