"""Autonomous multi-asset trading engine orchestrator and WebSocket broadcaster."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import WebSocket

from meridian.adapters.registry import AdapterRegistry
from meridian.adapters.tradingview import TradingViewWebhookHandler
from meridian.ai.router import AIHarnessRouter
from meridian.config import Settings
from meridian.db import Database
from meridian.lab.walk_forward import WalkForwardLab
from meridian.market_data import MarketDataHub
from meridian.models import (
    AIRequest,
    EngineStatus,
    OrderRequest,
    OrderSide,
    OrderType,
    SignalAction,
)
from meridian.risk.manager import RiskManager
from meridian.sentiment.engine import SentimentEngine
from meridian.strategies.implementations import StrategyRegistry

logger = logging.getLogger("meridian.engine")


class WebSocketHub:
    """Tracks connected WebSocket clients and broadcasts engine telemetry frames."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._clients.add(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            clients = list(self._clients)
        if not clients:
            return
        stale: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_json(payload)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)


class MeridianEngine:
    """Core autonomous trading orchestrator connecting data, strategies, risk, adapters, sentiment, and AI."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or Settings.from_env()
        self.db = Database(self.settings.resolved_db_path)
        self.market_data = MarketDataHub()
        self.risk = RiskManager(self.settings)
        self.strategies = StrategyRegistry(db=self.db)
        self.lab = WalkForwardLab(registry=self.strategies, db=self.db)
        self.sentiment = SentimentEngine(db=self.db)
        self.adapters = AdapterRegistry(settings=self.settings, market_data=self.market_data, db=self.db)
        self.webhooks = TradingViewWebhookHandler(
            settings=self.settings,
            adapters=self.adapters,
            market_data=self.market_data,
            risk_manager=self.risk,
            sentiment=self.sentiment,
            db=self.db,
        )
        self.ai = AIHarnessRouter(settings=self.settings, db=self.db)
        self.ws_hub = WebSocketHub()

        self._loop_task: Optional[asyncio.Task[None]] = None
        self._running = False
        self.autonomous_enabled = self.settings.autonomous
        self.kill_switch_active = False
        self.kill_switch_reason: Optional[str] = None
        self.tick_count = 0
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.last_tick_at: Optional[str] = None
        self._step_lock = asyncio.Lock()

        # Seed initial equity curve point if empty
        if not self.db.list_equity_curve(limit=1):
            self.db.append_equity_point(
                timestamp=self.started_at,
                broker=self.adapters.active_broker,
                equity=self.settings.initial_capital,
                cash=self.settings.initial_capital,
                unrealized_pnl=0.0,
                realized_pnl=0.0,
                drawdown_pct=0.0,
            )

    def status(self) -> EngineStatus:
        return EngineStatus(
            running=self._running,
            autonomous_enabled=self.autonomous_enabled,
            headless=self.settings.headless,
            kill_switch_active=self.kill_switch_active,
            kill_switch_reason=self.kill_switch_reason,
            active_broker=self.adapters.active_broker,
            tick_count=self.tick_count,
            tick_interval=self.settings.tick_interval,
            started_at=self.started_at,
            last_tick_at=self.last_tick_at,
            enabled_strategies=self.strategies.enabled_ids(),
            universe_size=len(self.market_data.symbols()),
        )

    async def start_background(self) -> None:
        if self._running:
            return
        self._running = True
        self._loop_task = asyncio.create_task(self._run_loop(), name="meridian-engine-loop")

    async def stop_background(self) -> None:
        self._running = False
        if self._loop_task is not None:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
            self._loop_task = None

    def close(self) -> None:
        self.db.close()

    async def _run_loop(self) -> None:
        while self._running:
            try:
                await self.step_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Error inside engine loop: %s", exc)
            await asyncio.sleep(max(0.2, self.settings.tick_interval))

    def activate_kill_switch(self, reason: str = "Manual emergency kill switch") -> EngineStatus:
        self.kill_switch_active = True
        self.kill_switch_reason = reason
        self.autonomous_enabled = False
        return self.status()

    def reset_kill_switch(self) -> EngineStatus:
        self.kill_switch_active = False
        self.kill_switch_reason = None
        return self.status()

    async def _manage_open_positions(self) -> list[dict[str, Any]]:
        """Update trailing stops & execute SL/TP exits on open paper positions."""
        closed_events: list[dict[str, Any]] = []
        paper = self.adapters.paper
        positions = await paper.get_positions()
        for pos in positions:
            quote = self.market_data.get_quote(pos.symbol)
            if not quote:
                continue
            upd = self.risk.update_trailing_levels(pos, quote.last, quote.atr)
            if upd.trigger in {"stop_loss", "take_profit"}:
                order = await paper.close_position(pos.symbol, reason=f"risk:{upd.trigger}")
                if order:
                    closed_events.append(
                        {"symbol": pos.symbol, "trigger": upd.trigger, "price": quote.last, "order_id": order.order_id}
                    )
            else:
                paper.update_position_risk(
                    symbol=pos.symbol,
                    stop_loss=upd.stop_loss,
                    take_profit=upd.take_profit,
                    high_water_mark=upd.high_water_mark,
                    low_water_mark=upd.low_water_mark,
                    breakeven_activated=upd.breakeven_activated,
                )
        return closed_events

    async def step_once(self) -> dict[str, Any]:
        """Execute one deterministic market + risk + optional autonomous signal cycle."""
        async with self._step_lock:
            self.tick_count += 1
            now_iso = datetime.now(timezone.utc).isoformat()
            self.last_tick_at = now_iso

            # 1) Advance market data
            self.market_data.step_all()

            # 2) Process pending limit/stop paper orders & trailing stops
            self.adapters.paper.process_market_tick()
            risk_exits = await self._manage_open_positions()

            adapter = self.adapters.get()
            account = await adapter.get_account()
            positions = await adapter.get_positions()

            # 3) Check drawdown kill switch
            if account.drawdown_pct >= self.settings.max_daily_drawdown_pct and not self.kill_switch_active:
                self.activate_kill_switch(
                    f"Auto kill-switch: daily drawdown {account.drawdown_pct:.2%} >= {self.settings.max_daily_drawdown_pct:.2%}"
                )

            # 4) Evaluate enabled strategies if autonomous mode is enabled
            emitted_signals: list[dict[str, Any]] = []
            executed_orders: list[dict[str, Any]] = []

            if self.autonomous_enabled and not self.kill_switch_active:
                active_symbols = ["SPY", "QQQ", "NVDA", "BTC-USD", "ETH-USD", "ES", "GC"]
                pos_map = {p.symbol: p for p in positions}

                for sym in active_symbols:
                    bars = self.market_data.get_bars(sym, limit=120)
                    quote = self.market_data.get_quote(sym)
                    if not bars or not quote:
                        continue
                    bench_sym = self.market_data.get_pair_benchmark(sym)
                    ctx = (
                        {
                            "benchmark_symbol": bench_sym,
                            "benchmark_bars": self.market_data.get_bars(bench_sym, limit=120),
                        }
                        if bench_sym
                        else None
                    )
                    sent = self.sentiment.get_symbol_sentiment(sym)

                    best_signal = None
                    for sid in self.strategies.enabled_ids():
                        strat = self.strategies.get(sid)
                        if quote.asset_class not in strat.supported_assets:
                            continue
                        sig = strat.evaluate(sym, bars, context=ctx)
                        if sig.action != SignalAction.HOLD:
                            self.db.save_signal(sig)
                            emitted_signals.append(sig.model_dump())
                            if best_signal is None or sig.confidence > best_signal.confidence:
                                best_signal = sig

                    if best_signal is None or best_signal.confidence < 0.58:
                        continue

                    existing = pos_map.get(sym)
                    desired_side = OrderSide.BUY if best_signal.action == SignalAction.BUY else OrderSide.SELL
                    if existing is not None:
                        same_dir = (existing.side == "long" and desired_side == OrderSide.BUY) or (
                            existing.side == "short" and desired_side == OrderSide.SELL
                        )
                        if same_dir:
                            continue
                        # Close opposite position cleanly
                        close_ord = await adapter.close_position(sym, reason=f"signal_flip:{best_signal.strategy_id}")
                        if close_ord:
                            executed_orders.append(close_ord.model_dump())
                            positions = await adapter.get_positions()
                            pos_map = {p.symbol: p for p in positions}
                            account = await adapter.get_account()
                        continue

                    mult = self.market_data.get_contract_multiplier(sym)
                    sizing = self.risk.size_position(
                        equity=account.equity,
                        entry_price=quote.last,
                        atr=quote.atr,
                        side=desired_side,
                        contract_multiplier=mult,
                        asset_class=quote.asset_class,
                        sentiment_score=sent,
                    )
                    notional = sizing.final_qty * quote.last * mult
                    check = self.risk.check_pre_trade_risk(
                        account=account,
                        positions=positions,
                        order_notional=notional,
                        side=desired_side,
                        symbol=sym,
                        kill_switch_active=self.kill_switch_active,
                        sentiment_score=sent,
                    )
                    if not check.allowed:
                        continue

                    req = OrderRequest(
                        symbol=sym,
                        side=desired_side,
                        qty=sizing.final_qty,
                        order_type=OrderType.MARKET,
                        asset_class=quote.asset_class,
                        broker=adapter.adapter_id,
                        strategy_id=best_signal.strategy_id,
                        stop_loss=best_signal.stop_loss or sizing.stop_loss,
                        take_profit=best_signal.take_profit or sizing.take_profit,
                        meta={"reason": best_signal.reason, "confidence": best_signal.confidence},
                    )
                    order = await adapter.place_order(req)
                    executed_orders.append(order.model_dump())
                    positions = await adapter.get_positions()
                    pos_map = {p.symbol: p for p in positions}
                    account = await adapter.get_account()

            # 5) Persist equity point & broadcast snapshot
            account = await adapter.get_account()
            positions = await adapter.get_positions()
            self.db.append_equity_point(
                timestamp=now_iso,
                broker=adapter.adapter_id,
                equity=account.equity,
                cash=account.cash,
                unrealized_pnl=account.unrealized_pnl,
                realized_pnl=account.realized_pnl,
                drawdown_pct=account.drawdown_pct,
            )

            frame = await self.snapshot_payload(
                extra={
                    "event": "tick",
                    "risk_exits": risk_exits,
                    "new_signals": emitted_signals,
                    "new_orders": executed_orders,
                }
            )
            await self.ws_hub.broadcast(frame)
            return frame

    async def snapshot_payload(self, extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        adapter = self.adapters.get()
        try:
            account = await adapter.get_account()
            positions = await adapter.get_positions()
            orders = await adapter.get_orders(limit=40)
            fills = await adapter.get_fills(limit=40)
        except Exception:
            account = await self.adapters.paper.get_account()
            positions = await self.adapters.paper.get_positions()
            orders = await self.adapters.paper.get_orders(limit=40)
            fills = await self.adapters.paper.get_fills(limit=40)

        payload: dict[str, Any] = {
            "type": "snapshot",
            "status": self.status().model_dump(),
            "account": account.model_dump(),
            "quotes": [q.model_dump() for q in self.market_data.list_quotes()],
            "positions": [p.model_dump() for p in positions],
            "orders": [o.model_dump() for o in orders],
            "fills": [f.model_dump() for f in fills],
            "equity_curve": self.db.list_equity_curve(limit=240),
            "sentiment": self.sentiment.summary(self.market_data.symbols()).model_dump(),
        }
        if extra:
            payload.update(extra)
        return payload

    def build_ai_context(self, symbol: Optional[str] = None) -> str:
        quotes = self.market_data.list_quotes()
        q_lines = [
            f"{q.symbol} ({q.asset_class.value}): last={q.last}, chg={q.change_pct:+.2f}%, atr={q.atr}"
            for q in quotes
            if not symbol or q.symbol == symbol.upper()
        ]
        sent = self.sentiment.summary(self.market_data.symbols())
        runs = self.db.list_lab_runs(limit=3)
        run_lines = [
            f"Run {r['run_id']} {r['strategy_id']}@{r['symbol']}: OOS Sharpe={r['oos_sharpe']}, Ret={r['oos_return_pct']}%, Gate={'PASS' if r['passes_gate'] else 'FAIL'}"
            for r in runs
        ]
        return "\n".join(
            [
                f"Active Broker: {self.adapters.active_broker} | Autonomous: {self.autonomous_enabled} | KillSwitch: {self.kill_switch_active}",
                f"Global Sentiment: {sent.global_score:+.3f} ({sent.global_label})",
                "Quotes:\n" + "\n".join(q_lines[:10]),
                "Recent Lab Runs:\n" + ("\n".join(run_lines) if run_lines else "None yet"),
            ]
        )

    async def run_ai(self, req: AIRequest) -> dict[str, Any]:
        ctx = self.build_ai_context(symbol=req.symbol)
        resp = await self.ai.complete(req, context_summary=ctx)
        return resp.model_dump()
