"""Real-time WebSocket market data streaming for Kraken v2 and Alpaca Market Data v2."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

import websockets

from meridian.adapters.registry import AdapterRegistry
from meridian.config import Settings
from meridian.market_data import MarketDataHub
from meridian.models import AssetClass

logger = logging.getLogger("meridian.streaming")

KRAKEN_WS_URL = "wss://ws.kraken.com/v2"
ALPACA_WS_URL = "wss://stream.data.alpaca.markets/v2/iex"

_KRAKEN_WS_ALIASES: dict[str, str] = {
    "XBT-USD": "BTC-USD",
    "XDG-USD": "DOGE-USD",
}


def _parse_json_payload(raw: Any) -> Any:
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8")
        except Exception:
            return None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except (ValueError, TypeError):
            return None
    return raw


def _safe_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        num = float(val)
        return num if num == num else None
    except (TypeError, ValueError):
        return None


def _normalize_kraken_symbol(raw_symbol: str) -> str:
    norm = raw_symbol.upper().strip().replace("/", "-")
    return _KRAKEN_WS_ALIASES.get(norm, norm)


def parse_kraken_v2_ticker(raw: str | dict[str, Any]) -> list[dict[str, Any]]:
    """Parse Kraken WebSocket v2 ticker frames into normalized quote update dicts."""
    payload = _parse_json_payload(raw)
    if not isinstance(payload, dict):
        return []
    if str(payload.get("channel") or "").lower() != "ticker":
        return []

    raw_data = payload.get("data")
    if isinstance(raw_data, dict):
        items = [raw_data]
    elif isinstance(raw_data, list):
        items = raw_data
    else:
        return []

    out: list[dict[str, Any]] = []
    frame_ts = payload.get("timestamp")
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_sym = str(item.get("symbol") or "").strip()
        if not raw_sym:
            continue
        sym = _normalize_kraken_symbol(raw_sym)

        bid = _safe_float(item.get("bid"))
        ask = _safe_float(item.get("ask"))
        last = _safe_float(item.get("last"))
        volume = _safe_float(item.get("volume"))
        prev_close = _safe_float(item.get("prev_close") or item.get("open"))
        ts = item.get("timestamp") or frame_ts

        valid_bid = bid if (bid is not None and bid > 0.0) else None
        valid_ask = ask if (ask is not None and ask > 0.0) else None
        if valid_bid is not None and valid_ask is not None and valid_ask < valid_bid:
            valid_bid = None
            valid_ask = None

        if last is None or last <= 0.0:
            if valid_bid is not None and valid_ask is not None:
                last = round((valid_bid + valid_ask) / 2.0, 6)
            elif valid_bid is not None:
                last = valid_bid
            elif valid_ask is not None:
                last = valid_ask
            else:
                continue

        out.append(
            {
                "symbol": sym,
                "last": float(last),
                "bid": valid_bid,
                "ask": valid_ask,
                "prev_close": prev_close if (prev_close is not None and prev_close > 0.0) else None,
                "volume": volume if (volume is not None and volume > 0.0) else None,
                "source": "kraken_ws",
                "timestamp": str(ts) if ts else None,
            }
        )
    return out


def parse_alpaca_ws_message(raw: str | list[dict[str, Any]] | dict[str, Any]) -> list[dict[str, Any]]:
    """Parse Alpaca SIP/IEX WebSocket quote ('q') and trade ('t') frames into normalized quote updates."""
    payload = _parse_json_payload(raw)
    if isinstance(payload, dict):
        items = [payload]
    elif isinstance(payload, list):
        items = payload
    else:
        return []

    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        msg_type = str(item.get("T") or "").strip()
        raw_sym = str(item.get("S") or "").upper().strip().replace("/", "-")
        if not raw_sym:
            continue
        ts = item.get("t")

        if msg_type == "q":
            bp = _safe_float(item.get("bp"))
            ap = _safe_float(item.get("ap"))
            bid = bp if (bp is not None and bp > 0.0) else None
            ask = ap if (ap is not None and ap > 0.0) else None

            if bid is not None and ask is not None:
                if ask >= bid:
                    last = round((bid + ask) / 2.0, 4)
                else:
                    last = round((bid + ask) / 2.0, 4)
                    bid = None
                    ask = None
            elif bid is not None:
                last = bid
            elif ask is not None:
                last = ask
            else:
                continue

            out.append(
                {
                    "symbol": raw_sym,
                    "last": float(last),
                    "bid": bid,
                    "ask": ask,
                    "prev_close": None,
                    "volume": None,
                    "source": "alpaca_ws",
                    "timestamp": str(ts) if ts else None,
                    "msg_type": "q",
                }
            )
        elif msg_type == "t":
            px = _safe_float(item.get("p"))
            if px is None or px <= 0.0:
                continue
            out.append(
                {
                    "symbol": raw_sym,
                    "last": float(px),
                    "bid": None,
                    "ask": None,
                    "prev_close": None,
                    "volume": None,
                    "source": "alpaca_ws",
                    "timestamp": str(ts) if ts else None,
                    "msg_type": "t",
                }
            )
    return out


class MarketStreamManager:
    """Manages resilient background WebSocket market data feeds for Kraken v2 and Alpaca."""

    def __init__(
        self,
        market_data: MarketDataHub,
        adapters: AdapterRegistry,
        settings: Settings,
        *,
        kraken_url: str = KRAKEN_WS_URL,
        alpaca_url: str = ALPACA_WS_URL,
    ) -> None:
        self.market_data = market_data
        self.adapters = adapters
        self.settings = settings
        self.kraken_url = kraken_url
        self.alpaca_url = alpaca_url

        self._running: bool = False
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self.msg_counts: dict[str, int] = {"kraken": 0, "alpaca": 0}
        self.connected: dict[str, bool] = {"kraken": False, "alpaca": False}
        self.last_msg_at: dict[str, Optional[str]] = {"kraken": None, "alpaca": None}
        self.last_error: dict[str, Optional[str]] = {"kraken": None, "alpaca": None}
        self.reconnects: dict[str, int] = {"kraken": 0, "alpaca": 0}
        self._subscribed_symbols: dict[str, list[str]] = {"kraken": [], "alpaca": []}

    def _is_enabled(self) -> bool:
        return bool(getattr(self.settings, "ws_streaming_enabled", True)) and self.settings.market_data_mode == "live"

    def _active_crypto_symbols(self) -> list[str]:
        return [
            sym
            for sym in self.market_data.symbols()
            if self.market_data.get_asset_class(sym) == AssetClass.CRYPTO
        ]

    def _active_equity_symbols(self) -> list[str]:
        return [
            sym
            for sym in self.market_data.symbols()
            if self.market_data.get_asset_class(sym) == AssetClass.EQUITY
        ]

    def _apply_quote_updates(self, stream_name: str, updates: list[dict[str, Any]]) -> None:
        if not updates:
            return
        self.msg_counts[stream_name] += len(updates)
        self.last_msg_at[stream_name] = datetime.now(timezone.utc).isoformat()
        for upd in updates:
            sym = upd["symbol"]
            last_px = float(upd["last"])
            bid = upd.get("bid")
            ask = upd.get("ask")
            if upd.get("msg_type") == "t" and (bid is None or ask is None):
                cur_q = self.market_data.get_quote(sym)
                if (
                    cur_q is not None
                    and cur_q.is_live
                    and cur_q.bid > 0.0
                    and cur_q.ask >= cur_q.bid
                    and cur_q.bid <= last_px <= cur_q.ask
                ):
                    bid = cur_q.bid
                    ask = cur_q.ask
            self.market_data.apply_live_quote(
                symbol=sym,
                last=last_px,
                bid=bid,
                ask=ask,
                prev_close=upd.get("prev_close"),
                volume=upd.get("volume"),
                source=str(upd.get("source") or f"{stream_name}_ws"),
                timestamp=upd.get("timestamp"),
            )

    async def start(self) -> None:
        if not self._is_enabled():
            return
        if self._running and any(not t.done() for t in self._tasks.values()):
            return
        self._running = True
        if "kraken" not in self._tasks or self._tasks["kraken"].done():
            self._tasks["kraken"] = asyncio.create_task(self._run_kraken_ws(), name="meridian-ws-kraken")
        if "alpaca" not in self._tasks or self._tasks["alpaca"].done():
            self._tasks["alpaca"] = asyncio.create_task(self._run_alpaca_ws(), name="meridian-ws-alpaca")

    async def stop(self) -> None:
        self._running = False
        tasks = list(self._tasks.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._tasks.clear()
        self.connected["kraken"] = False
        self.connected["alpaca"] = False

    async def _iter_ws_messages(self, ws: Any):
        if hasattr(ws, "recv"):
            while self._running:
                yield await ws.recv()
        else:
            async for msg in ws:
                if not self._running:
                    break
                yield msg

    async def _run_kraken_ws(self) -> None:
        backoff = 2.0
        while self._running and self._is_enabled():
            crypto_syms = self._active_crypto_symbols()
            if not crypto_syms:
                self._subscribed_symbols["kraken"] = []
                await asyncio.sleep(2.0)
                continue

            ws_pairs = [
                sym.replace("-USD", "/USD") if "-USD" in sym else (sym.replace("-", "/") if "-" in sym else sym)
                for sym in crypto_syms
            ]
            self._subscribed_symbols["kraken"] = list(crypto_syms)

            try:
                async with websockets.connect(
                    self.kraken_url,
                    open_timeout=10,
                    ping_interval=20,
                    ping_timeout=20,
                    close_timeout=5,
                ) as ws:
                    self.connected["kraken"] = True
                    self.last_error["kraken"] = None
                    backoff = 2.0
                    sub_msg = {
                        "method": "subscribe",
                        "params": {
                            "channel": "ticker",
                            "symbol": ws_pairs,
                        },
                    }
                    await ws.send(json.dumps(sub_msg))
                    async for raw in self._iter_ws_messages(ws):
                        if not self._running or not self._is_enabled():
                            break
                        updates = parse_kraken_v2_ticker(raw)
                        if updates:
                            self._apply_quote_updates("kraken", updates)
            except asyncio.CancelledError:
                self.connected["kraken"] = False
                raise
            except Exception as exc:
                self.connected["kraken"] = False
                self.last_error["kraken"] = str(exc) or exc.__class__.__name__
                self.reconnects["kraken"] += 1
                logger.debug("Kraken WS disconnected: %s", exc)
            finally:
                self.connected["kraken"] = False

            if not self._running or not self._is_enabled():
                break
            try:
                await asyncio.sleep(backoff)
            except asyncio.CancelledError:
                raise
            backoff = min(30.0, backoff * 2.0)

    async def _run_alpaca_ws(self) -> None:
        try:
            alpaca = self.adapters.get("alpaca")
        except Exception:
            alpaca = None

        if alpaca is None or not alpaca.is_configured():
            self.connected["alpaca"] = False
            self.last_error["alpaca"] = None
            self._subscribed_symbols["alpaca"] = []
            return

        backoff = 2.0
        while self._running and self._is_enabled():
            if not alpaca.is_configured():
                self.connected["alpaca"] = False
                return

            eq_syms = self._active_equity_symbols()
            if not eq_syms:
                self._subscribed_symbols["alpaca"] = []
                await asyncio.sleep(2.0)
                continue

            self._subscribed_symbols["alpaca"] = list(eq_syms)
            api_key = str(getattr(alpaca, "api_key", "") or "")
            api_secret = str(getattr(alpaca, "api_secret", "") or "")

            try:
                async with websockets.connect(
                    self.alpaca_url,
                    open_timeout=10,
                    ping_interval=20,
                    ping_timeout=20,
                    close_timeout=5,
                ) as ws:
                    self.connected["alpaca"] = True
                    self.last_error["alpaca"] = None
                    backoff = 2.0

                    await ws.send(json.dumps({"action": "auth", "key": api_key, "secret": api_secret}))
                    sub_payload = json.dumps({"action": "subscribe", "trades": eq_syms, "quotes": eq_syms})
                    await ws.send(sub_payload)
                    sub_confirmed = False
                    authenticated = False

                    async for raw in self._iter_ws_messages(ws):
                        if not self._running or not self._is_enabled():
                            break
                        parsed = _parse_json_payload(raw)
                        frames = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
                        for frame in frames:
                            if not isinstance(frame, dict):
                                continue
                            t_val = frame.get("T")
                            if t_val == "success" and frame.get("msg") == "authenticated":
                                authenticated = True
                                if not sub_confirmed:
                                    await ws.send(sub_payload)
                            elif t_val == "subscription":
                                sub_confirmed = True
                            elif t_val == "error":
                                code = frame.get("code")
                                msg = str(frame.get("msg") or "Alpaca WS error")
                                if code == 401 and not authenticated:
                                    continue
                                self.last_error["alpaca"] = f"{code}: {msg}" if code is not None else msg
                                if code in {401, 402, 403}:
                                    raise RuntimeError(self.last_error["alpaca"])

                        updates = parse_alpaca_ws_message(frames if frames else raw)
                        if updates:
                            self._apply_quote_updates("alpaca", updates)
            except asyncio.CancelledError:
                self.connected["alpaca"] = False
                raise
            except Exception as exc:
                self.connected["alpaca"] = False
                self.last_error["alpaca"] = str(exc) or exc.__class__.__name__
                self.reconnects["alpaca"] += 1
                logger.debug("Alpaca WS disconnected: %s", exc)
            finally:
                self.connected["alpaca"] = False

            if not self._running or not self._is_enabled():
                break
            try:
                await asyncio.sleep(backoff)
            except asyncio.CancelledError:
                raise
            backoff = min(30.0, backoff * 2.0)

    def status(self) -> dict[str, Any]:
        enabled = self._is_enabled()
        max_age = float(getattr(self.settings, "max_quote_age_sec", 90.0))
        try:
            alpaca_cfg = bool(self.adapters.get("alpaca").is_configured())
        except Exception:
            alpaca_cfg = False

        active = self._running and any(not t.done() for t in self._tasks.values())
        streams = {
            "kraken": {
                "connected": self.connected["kraken"],
                "configured": True,
                "msg_count": self.msg_counts["kraken"],
                "last_msg_at": self.last_msg_at["kraken"],
                "last_error": self.last_error["kraken"],
                "reconnects": self.reconnects["kraken"],
                "symbols": list(self._subscribed_symbols["kraken"]),
            },
            "alpaca": {
                "connected": self.connected["alpaca"],
                "configured": alpaca_cfg,
                "msg_count": self.msg_counts["alpaca"],
                "last_msg_at": self.last_msg_at["alpaca"],
                "last_error": self.last_error["alpaca"],
                "reconnects": self.reconnects["alpaca"],
                "symbols": list(self._subscribed_symbols["alpaca"]),
            },
        }
        return {
            "enabled": enabled,
            "active": active,
            "running": self._running,
            "streams": streams,
            "total_messages": sum(self.msg_counts.values()),
            "stale_symbols": self.market_data.stale_symbols(max_age_sec=max_age),
        }
