"""Autonomous multi-asset trading engine orchestrator and WebSocket broadcaster."""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from fastapi import WebSocket

from meridian.adapters.registry import AdapterRegistry
from meridian.adapters.tradingview import TradingViewWebhookHandler
from meridian.ai.router import AIHarnessRouter
from meridian.autonomy.journal import (
    AutonomyAdvisor,
    AutonomyConfig,
    detect_market_regime,
    regime_weight,
)
from meridian.backtest.engine import BacktestEngine
from meridian.config import Settings
from meridian.data_service import fetch_live_quotes_batch, sync_live_universe
from meridian.db import Database
from meridian.lab.walk_forward import WalkForwardLab
from meridian.market_data import MarketDataHub
from meridian.models import (
    AIRequest,
    AccountSnapshot,
    EngineStatus,
    OrderRequest,
    OrderSide,
    OrderType,
    SignalAction,
)
from meridian.risk.manager import RiskManager
from meridian.secrets import SettingsVault
from meridian.sentiment.engine import SentimentEngine
from meridian.strategies.implementations import StrategyRegistry

logger = logging.getLogger("meridian.engine")

_VAULT_SETTINGS_MAP: dict[str, tuple[str, Callable[[str], Any]]] = {
    "MERIDIAN_AUTONOMOUS": ("autonomous", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "MERIDIAN_TICK_INTERVAL": ("tick_interval", lambda v: float(v.strip())),
    "MERIDIAN_DEFAULT_BROKER": ("default_broker", lambda v: v.strip().lower()),
    "MERIDIAN_INITIAL_CAPITAL": ("initial_capital", lambda v: float(v.strip())),
    "MERIDIAN_MARKET_DATA_MODE": ("market_data_mode", lambda v: v.strip().lower()),
    "MERIDIAN_LIVE_POLL_INTERVAL": ("live_poll_interval", lambda v: float(v.strip())),
    "MERIDIAN_WEBHOOK_SECRET": ("webhook_secret", lambda v: v.strip()),
    "MERIDIAN_RISK_PER_TRADE_PCT": ("risk_per_trade_pct", lambda v: float(v.strip())),
    "MERIDIAN_KELLY_FRACTION": ("kelly_fraction", lambda v: float(v.strip())),
    "MERIDIAN_MAX_KELLY_CAP": ("max_kelly_cap", lambda v: float(v.strip())),
    "MERIDIAN_ATR_SL_MULT": ("atr_sl_mult", lambda v: float(v.strip())),
    "MERIDIAN_ATR_TP_MULT": ("atr_tp_mult", lambda v: float(v.strip())),
    "MERIDIAN_PARTIAL_TP_R": ("partial_tp_r", lambda v: float(v.strip())),
    "MERIDIAN_PARTIAL_TP_FRACTION": ("partial_tp_fraction", lambda v: float(v.strip())),
    "MERIDIAN_BREAKEVEN_TRIGGER_R": ("breakeven_trigger_r", lambda v: float(v.strip())),
    "MERIDIAN_TRAILING_ATR_MULT": ("trailing_atr_mult", lambda v: float(v.strip())),
    "MERIDIAN_STALE_TRADE_BARS": ("stale_trade_bars", lambda v: int(float(v.strip()))),
    "MERIDIAN_MAX_DAILY_DRAWDOWN_PCT": ("max_daily_drawdown_pct", lambda v: float(v.strip())),
    "MERIDIAN_MAX_GROSS_LEVERAGE": ("max_gross_leverage", lambda v: float(v.strip())),
    "MERIDIAN_MAX_OPEN_POSITIONS": ("max_open_positions", lambda v: int(float(v.strip()))),
    "MERIDIAN_SENTIMENT_VETO_THRESHOLD": ("sentiment_veto_threshold", lambda v: float(v.strip())),
    "MERIDIAN_AI_HARNESS": ("default_ai_harness", lambda v: v.strip().lower()),
}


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
        self._base_settings = settings or Settings.from_env()
        self.settings = replace(self._base_settings)
        self.db = Database(self.settings.resolved_db_path)
        self.vault = SettingsVault(self.db, self.settings.resolved_data_dir)
        self._apply_vault_to_settings()
        raw_baselines = self.db.get_state("drawdown_baselines") or {}
        self._drawdown_baselines: dict[str, float] = {str(k): float(v) for k, v in raw_baselines.items()}
        self.build_sha = (os.getenv("MERIDIAN_GIT_SHA") or "dev").strip()[:7] or "dev"
        self.build_time = (os.getenv("MERIDIAN_BUILD_TIME") or "").strip() or None
        self.market_data = MarketDataHub(db=self.db, mode=self.settings.market_data_mode)
        self.risk = RiskManager(self.settings)
        self.strategies = StrategyRegistry(db=self.db)
        self.lab = WalkForwardLab(registry=self.strategies, db=self.db)
        self.sentiment = SentimentEngine(db=self.db)
        self.adapters = AdapterRegistry(
            settings=self.settings,
            market_data=self.market_data,
            db=self.db,
            getenv=self.vault.get_str,
        )
        self.webhooks = TradingViewWebhookHandler(
            settings=self.settings,
            adapters=self.adapters,
            market_data=self.market_data,
            risk_manager=self.risk,
            sentiment=self.sentiment,
            db=self.db,
        )
        self.ai = AIHarnessRouter(
            settings=self.settings,
            db=self.db,
            getenv=self.vault.get_str,
            env_provider=self.vault.resolved_env_map,
        )
        self.ws_hub = WebSocketHub()
        self.backtester = BacktestEngine(self.strategies, self.market_data, self.db, self.ws_hub)
        self.advisor = AutonomyAdvisor(self.db, self.strategies, self.settings, self.ai)

        self.session_id = f"sess-{uuid.uuid4().hex[:8]}"
        saved_mode = self.db.get_state("trading_mode")
        self.trading_mode: str = (
            saved_mode
            if saved_mode in {"paper", "live"}
            else ("paper" if self.adapters.active_broker == "paper" else "live")
        )
        saved_auto = self.db.get_state("autonomy_config")
        self.autonomy_cfg = AutonomyConfig(**saved_auto) if isinstance(saved_auto, dict) else AutonomyConfig()

        self._position_entry_tick: dict[str, int] = {}
        self._symbol_cooldown_until: dict[str, int] = {}
        self._symbol_regimes: dict[str, dict[str, Any]] = {}
        self._last_live_poll_ts: float = 0.0
        self._live_sync_lock = asyncio.Lock()
        self._live_sync_task: Optional[asyncio.Task[Any]] = None
        self.adapters.paper.on_trade_closed = self._on_paper_trade_closed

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
            trading_mode=self.trading_mode,
            market_data_mode=self.settings.market_data_mode,
            live_data_synced_at=self.market_data.last_live_sync_at,
            live_quotes_count=self.market_data.live_quotes_count(),
            build_sha=self.build_sha,
            build_time=self.build_time,
        )

    async def start_background(self) -> None:
        if self._running:
            return
        self._running = True
        if self.settings.market_data_mode == "live" and (self._live_sync_task is None or self._live_sync_task.done()):
            self._live_sync_task = asyncio.create_task(
                self.sync_live_market_data(full_bars=True),
                name="meridian-live-sync",
            )
        self._loop_task = asyncio.create_task(self._run_loop(), name="meridian-engine-loop")

    async def stop_background(self) -> None:
        self._running = False
        for t in (self._loop_task, self._live_sync_task):
            if t is not None:
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass
        self._loop_task = None
        self._live_sync_task = None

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

    def apply_drawdown_baseline(self, account: AccountSnapshot) -> AccountSnapshot:
        """Compute drawdown against the most recent post-reset baseline or new high-water equity."""
        broker = account.broker
        if broker in self._drawdown_baselines:
            base = float(self._drawdown_baselines[broker])
            if account.equity > base:
                base = float(account.equity)
                self._drawdown_baselines[broker] = base
                self.db.set_state("drawdown_baselines", self._drawdown_baselines)
            dd_pct = max(0.0, (base - account.equity) / base) if base > 0 and account.equity > 0 else 0.0
            return account.model_copy(update={"drawdown_pct": round(dd_pct, 6)})
        return account

    def activate_kill_switch(self, reason: str = "Manual emergency kill switch") -> EngineStatus:
        self.kill_switch_active = True
        self.kill_switch_reason = reason
        self.autonomous_enabled = False
        return self.status()

    def reset_kill_switch(self) -> EngineStatus:
        self.kill_switch_active = False
        self.kill_switch_reason = None
        snap = self.adapters.paper.reset_drawdown_baseline()
        self._drawdown_baselines["paper"] = float(max(0.0, snap.equity))
        self.db.set_state("drawdown_baselines", self._drawdown_baselines)
        return self.status()

    async def reset_kill_switch_async(self) -> EngineStatus:
        """Atomically clear kill switch and rebase paper + active broker drawdown baselines."""
        async with self._step_lock:
            self.kill_switch_active = False
            self.kill_switch_reason = None
            paper_snap = self.adapters.paper.reset_drawdown_baseline()
            self._drawdown_baselines["paper"] = float(max(0.0, paper_snap.equity))
            if self.adapters.active_broker != "paper":
                try:
                    acct = await self.adapters.get().get_account()
                    self._drawdown_baselines[acct.broker] = float(max(0.0, acct.equity))
                except Exception:
                    pass
            self.db.set_state("drawdown_baselines", self._drawdown_baselines)
        await self.ws_hub.broadcast(await self.snapshot_payload(extra={"event": "kill_switch_reset"}))
        return self.status()

    async def sync_live_market_data(self, full_bars: bool = True) -> dict[str, Any]:
        """Synchronize live real-market bars & quotes into MarketDataHub for paper trading."""
        async with self._live_sync_lock:
            if full_bars:
                res = await sync_live_universe(
                    self.market_data,
                    db=self.db,
                    adapters=self.adapters,
                )
            else:
                quotes = await fetch_live_quotes_batch(
                    self.market_data.symbols(),
                    market_data=self.market_data,
                    adapters=self.adapters,
                )
                updated_srcs: dict[str, str] = {}
                for sym, qdata in quotes.items():
                    q = self.market_data.apply_live_quote(
                        symbol=sym,
                        last=float(qdata["last"]),
                        bid=qdata.get("bid"),
                        ask=qdata.get("ask"),
                        prev_close=qdata.get("prev_close"),
                        volume=qdata.get("volume"),
                        source=str(qdata.get("source", "yahoo")),
                    )
                    if q is not None:
                        updated_srcs[sym] = str(qdata.get("source", "yahoo"))
                res = {
                    "synced": len(updated_srcs),
                    "total": len(self.market_data.symbols()),
                    "live_quotes_count": self.market_data.live_quotes_count(),
                    "sources": updated_srcs,
                    "synced_at": self.market_data.last_live_sync_at,
                }
            self._last_live_poll_ts = time.monotonic()
        try:
            snap = await self.snapshot_payload(extra={"event": "live_quotes_synced"})
            await self.ws_hub.broadcast(snap)
        except Exception:
            pass
        return res

    async def refresh_live_quotes(self) -> int:
        """Poll fresh L1 quotes without replacing full bar arrays."""
        async with self._live_sync_lock:
            quotes = await fetch_live_quotes_batch(
                self.market_data.symbols(),
                market_data=self.market_data,
                adapters=self.adapters,
            )
            count = 0
            for sym, qdata in quotes.items():
                updated = self.market_data.apply_live_quote(
                    symbol=sym,
                    last=float(qdata["last"]),
                    bid=qdata.get("bid"),
                    ask=qdata.get("ask"),
                    prev_close=qdata.get("prev_close"),
                    volume=qdata.get("volume"),
                    source=str(qdata.get("source", "yahoo")),
                )
                if updated is not None:
                    count += 1
            self._last_live_poll_ts = time.monotonic()
            return count

    async def set_market_data_mode(self, mode: str) -> dict[str, Any]:
        m = mode.strip().lower()
        if m not in {"live", "simulated"}:
            raise ValueError("market_data_mode must be 'live' or 'simulated'")
        self.vault.set_var("MERIDIAN_MARKET_DATA_MODE", m, is_secret=False, category="core")
        await self.reload_from_vault(changed_keys={"MERIDIAN_MARKET_DATA_MODE"})
        self.market_data.mode = m
        if m == "live":
            await self.sync_live_market_data(full_bars=True)
        else:
            snap = await self.snapshot_payload(extra={"event": "market_data_mode_changed"})
            await self.ws_hub.broadcast(snap)
            return snap
        return await self.snapshot_payload(extra={"event": "market_data_mode_changed"})

    async def _manage_open_positions(self, advance_bar: bool = True) -> list[dict[str, Any]]:
        """Update two-stage TP1, trailing stops, and SL/TP/stale exits on open paper positions."""
        closed_events: list[dict[str, Any]] = []
        paper = self.adapters.paper
        positions = await paper.get_positions()
        for pos in positions:
            quote = self.market_data.get_quote(pos.symbol)
            if not quote:
                continue
            next_bars_held = int(pos.bars_held) + (1 if advance_bar else 0)
            upd = self.risk.update_trailing_levels(
                pos,
                quote.last,
                quote.atr,
                bars_held=next_bars_held,
            )
            if upd.trigger == "partial_take_profit":
                if self.autonomy_cfg.partial_tp_enabled:
                    part_ord = await paper.partial_close_position(
                        pos.symbol,
                        fraction=self.settings.partial_tp_fraction,
                        reason="risk:partial_take_profit",
                    )
                    closed_events.append(
                        {
                            "symbol": pos.symbol,
                            "trigger": "partial_take_profit",
                            "price": quote.last,
                            "order_id": part_ord.order_id if part_ord else "sl_locked",
                        }
                    )
                paper.update_position_risk(
                    symbol=pos.symbol,
                    stop_loss=upd.stop_loss,
                    take_profit=upd.take_profit,
                    high_water_mark=upd.high_water_mark,
                    low_water_mark=upd.low_water_mark,
                    breakeven_activated=True,
                    partial_tp_taken=True,
                    take_profit_1=upd.take_profit_1,
                    bars_held=next_bars_held,
                )
            elif upd.trigger in {"stop_loss", "take_profit", "stale_exit"}:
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
                    partial_tp_taken=upd.partial_tp_taken,
                    take_profit_1=upd.take_profit_1,
                    bars_held=next_bars_held,
                )
        return closed_events

    async def step_once(self) -> dict[str, Any]:
        """Execute one deterministic market + risk + optional autonomous signal cycle."""
        async with self._step_lock:
            self.tick_count += 1
            now_iso = datetime.now(timezone.utc).isoformat()
            self.last_tick_at = now_iso

            # 1) Advance simulated market OR refresh live real-market quotes without random drift
            if self.settings.market_data_mode == "live":
                now_mono = time.monotonic()
                if (now_mono - self._last_live_poll_ts) >= max(2.0, self.settings.live_poll_interval):
                    await self.refresh_live_quotes()
            else:
                self.market_data.step_all()

            # 2) Process pending limit/stop paper orders & two-stage trailing stops
            self.adapters.paper.process_market_tick()
            risk_exits = await self._manage_open_positions(advance_bar=True)

            adapter = self.adapters.get()
            account = self.apply_drawdown_baseline(await adapter.get_account())
            positions = await adapter.get_positions()

            # 3) Check drawdown kill switch
            if account.drawdown_pct >= self.settings.max_daily_drawdown_pct and not self.kill_switch_active:
                self.activate_kill_switch(
                    f"Auto kill-switch: daily drawdown {account.drawdown_pct:.2%} >= {self.settings.max_daily_drawdown_pct:.2%}"
                )
                if self.autonomy_cfg.auto_review_on_stop:
                    try:
                        if self.db.list_trade_journal(limit=1, session_id=self.session_id):
                            asyncio.create_task(
                                self.advisor.generate_review(
                                    session_id=self.session_id,
                                    broker=adapter.adapter_id,
                                    mode=self.trading_mode,
                                    autonomy_cfg=self.autonomy_cfg,
                                    use_ai=False,
                                )
                            )
                    except Exception:
                        pass

            # 4) Evaluate enabled strategies if autonomous mode is enabled
            emitted_signals: list[dict[str, Any]] = []
            executed_orders: list[dict[str, Any]] = []

            if self.autonomous_enabled and not self.kill_switch_active:
                target_cat = "paper" if self.trading_mode == "paper" else "live"
                wls = self.db.list_watchlists(category=target_cat)
                wl_symbols: list[str] = []
                for wl in wls:
                    for sym in wl.get("symbols", []):
                        if sym not in wl_symbols:
                            wl_symbols.append(sym)
                active_symbols = wl_symbols or ["SPY", "QQQ", "NVDA", "BTC-USD", "ETH-USD", "ES", "GC"]
                pos_map = {p.symbol: p for p in positions}

                for sym in active_symbols:
                    bars = self.market_data.get_bars(sym, limit=120)
                    quote = self.market_data.get_quote(sym)
                    if not bars or not quote:
                        continue
                    regime_info = detect_market_regime(bars)
                    self._symbol_regimes[sym] = regime_info
                    regime = str(regime_info["regime"])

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

                    buy_score = 0.0
                    sell_score = 0.0
                    best_buy = None
                    best_buy_conf = 0.0
                    best_sell = None
                    best_sell_conf = 0.0

                    for sid in self.strategies.enabled_ids():
                        strat = self.strategies.get(sid)
                        if quote.asset_class not in strat.supported_assets:
                            continue
                        sig = strat.evaluate(sym, bars, context=ctx)
                        if sig.action != SignalAction.HOLD:
                            self.db.save_signal(sig)
                            emitted_signals.append(sig.model_dump())

                            w_reg = regime_weight(sid, regime, enabled=self.autonomy_cfg.regime_filter_enabled)
                            _, _, perf_mult = (
                                self.advisor.strategy_performance_stats(sid)
                                if self.autonomy_cfg.adaptive_sizing_enabled
                                else (0.55, 1.6, 1.0)
                            )
                            eff_conf = min(0.99, sig.confidence * w_reg * max(0.65, perf_mult))

                            if sig.action == SignalAction.BUY:
                                buy_score += eff_conf
                                if best_buy is None or eff_conf > best_buy_conf:
                                    best_buy = sig
                                    best_buy_conf = eff_conf
                            else:
                                sell_score += eff_conf
                                if best_sell is None or eff_conf > best_sell_conf:
                                    best_sell = sig
                                    best_sell_conf = eff_conf

                    if best_buy is None and best_sell is None:
                        continue

                    # Prevent whipsaw when opposing strategies conflict closely
                    if buy_score > 0.0 and sell_score > 0.0:
                        stronger = max(buy_score, sell_score)
                        weaker = min(buy_score, sell_score)
                        ratio = 0.60 if self.autonomy_cfg.consensus_required else 0.72
                        if weaker >= stronger * ratio or (stronger - weaker) < 0.06:
                            continue

                    if buy_score >= sell_score and best_buy is not None:
                        best_signal = best_buy
                        best_eff_conf = best_buy_conf
                    elif best_sell is not None:
                        best_signal = best_sell
                        best_eff_conf = best_sell_conf
                    else:
                        continue

                    req_conf = self.autonomy_cfg.min_confidence + (0.06 if regime == "high_vol" else 0.0)
                    if best_eff_conf < req_conf:
                        continue

                    existing = pos_map.get(sym)
                    desired_side = OrderSide.BUY if best_signal.action == SignalAction.BUY else OrderSide.SELL
                    if existing is not None:
                        same_dir = (existing.side == "long" and desired_side == OrderSide.BUY) or (
                            existing.side == "short" and desired_side == OrderSide.SELL
                        )
                        if same_dir:
                            continue
                        if sym not in self._position_entry_tick:
                            self._position_entry_tick[sym] = self.tick_count
                        ticks_held = self.tick_count - self._position_entry_tick[sym]
                        if ticks_held < self.autonomy_cfg.min_hold_ticks:
                            continue
                        if best_eff_conf < self.autonomy_cfg.flip_confidence:
                            continue

                        close_ord = await adapter.close_position(sym, reason=f"signal_flip:{best_signal.strategy_id}")
                        if close_ord:
                            executed_orders.append(close_ord.model_dump())
                            positions = await adapter.get_positions()
                            pos_map = {p.symbol: p for p in positions}
                            account = self.apply_drawdown_baseline(await adapter.get_account())
                            self._position_entry_tick.pop(sym, None)
                        continue

                    # Respect post-loss cooldown before opening a new trade
                    if self.tick_count < self._symbol_cooldown_until.get(sym, 0):
                        continue

                    mult = self.market_data.get_contract_multiplier(sym)
                    win_rate, payoff_ratio, perf_mult = (
                        self.advisor.strategy_performance_stats(best_signal.strategy_id)
                        if self.autonomy_cfg.adaptive_sizing_enabled
                        else (0.55, 1.6, 1.0)
                    )
                    sizing = self.risk.size_position(
                        equity=account.equity,
                        entry_price=quote.last,
                        atr=quote.atr,
                        side=desired_side,
                        contract_multiplier=mult,
                        win_rate=win_rate,
                        avg_win_loss_ratio=payoff_ratio,
                        asset_class=quote.asset_class,
                        sentiment_score=sent,
                    )

                    # Never force 1 oversized whole contract when risk/notional caps dictate < 1 unit
                    is_fractional = quote.asset_class in {quote.asset_class.CRYPTO, quote.asset_class.FOREX}
                    if not is_fractional and (sizing.atr_qty < 1.0 or sizing.notional_cap_qty < 1.0):
                        continue

                    vol_mult = 0.65 if regime == "high_vol" else 1.0
                    streak = (
                        self.advisor.strategy_loss_streak(best_signal.strategy_id)
                        if self.autonomy_cfg.loss_streak_breaker
                        else 0
                    )
                    cb_mult = self.advisor.circuit_breaker_multiplier(streak)
                    adj_qty = sizing.final_qty * vol_mult * min(1.2, perf_mult) * cb_mult
                    if is_fractional:
                        qty = round(max(0.001, adj_qty), 4)
                    else:
                        qty_int = int(round(adj_qty))
                        if qty_int < 1:
                            continue
                        qty = float(qty_int)

                    notional = qty * quote.last * mult
                    check = self.risk.check_pre_trade_risk(
                        account=account,
                        positions=positions,
                        order_notional=notional,
                        side=desired_side,
                        symbol=sym,
                        kill_switch_active=self.kill_switch_active,
                        sentiment_score=sent,
                        enforce_symbol_cap=True,
                    )
                    if not check.allowed:
                        continue

                    req = OrderRequest(
                        symbol=sym,
                        side=desired_side,
                        qty=qty,
                        order_type=OrderType.MARKET,
                        asset_class=quote.asset_class,
                        broker=adapter.adapter_id,
                        strategy_id=best_signal.strategy_id,
                        stop_loss=best_signal.stop_loss or sizing.stop_loss,
                        take_profit=best_signal.take_profit or sizing.take_profit,
                        meta={"reason": f"{best_signal.reason} [{regime}]", "confidence": round(best_eff_conf, 3)},
                    )
                    order = await adapter.place_order(req)
                    executed_orders.append(order.model_dump())
                    self._position_entry_tick[sym] = self.tick_count
                    positions = await adapter.get_positions()
                    pos_map = {p.symbol: p for p in positions}
                    account = self.apply_drawdown_baseline(await adapter.get_account())

            # 5) Persist equity point & broadcast snapshot
            account = self.apply_drawdown_baseline(await adapter.get_account())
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
            account = self.apply_drawdown_baseline(await adapter.get_account())
            positions = await adapter.get_positions()
            orders = await adapter.get_orders(limit=40)
            fills = await adapter.get_fills(limit=40)
        except Exception:
            account = self.apply_drawdown_baseline(await self.adapters.paper.get_account())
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

    def _apply_vault_to_settings(self) -> None:
        merged = replace(self._base_settings)
        for env_key, (attr_name, parser) in _VAULT_SETTINGS_MAP.items():
            if self.vault.has_vault_key(env_key):
                raw = self.vault.get_value(env_key)
                if raw is not None and (raw != "" or env_key == "MERIDIAN_WEBHOOK_SECRET"):
                    try:
                        setattr(merged, attr_name, parser(raw))
                    except (ValueError, TypeError):
                        pass
        if merged.market_data_mode not in {"live", "simulated"}:
            merged.market_data_mode = "live"
        self.settings = merged

    async def reload_from_vault(self, changed_keys: Optional[set[str]] = None) -> None:
        self._apply_vault_to_settings()
        self.market_data.mode = self.settings.market_data_mode
        self.risk.settings = self.settings
        self.webhooks.settings = self.settings
        self.adapters.reload(self.settings, getenv=self.vault.get_str)
        if changed_keys and "MERIDIAN_DEFAULT_BROKER" in changed_keys:
            if self.settings.default_broker in {a["adapter_id"] for a in self.adapters.list_adapters()}:
                self.adapters.set_active(self.settings.default_broker)
        self.ai.reload(
            self.settings,
            getenv=self.vault.get_str,
            env_provider=self.vault.resolved_env_map,
        )
        try:
            snap = await self.snapshot_payload(extra={"event": "settings_reloaded"})
            await self.ws_hub.broadcast(snap)
        except Exception:
            pass

    def _on_paper_trade_closed(self, record: dict[str, Any]) -> None:
        sym = str(record.get("symbol", "")).upper()
        enriched = {
            **record,
            "session_id": self.session_id,
            "mode": self.trading_mode,
            "regime": self._symbol_regimes.get(sym, {}).get("regime", record.get("regime", "unknown")),
        }
        self.db.save_trade_journal_entry(enriched)
        if float(enriched.get("net_pnl", 0.0)) < 0.0:
            self._symbol_cooldown_until[sym] = self.tick_count + self.autonomy_cfg.cooldown_ticks

    def autonomy_status(self) -> dict[str, Any]:
        active_cooldowns = {
            sym: until_tick - self.tick_count
            for sym, until_tick in self._symbol_cooldown_until.items()
            if until_tick > self.tick_count
        }
        return {
            "session_id": self.session_id,
            "config": self.autonomy_cfg.model_dump(),
            "regimes": self._symbol_regimes,
            "cooldowns": active_cooldowns,
            "tick_count": self.tick_count,
        }

    def update_autonomy_config(self, cfg: AutonomyConfig) -> dict[str, Any]:
        self.autonomy_cfg = cfg
        self.db.set_state("autonomy_config", cfg.model_dump())
        return self.autonomy_status()

    async def switch_mode(self, mode: str, broker: Optional[str] = None) -> dict[str, Any]:
        m = mode.strip().lower()
        if m not in {"paper", "live"}:
            raise ValueError("mode must be 'paper' or 'live'")

        target_broker = (broker or "").strip().lower()
        if m == "paper":
            chosen = target_broker or "paper"
            if chosen != "paper":
                adapter = self.adapters.get(chosen)
                if not adapter.is_configured():
                    raise ValueError(f"Broker '{chosen}' is not configured in Settings & Vault")
            self.trading_mode = "paper"
            self.adapters.set_active(chosen)
        else:
            if not target_broker or target_broker == "paper":
                configured = [
                    a["adapter_id"]
                    for a in self.adapters.list_adapters()
                    if a["adapter_id"] != "paper" and a.get("configured")
                ]
                if not configured:
                    raise ValueError(
                        "No live broker configured. Add broker credentials in Settings & Vault before enabling Live mode."
                    )
                chosen = configured[0]
            else:
                adapter = self.adapters.get(target_broker)
                if not adapter.is_configured():
                    raise ValueError(f"Live broker '{target_broker}' is not configured in Settings & Vault")
                chosen = target_broker
            self.trading_mode = "live"
            self.adapters.set_active(chosen)

        self.db.set_state("trading_mode", self.trading_mode)
        snap = await self.snapshot_payload(extra={"event": "mode_switched"})
        await self.ws_hub.broadcast(snap)
        return snap

    async def reset_paper_account(
        self,
        initial_capital: Optional[float] = None,
        clear_history: bool = True,
    ) -> dict[str, Any]:
        async with self._step_lock:
            snap_acct = self.adapters.paper.reset_account(initial_capital=initial_capital, clear_history=clear_history)
            self._drawdown_baselines["paper"] = float(max(0.0, snap_acct.equity))
            self.db.set_state("drawdown_baselines", self._drawdown_baselines)
            self.kill_switch_active = False
            self.kill_switch_reason = None
            self.session_id = f"sess-{uuid.uuid4().hex[:8]}"
            self._position_entry_tick.clear()
            self._symbol_cooldown_until.clear()
            self.db.append_equity_point(
                timestamp=datetime.now(timezone.utc).isoformat(),
                broker="paper",
                equity=snap_acct.equity,
                cash=snap_acct.cash,
                unrealized_pnl=snap_acct.unrealized_pnl,
                realized_pnl=snap_acct.realized_pnl,
                drawdown_pct=0.0,
            )
        frame = await self.snapshot_payload(extra={"event": "paper_reset"})
        await self.ws_hub.broadcast(frame)
        return frame

    async def adjust_paper_balance(self, amount: float, mode: str = "set") -> dict[str, Any]:
        async with self._step_lock:
            snap_acct = self.adapters.paper.adjust_balance(amount=amount, mode=mode)
            self._drawdown_baselines["paper"] = float(max(0.0, snap_acct.equity))
            self.db.set_state("drawdown_baselines", self._drawdown_baselines)
            if self.adapters.active_broker == "paper":
                self.kill_switch_active = False
                self.kill_switch_reason = None
            self.db.append_equity_point(
                timestamp=datetime.now(timezone.utc).isoformat(),
                broker="paper",
                equity=snap_acct.equity,
                cash=snap_acct.cash,
                unrealized_pnl=snap_acct.unrealized_pnl,
                realized_pnl=snap_acct.realized_pnl,
                drawdown_pct=0.0,
            )
        frame = await self.snapshot_payload(extra={"event": "paper_balance_adjusted"})
        await self.ws_hub.broadcast(frame)
        return frame

    async def get_overview_accounts(self) -> dict[str, Any]:
        brokers: list[dict[str, Any]] = []
        for meta in self.adapters.list_adapters():
            aid = meta["adapter_id"]
            item: dict[str, Any] = {**meta, "account": None}
            if aid == "paper" or meta.get("configured"):
                try:
                    acct = self.apply_drawdown_baseline(await self.adapters.get(aid).get_account())
                    item["account"] = acct.model_dump()
                except Exception as exc:
                    item["error"] = str(exc)
            brokers.append(item)
        return {
            "trading_mode": self.trading_mode,
            "active_broker": self.adapters.active_broker,
            "brokers": brokers,
        }
