"""SQLite persistence layer for Meridian with WAL mode and thread safety."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from meridian.models import (
    AIResponse,
    AssetClass,
    Bar,
    Fill,
    NewsItem,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    StrategySignal,
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    """Thread-safe SQLite store with WAL mode."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS engine_state (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS orders (
                order_id TEXT PRIMARY KEY,
                client_order_id TEXT,
                broker TEXT NOT NULL,
                symbol TEXT NOT NULL,
                asset_class TEXT NOT NULL,
                side TEXT NOT NULL,
                order_type TEXT NOT NULL,
                qty REAL NOT NULL,
                filled_qty REAL NOT NULL,
                limit_price REAL,
                stop_price REAL,
                avg_fill_price REAL,
                status TEXT NOT NULL,
                strategy_id TEXT,
                stop_loss REAL,
                take_profit REAL,
                reason TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                meta_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_orders_created_at ON orders(created_at DESC);

            CREATE TABLE IF NOT EXISTS fills (
                fill_id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                broker TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                qty REAL NOT NULL,
                price REAL NOT NULL,
                commission REAL NOT NULL,
                realized_pnl REAL NOT NULL,
                timestamp TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_fills_ts ON fills(timestamp DESC);

            CREATE TABLE IF NOT EXISTS positions (
                symbol TEXT NOT NULL,
                broker TEXT NOT NULL,
                asset_class TEXT NOT NULL,
                qty REAL NOT NULL,
                side TEXT NOT NULL,
                avg_entry_price REAL NOT NULL,
                market_price REAL NOT NULL,
                contract_multiplier REAL NOT NULL,
                unrealized_pnl REAL NOT NULL,
                realized_pnl REAL NOT NULL,
                stop_loss REAL,
                take_profit REAL,
                initial_risk_per_unit REAL,
                trailing_atr REAL,
                high_water_mark REAL,
                low_water_mark REAL,
                breakeven_activated INTEGER NOT NULL DEFAULT 0,
                strategy_id TEXT,
                opened_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (symbol, broker)
            );

            CREATE TABLE IF NOT EXISTS equity_curve (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                broker TEXT NOT NULL,
                equity REAL NOT NULL,
                cash REAL NOT NULL,
                unrealized_pnl REAL NOT NULL,
                realized_pnl REAL NOT NULL,
                drawdown_pct REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS signals (
                signal_id TEXT PRIMARY KEY,
                strategy_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                action TEXT NOT NULL,
                confidence REAL NOT NULL,
                price REAL NOT NULL,
                stop_loss REAL,
                take_profit REAL,
                reason TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                timestamp TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_signals_ts ON signals(timestamp DESC);

            CREATE TABLE IF NOT EXISTS strategy_configs (
                strategy_id TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1,
                version INTEGER NOT NULL DEFAULT 1,
                params_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS strategy_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                params_json TEXT NOT NULL,
                source TEXT NOT NULL,
                note TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(strategy_id, version)
            );

            CREATE TABLE IF NOT EXISTS lab_runs (
                run_id TEXT PRIMARY KEY,
                strategy_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                result_json TEXT NOT NULL,
                promoted INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_lab_runs_ts ON lab_runs(created_at DESC);

            CREATE TABLE IF NOT EXISTS news_items (
                news_id TEXT PRIMARY KEY,
                headline TEXT NOT NULL,
                body TEXT NOT NULL,
                source TEXT NOT NULL,
                category TEXT NOT NULL,
                symbols_json TEXT NOT NULL,
                sentiment_score REAL NOT NULL,
                sentiment_label TEXT NOT NULL,
                confidence REAL NOT NULL,
                published_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_news_published ON news_items(published_at DESC);

            CREATE TABLE IF NOT EXISTS webhook_events (
                event_id TEXT PRIMARY KEY,
                alert_id TEXT,
                payload_hash TEXT NOT NULL,
                symbol TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                order_id TEXT,
                detail TEXT,
                payload_json TEXT NOT NULL,
                received_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_webhook_hash ON webhook_events(payload_hash);

            CREATE TABLE IF NOT EXISTS ai_invocations (
                invocation_id TEXT PRIMARY KEY,
                harness_id TEXT NOT NULL,
                model TEXT NOT NULL,
                ok INTEGER NOT NULL,
                prompt TEXT NOT NULL,
                response_text TEXT NOT NULL,
                latency_ms REAL NOT NULL,
                error TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                is_secret INTEGER NOT NULL DEFAULT 0,
                category TEXT NOT NULL DEFAULT 'custom',
                description TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS market_bars (
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume REAL NOT NULL,
                source TEXT NOT NULL DEFAULT 'recorded',
                PRIMARY KEY (symbol, timeframe, timestamp)
            );
            CREATE INDEX IF NOT EXISTS idx_market_bars_sym_tf_ts ON market_bars(symbol, timeframe, timestamp ASC);

            CREATE TABLE IF NOT EXISTS instruments (
                symbol TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                asset_class TEXT NOT NULL,
                exchange TEXT NOT NULL DEFAULT '',
                contract_multiplier REAL NOT NULL DEFAULT 1.0,
                spread_bps REAL NOT NULL DEFAULT 2.5,
                base_price REAL NOT NULL DEFAULT 100.0,
                annual_vol REAL NOT NULL DEFAULT 0.25,
                pair_benchmark TEXT,
                source TEXT NOT NULL DEFAULT 'custom',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS watchlists (
                watchlist_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'custom',
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS watchlist_symbols (
                watchlist_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                added_at TEXT NOT NULL,
                PRIMARY KEY (watchlist_id, symbol),
                FOREIGN KEY (watchlist_id) REFERENCES watchlists(watchlist_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS custom_strategies (
                strategy_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                timeframe TEXT NOT NULL DEFAULT '1h',
                supported_assets_json TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                version INTEGER NOT NULL DEFAULT 1,
                rules_json TEXT NOT NULL,
                params_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS custom_strategy_revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                rules_json TEXT NOT NULL,
                params_json TEXT NOT NULL,
                source TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(strategy_id, version)
            );

            CREATE TABLE IF NOT EXISTS backtest_runs (
                run_id TEXT PRIMARY KEY,
                strategy_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                status TEXT NOT NULL,
                progress_pct REAL NOT NULL DEFAULT 0.0,
                config_json TEXT NOT NULL,
                result_json TEXT,
                created_at TEXT NOT NULL,
                completed_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_backtest_runs_created ON backtest_runs(created_at DESC);

            CREATE TABLE IF NOT EXISTS trade_journal (
                trade_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                broker TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'paper',
                symbol TEXT NOT NULL,
                asset_class TEXT NOT NULL,
                strategy_id TEXT,
                side TEXT NOT NULL,
                qty REAL NOT NULL,
                entry_price REAL NOT NULL,
                exit_price REAL NOT NULL,
                gross_pnl REAL NOT NULL,
                commission REAL NOT NULL,
                net_pnl REAL NOT NULL,
                return_pct REAL NOT NULL,
                r_multiple REAL NOT NULL DEFAULT 0.0,
                hold_seconds REAL NOT NULL DEFAULT 0.0,
                entry_reason TEXT,
                exit_reason TEXT,
                regime TEXT,
                opened_at TEXT NOT NULL,
                closed_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_trade_journal_closed ON trade_journal(closed_at DESC);
            CREATE INDEX IF NOT EXISTS idx_trade_journal_strat ON trade_journal(strategy_id);
            CREATE INDEX IF NOT EXISTS idx_trade_journal_ac ON trade_journal(asset_class);

            CREATE TABLE IF NOT EXISTS session_reviews (
                review_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                broker TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'paper',
                created_at TEXT NOT NULL,
                trades_analyzed INTEGER NOT NULL,
                lifetime_trades INTEGER NOT NULL,
                session_net_pnl REAL NOT NULL,
                lifetime_net_pnl REAL NOT NULL,
                win_rate REAL NOT NULL,
                profit_factor REAL NOT NULL,
                summary_json TEXT NOT NULL,
                applied INTEGER NOT NULL DEFAULT 0,
                applied_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_session_reviews_created ON session_reviews(created_at DESC);
            """
        )
        for stmt in (
            "ALTER TABLE fills ADD COLUMN asset_class TEXT NOT NULL DEFAULT 'equity'",
            "ALTER TABLE fills ADD COLUMN strategy_id TEXT",
            "ALTER TABLE fills ADD COLUMN reason TEXT",
            "ALTER TABLE positions ADD COLUMN partial_tp_taken INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE positions ADD COLUMN take_profit_1 REAL",
            "ALTER TABLE positions ADD COLUMN bars_held INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE positions ADD COLUMN stop_mode TEXT NOT NULL DEFAULT 'initial'",
        ):
            try:
                self._conn.execute(stmt)
            except sqlite3.OperationalError:
                pass
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- Engine State ---

    def set_state(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO engine_state (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, json.dumps(value), utc_now_iso()),
            )
            self._conn.commit()

    def get_state(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM engine_state WHERE key = ?",
                (key,),
            ).fetchone()
            if row is None:
                return default
            return json.loads(row["value_json"])

    # --- Orders ---

    def save_order(self, order: Order) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO orders (
                    order_id, client_order_id, broker, symbol, asset_class, side,
                    order_type, qty, filled_qty, limit_price, stop_price,
                    avg_fill_price, status, strategy_id, stop_loss, take_profit,
                    reason, created_at, updated_at, meta_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_id) DO UPDATE SET
                    filled_qty = excluded.filled_qty,
                    avg_fill_price = excluded.avg_fill_price,
                    status = excluded.status,
                    reason = excluded.reason,
                    updated_at = excluded.updated_at,
                    meta_json = excluded.meta_json
                """,
                (
                    order.order_id,
                    order.client_order_id,
                    order.broker,
                    order.symbol,
                    order.asset_class.value,
                    order.side.value,
                    order.order_type.value,
                    order.qty,
                    order.filled_qty,
                    order.limit_price,
                    order.stop_price,
                    order.avg_fill_price,
                    order.status.value,
                    order.strategy_id,
                    order.stop_loss,
                    order.take_profit,
                    order.reason,
                    order.created_at,
                    order.updated_at,
                    json.dumps(order.meta),
                ),
            )
            self._conn.commit()

    def _row_to_order(self, row: sqlite3.Row) -> Order:
        return Order(
            order_id=row["order_id"],
            client_order_id=row["client_order_id"],
            broker=row["broker"],
            symbol=row["symbol"],
            asset_class=AssetClass(row["asset_class"]),
            side=OrderSide(row["side"]),
            order_type=OrderType(row["order_type"]),
            qty=row["qty"],
            filled_qty=row["filled_qty"],
            limit_price=row["limit_price"],
            stop_price=row["stop_price"],
            avg_fill_price=row["avg_fill_price"],
            status=OrderStatus(row["status"]),
            strategy_id=row["strategy_id"],
            stop_loss=row["stop_loss"],
            take_profit=row["take_profit"],
            reason=row["reason"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            meta=json.loads(row["meta_json"]),
        )

    def get_order(self, order_id: str) -> Optional[Order]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            return self._row_to_order(row) if row else None

    def list_orders(
        self,
        broker: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 100,
    ) -> list[Order]:
        with self._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if broker:
                clauses.append("broker = ?")
                params.append(broker)
            if status:
                clauses.append("status = ?")
                params.append(status)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(limit)
            rows = self._conn.execute(
                f"SELECT * FROM orders {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._row_to_order(r) for r in rows]

    # --- Fills ---

    def save_fill(self, fill: Fill) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO fills (
                    fill_id, order_id, broker, symbol, asset_class, strategy_id, reason,
                    side, qty, price, commission, realized_pnl, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fill.fill_id,
                    fill.order_id,
                    fill.broker,
                    fill.symbol,
                    fill.asset_class.value,
                    fill.strategy_id,
                    fill.reason,
                    fill.side.value,
                    fill.qty,
                    fill.price,
                    fill.commission,
                    fill.realized_pnl,
                    fill.timestamp,
                ),
            )
            self._conn.commit()

    def list_fills(self, broker: Optional[str] = None, limit: int = 100) -> list[Fill]:
        with self._lock:
            if broker:
                rows = self._conn.execute(
                    "SELECT * FROM fills WHERE broker = ? ORDER BY timestamp DESC LIMIT ?",
                    (broker, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM fills ORDER BY timestamp DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                Fill(
                    fill_id=r["fill_id"],
                    order_id=r["order_id"],
                    broker=r["broker"],
                    symbol=r["symbol"],
                    asset_class=AssetClass(r["asset_class"] or "equity") if "asset_class" in r.keys() else AssetClass.EQUITY,
                    strategy_id=r["strategy_id"] if "strategy_id" in r.keys() else None,
                    reason=r["reason"] if "reason" in r.keys() else None,
                    side=OrderSide(r["side"]),
                    qty=r["qty"],
                    price=r["price"],
                    commission=r["commission"],
                    realized_pnl=r["realized_pnl"],
                    timestamp=r["timestamp"],
                )
                for r in rows
            ]

    # --- Positions ---

    def save_position(self, pos: Position) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO positions (
                    symbol, broker, asset_class, qty, side, avg_entry_price,
                    market_price, contract_multiplier, unrealized_pnl, realized_pnl,
                    stop_loss, take_profit, take_profit_1, partial_tp_taken, bars_held,
                    initial_risk_per_unit, trailing_atr, high_water_mark, low_water_mark,
                    breakeven_activated, stop_mode, strategy_id, opened_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, broker) DO UPDATE SET
                    qty = excluded.qty,
                    side = excluded.side,
                    avg_entry_price = excluded.avg_entry_price,
                    market_price = excluded.market_price,
                    contract_multiplier = excluded.contract_multiplier,
                    unrealized_pnl = excluded.unrealized_pnl,
                    realized_pnl = excluded.realized_pnl,
                    stop_loss = excluded.stop_loss,
                    take_profit = excluded.take_profit,
                    take_profit_1 = excluded.take_profit_1,
                    partial_tp_taken = excluded.partial_tp_taken,
                    bars_held = excluded.bars_held,
                    initial_risk_per_unit = excluded.initial_risk_per_unit,
                    trailing_atr = excluded.trailing_atr,
                    high_water_mark = excluded.high_water_mark,
                    low_water_mark = excluded.low_water_mark,
                    breakeven_activated = excluded.breakeven_activated,
                    stop_mode = excluded.stop_mode,
                    strategy_id = excluded.strategy_id,
                    updated_at = excluded.updated_at
                """,
                (
                    pos.symbol,
                    pos.broker,
                    pos.asset_class.value,
                    pos.qty,
                    pos.side,
                    pos.avg_entry_price,
                    pos.market_price,
                    pos.contract_multiplier,
                    pos.unrealized_pnl,
                    pos.realized_pnl,
                    pos.stop_loss,
                    pos.take_profit,
                    pos.take_profit_1,
                    1 if pos.partial_tp_taken else 0,
                    int(pos.bars_held),
                    pos.initial_risk_per_unit,
                    pos.trailing_atr,
                    pos.high_water_mark,
                    pos.low_water_mark,
                    1 if pos.breakeven_activated else 0,
                    pos.stop_mode or "initial",
                    pos.strategy_id,
                    pos.opened_at,
                    pos.updated_at,
                ),
            )
            self._conn.commit()

    def delete_position(self, symbol: str, broker: str = "paper") -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM positions WHERE symbol = ? AND broker = ?",
                (symbol, broker),
            )
            self._conn.commit()

    def list_positions(self, broker: Optional[str] = None) -> list[Position]:
        with self._lock:
            if broker:
                rows = self._conn.execute(
                    "SELECT * FROM positions WHERE broker = ? ORDER BY opened_at ASC",
                    (broker,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM positions ORDER BY opened_at ASC"
                ).fetchall()
            out: list[Position] = []
            for r in rows:
                keys = r.keys()
                out.append(
                    Position(
                        symbol=r["symbol"],
                        broker=r["broker"],
                        asset_class=AssetClass(r["asset_class"]),
                        qty=r["qty"],
                        side=r["side"],
                        avg_entry_price=r["avg_entry_price"],
                        market_price=r["market_price"],
                        contract_multiplier=r["contract_multiplier"],
                        unrealized_pnl=r["unrealized_pnl"],
                        realized_pnl=r["realized_pnl"],
                        stop_loss=r["stop_loss"],
                        take_profit=r["take_profit"],
                        take_profit_1=r["take_profit_1"] if "take_profit_1" in keys else None,
                        partial_tp_taken=bool(r["partial_tp_taken"]) if "partial_tp_taken" in keys else False,
                        bars_held=int(r["bars_held"] or 0) if "bars_held" in keys else 0,
                        initial_risk_per_unit=r["initial_risk_per_unit"],
                        trailing_atr=r["trailing_atr"],
                        high_water_mark=r["high_water_mark"],
                        low_water_mark=r["low_water_mark"],
                        breakeven_activated=bool(r["breakeven_activated"]),
                        stop_mode=str(r["stop_mode"] or "initial") if "stop_mode" in keys else "initial",
                        strategy_id=r["strategy_id"],
                        opened_at=r["opened_at"],
                        updated_at=r["updated_at"],
                    )
                )
            return out

    # --- Equity Curve ---

    def append_equity_point(
        self,
        timestamp: str,
        broker: str,
        equity: float,
        cash: float,
        unrealized_pnl: float,
        realized_pnl: float,
        drawdown_pct: float,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO equity_curve (
                    timestamp, broker, equity, cash, unrealized_pnl, realized_pnl, drawdown_pct
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (timestamp, broker, equity, cash, unrealized_pnl, realized_pnl, drawdown_pct),
            )
            self._conn.commit()

    def list_equity_curve(self, limit: int = 300) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM equity_curve ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    # --- Signals ---

    def save_signal(self, signal: StrategySignal) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO signals (
                    signal_id, strategy_id, symbol, action, confidence, price,
                    stop_loss, take_profit, reason, metadata_json, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    signal.signal_id,
                    signal.strategy_id,
                    signal.symbol,
                    signal.action.value,
                    signal.confidence,
                    signal.price,
                    signal.stop_loss,
                    signal.take_profit,
                    signal.reason,
                    json.dumps(signal.metadata),
                    signal.timestamp,
                ),
            )
            self._conn.commit()

    def list_signals(self, strategy_id: Optional[str] = None, limit: int = 100) -> list[StrategySignal]:
        with self._lock:
            if strategy_id:
                rows = self._conn.execute(
                    "SELECT * FROM signals WHERE strategy_id = ? ORDER BY timestamp DESC LIMIT ?",
                    (strategy_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM signals ORDER BY timestamp DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                StrategySignal(
                    signal_id=r["signal_id"],
                    strategy_id=r["strategy_id"],
                    symbol=r["symbol"],
                    action=r["action"],
                    confidence=r["confidence"],
                    price=r["price"],
                    stop_loss=r["stop_loss"],
                    take_profit=r["take_profit"],
                    reason=r["reason"],
                    metadata=json.loads(r["metadata_json"]),
                    timestamp=r["timestamp"],
                )
                for r in rows
            ]

    # --- Strategy Configs & Versions ---

    def get_strategy_config(self, strategy_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM strategy_configs WHERE strategy_id = ?",
                (strategy_id,),
            ).fetchone()
            if not row:
                return None
            return {
                "strategy_id": row["strategy_id"],
                "enabled": bool(row["enabled"]),
                "version": row["version"],
                "params": json.loads(row["params_json"]),
                "updated_at": row["updated_at"],
            }

    def save_strategy_config(
        self,
        strategy_id: str,
        enabled: bool,
        version: int,
        params: dict[str, Any],
        source: str = "system",
        note: str = "",
        record_version: bool = True,
    ) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO strategy_configs (strategy_id, enabled, version, params_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(strategy_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    version = excluded.version,
                    params_json = excluded.params_json,
                    updated_at = excluded.updated_at
                """,
                (strategy_id, 1 if enabled else 0, version, json.dumps(params), now),
            )
            if record_version:
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO strategy_versions (
                        strategy_id, version, params_json, source, note, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (strategy_id, version, json.dumps(params), source, note, now),
                )
            self._conn.commit()

    def list_strategy_versions(self, strategy_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM strategy_versions WHERE strategy_id = ? ORDER BY version DESC",
                (strategy_id,),
            ).fetchall()
            return [
                {
                    "strategy_id": r["strategy_id"],
                    "version": r["version"],
                    "params": json.loads(r["params_json"]),
                    "source": r["source"],
                    "note": r["note"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    def get_strategy_version(self, strategy_id: str, version: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM strategy_versions WHERE strategy_id = ? AND version = ?",
                (strategy_id, version),
            ).fetchone()
            if not row:
                return None
            return {
                "strategy_id": row["strategy_id"],
                "version": row["version"],
                "params": json.loads(row["params_json"]),
                "source": row["source"],
                "note": row["note"],
                "created_at": row["created_at"],
            }

    # --- Walk-Forward Lab Runs ---

    def save_lab_run(
        self,
        run_id: str,
        strategy_id: str,
        symbol: str,
        result: dict[str, Any],
        promoted: bool,
        created_at: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO lab_runs (run_id, strategy_id, symbol, result_json, promoted, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    result_json = excluded.result_json,
                    promoted = excluded.promoted
                """,
                (run_id, strategy_id, symbol, json.dumps(result), 1 if promoted else 0, created_at),
            )
            self._conn.commit()

    def get_lab_run(self, run_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT result_json FROM lab_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            return json.loads(row["result_json"]) if row else None

    def list_lab_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT result_json FROM lab_runs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [json.loads(r["result_json"]) for r in rows]

    # --- News Items ---

    def save_news_item(self, item: NewsItem) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO news_items (
                    news_id, headline, body, source, category, symbols_json,
                    sentiment_score, sentiment_label, confidence, published_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.news_id,
                    item.headline,
                    item.body,
                    item.source,
                    item.category,
                    json.dumps(item.symbols),
                    item.sentiment_score,
                    item.sentiment_label,
                    item.confidence,
                    item.published_at,
                ),
            )
            self._conn.commit()

    def list_news_items(self, symbol: Optional[str] = None, limit: int = 100) -> list[NewsItem]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM news_items ORDER BY published_at DESC LIMIT ?",
                (limit * 2 if symbol else limit,),
            ).fetchall()
            items: list[NewsItem] = []
            for r in rows:
                syms = json.loads(r["symbols_json"])
                if symbol and symbol.upper() not in [s.upper() for s in syms]:
                    continue
                items.append(
                    NewsItem(
                        news_id=r["news_id"],
                        headline=r["headline"],
                        body=r["body"],
                        source=r["source"],
                        category=r["category"],
                        symbols=syms,
                        sentiment_score=r["sentiment_score"],
                        sentiment_label=r["sentiment_label"],
                        confidence=r["confidence"],
                        published_at=r["published_at"],
                    )
                )
                if len(items) >= limit:
                    break
            return items

    # --- Webhook Events ---

    def is_duplicate_webhook(self, alert_id: Optional[str], payload_hash: str) -> bool:
        with self._lock:
            if alert_id:
                row = self._conn.execute(
                    "SELECT 1 FROM webhook_events WHERE alert_id = ? LIMIT 1",
                    (alert_id,),
                ).fetchone()
                if row is not None:
                    return True
            row = self._conn.execute(
                "SELECT 1 FROM webhook_events WHERE payload_hash = ? LIMIT 1",
                (payload_hash,),
            ).fetchone()
            return row is not None

    def save_webhook_event(
        self,
        event_id: str,
        alert_id: Optional[str],
        payload_hash: str,
        symbol: str,
        action: str,
        status: str,
        order_id: Optional[str],
        detail: Optional[str],
        payload: dict[str, Any],
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO webhook_events (
                    event_id, alert_id, payload_hash, symbol, action, status,
                    order_id, detail, payload_json, received_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    alert_id,
                    payload_hash,
                    symbol,
                    action,
                    status,
                    order_id,
                    detail,
                    json.dumps(payload),
                    utc_now_iso(),
                ),
            )
            self._conn.commit()

    def list_webhook_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM webhook_events ORDER BY received_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                item = dict(r)
                item["payload"] = json.loads(item.pop("payload_json"))
                out.append(item)
            return out

    # --- AI Invocations ---

    def save_ai_invocation(self, prompt: str, response: AIResponse) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO ai_invocations (
                    invocation_id, harness_id, model, ok, prompt,
                    response_text, latency_ms, error, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    response.invocation_id,
                    response.harness_id,
                    response.model,
                    1 if response.ok else 0,
                    prompt,
                    response.content,
                    response.latency_ms,
                    response.error,
                    response.created_at,
                ),
            )
            self._conn.commit()

    def list_ai_invocations(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM ai_invocations ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [
                {
                    "invocation_id": r["invocation_id"],
                    "harness_id": r["harness_id"],
                    "model": r["model"],
                    "ok": bool(r["ok"]),
                    "prompt": r["prompt"],
                    "content": r["response_text"],
                    "latency_ms": r["latency_ms"],
                    "error": r["error"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    # --- Encrypted App Settings & Variables ---

    def upsert_app_setting(
        self,
        key: str,
        value: str,
        is_secret: bool = False,
        category: str = "custom",
        description: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO app_settings (key, value, is_secret, category, description, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    is_secret = excluded.is_secret,
                    category = excluded.category,
                    description = excluded.description,
                    updated_at = excluded.updated_at
                """,
                (key, value, 1 if is_secret else 0, category, description, utc_now_iso()),
            )
            self._conn.commit()

    def get_app_setting(self, key: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM app_settings WHERE key = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            return {
                "key": row["key"],
                "value": row["value"],
                "is_secret": bool(row["is_secret"]),
                "category": row["category"],
                "description": row["description"],
                "updated_at": row["updated_at"],
            }

    def list_app_settings(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM app_settings ORDER BY key ASC"
            ).fetchall()
            return [
                {
                    "key": r["key"],
                    "value": r["value"],
                    "is_secret": bool(r["is_secret"]),
                    "category": r["category"],
                    "description": r["description"],
                    "updated_at": r["updated_at"],
                }
                for r in rows
            ]

    def delete_app_setting(self, key: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
            self._conn.commit()
            return cur.rowcount > 0

    # --- Market Bars Data Vault ---

    def upsert_market_bars(
        self,
        symbol: str,
        timeframe: str,
        bars: list[Bar],
        source: str = "recorded",
    ) -> int:
        if not bars:
            return 0
        sym = symbol.upper()
        tf = timeframe.lower()
        rows = [
            (
                sym,
                tf,
                b.timestamp,
                float(b.open),
                float(b.high),
                float(b.low),
                float(b.close),
                float(b.volume),
                source,
            )
            for b in bars
        ]
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO market_bars (
                    symbol, timeframe, timestamp, open, high, low, close, volume, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, timeframe, timestamp) DO UPDATE SET
                    open = excluded.open,
                    high = excluded.high,
                    low = excluded.low,
                    close = excluded.close,
                    volume = excluded.volume,
                    source = excluded.source
                """,
                rows,
            )
            self._conn.commit()
        return len(rows)

    def list_market_bars(
        self,
        symbol: str,
        timeframe: str = "1h",
        start_ts: Optional[str] = None,
        end_ts: Optional[str] = None,
        limit: int = 5000,
    ) -> list[Bar]:
        sym = symbol.upper()
        tf = timeframe.lower()
        clauses = ["symbol = ?", "timeframe = ?"]
        params: list[Any] = [sym, tf]
        if start_ts:
            clauses.append("timestamp >= ?")
            params.append(start_ts)
        if end_ts:
            clauses.append("timestamp <= ?")
            params.append(end_ts)
        where = " AND ".join(clauses)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM (
                    SELECT * FROM market_bars
                    WHERE {where}
                    ORDER BY timestamp DESC
                    LIMIT ?
                ) sub
                ORDER BY timestamp ASC
                """,
                [*params, limit],
            ).fetchall()
            return [
                Bar(
                    symbol=r["symbol"],
                    timestamp=r["timestamp"],
                    open=r["open"],
                    high=r["high"],
                    low=r["low"],
                    close=r["close"],
                    volume=r["volume"],
                )
                for r in rows
            ]

    def list_datasets(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT symbol, timeframe, source, COUNT(*) AS bar_count,
                       MIN(timestamp) AS start_ts, MAX(timestamp) AS end_ts
                FROM market_bars
                GROUP BY symbol, timeframe, source
                ORDER BY symbol ASC, timeframe ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_market_bars_by_source(
        self,
        symbol: str,
        timeframe: str = "1h",
        sources: tuple[str, ...] = ("recorded", "simulated"),
    ) -> int:
        if not sources:
            return 0
        sym = symbol.upper()
        tf = timeframe.lower()
        placeholders = ",".join("?" for _ in sources)
        with self._lock:
            cur = self._conn.execute(
                f"DELETE FROM market_bars WHERE symbol = ? AND timeframe = ? AND source IN ({placeholders})",
                [sym, tf, *sources],
            )
            self._conn.commit()
            return cur.rowcount

    def list_market_bars_latest_source(self, symbol: str, timeframe: str = "1h") -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT source FROM market_bars
                WHERE symbol = ? AND timeframe = ?
                ORDER BY timestamp DESC
                LIMIT 1
                """,
                (symbol.upper(), timeframe.lower()),
            ).fetchone()
            return str(row["source"]) if row else None

    # --- Instruments & Categorized Watchlists ---

    def upsert_instrument(
        self,
        symbol: str,
        name: str,
        asset_class: str,
        exchange: str = "",
        contract_multiplier: float = 1.0,
        spread_bps: float = 2.5,
        base_price: float = 100.0,
        annual_vol: float = 0.25,
        pair_benchmark: Optional[str] = None,
        source: str = "custom",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        sym = symbol.upper()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO instruments (
                    symbol, name, asset_class, exchange, contract_multiplier,
                    spread_bps, base_price, annual_vol, pair_benchmark, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    name = excluded.name,
                    asset_class = excluded.asset_class,
                    exchange = excluded.exchange,
                    contract_multiplier = excluded.contract_multiplier,
                    spread_bps = excluded.spread_bps,
                    base_price = excluded.base_price,
                    annual_vol = excluded.annual_vol,
                    pair_benchmark = excluded.pair_benchmark,
                    source = excluded.source
                """,
                (
                    sym,
                    name,
                    asset_class,
                    exchange,
                    contract_multiplier,
                    spread_bps,
                    base_price,
                    annual_vol,
                    pair_benchmark,
                    source,
                    now,
                ),
            )
            self._conn.commit()
        return {
            "symbol": sym,
            "name": name,
            "asset_class": asset_class,
            "exchange": exchange,
            "contract_multiplier": contract_multiplier,
            "spread_bps": spread_bps,
            "base_price": base_price,
            "annual_vol": annual_vol,
            "pair_benchmark": pair_benchmark,
            "source": source,
            "created_at": now,
        }

    def list_instruments(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM instruments ORDER BY symbol ASC").fetchall()
            return [dict(r) for r in rows]

    def delete_instrument(self, symbol: str) -> bool:
        sym = symbol.upper()
        with self._lock:
            self._conn.execute("DELETE FROM watchlist_symbols WHERE symbol = ?", (sym,))
            cur = self._conn.execute("DELETE FROM instruments WHERE symbol = ?", (sym,))
            self._conn.commit()
            return cur.rowcount > 0

    def upsert_watchlist(
        self,
        watchlist_id: str,
        name: str,
        category: str = "custom",
        description: str = "",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        cat = category.lower()
        if cat not in {"custom", "paper", "live"}:
            cat = "custom"
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO watchlists (watchlist_id, name, category, description, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(watchlist_id) DO UPDATE SET
                    name = excluded.name,
                    category = excluded.category,
                    description = excluded.description
                """,
                (watchlist_id, name, cat, description, now),
            )
            self._conn.commit()
        return self.get_watchlist(watchlist_id) or {
            "watchlist_id": watchlist_id,
            "name": name,
            "category": cat,
            "description": description,
            "symbols": [],
            "created_at": now,
        }

    def get_watchlist(self, watchlist_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM watchlists WHERE watchlist_id = ?",
                (watchlist_id,),
            ).fetchone()
            if not row:
                return None
            syms = [
                r["symbol"]
                for r in self._conn.execute(
                    "SELECT symbol FROM watchlist_symbols WHERE watchlist_id = ? ORDER BY added_at ASC",
                    (watchlist_id,),
                ).fetchall()
            ]
            d = dict(row)
            d["symbols"] = syms
            return d

    def list_watchlists(self, category: Optional[str] = None) -> list[dict[str, Any]]:
        with self._lock:
            if category:
                rows = self._conn.execute(
                    "SELECT * FROM watchlists WHERE category = ? ORDER BY created_at ASC",
                    (category.lower(),),
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM watchlists ORDER BY created_at ASC").fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                syms = [
                    sr["symbol"]
                    for sr in self._conn.execute(
                        "SELECT symbol FROM watchlist_symbols WHERE watchlist_id = ? ORDER BY added_at ASC",
                        (r["watchlist_id"],),
                    ).fetchall()
                ]
                d = dict(r)
                d["symbols"] = syms
                out.append(d)
            return out

    def delete_watchlist(self, watchlist_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM watchlists WHERE watchlist_id = ?", (watchlist_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def add_watchlist_symbol(self, watchlist_id: str, symbol: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO watchlist_symbols (watchlist_id, symbol, added_at)
                VALUES (?, ?, ?)
                """,
                (watchlist_id, symbol.upper(), utc_now_iso()),
            )
            self._conn.commit()

    def remove_watchlist_symbol(self, watchlist_id: str, symbol: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM watchlist_symbols WHERE watchlist_id = ? AND symbol = ?",
                (watchlist_id, symbol.upper()),
            )
            self._conn.commit()
            return cur.rowcount > 0

    # --- Custom Strategies & Revisions ---

    def save_custom_strategy(
        self,
        strategy_id: str,
        name: str,
        category: str,
        description: str,
        timeframe: str,
        supported_assets: list[str],
        enabled: bool,
        version: int,
        rules: dict[str, Any],
        params: dict[str, Any],
        source: str = "manual",
        note: str = "",
        record_revision: bool = True,
    ) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO custom_strategies (
                    strategy_id, name, category, description, timeframe,
                    supported_assets_json, enabled, version, rules_json, params_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(strategy_id) DO UPDATE SET
                    name = excluded.name,
                    category = excluded.category,
                    description = excluded.description,
                    timeframe = excluded.timeframe,
                    supported_assets_json = excluded.supported_assets_json,
                    enabled = excluded.enabled,
                    version = excluded.version,
                    rules_json = excluded.rules_json,
                    params_json = excluded.params_json,
                    updated_at = excluded.updated_at
                """,
                (
                    strategy_id,
                    name,
                    category,
                    description,
                    timeframe,
                    json.dumps(supported_assets),
                    1 if enabled else 0,
                    version,
                    json.dumps(rules),
                    json.dumps(params),
                    now,
                    now,
                ),
            )
            if record_revision:
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO custom_strategy_revisions (
                        strategy_id, version, rules_json, params_json, source, note, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (strategy_id, version, json.dumps(rules), json.dumps(params), source, note, now),
                )
            self._conn.commit()

    def _row_to_custom_strategy(self, r: sqlite3.Row) -> dict[str, Any]:
        return {
            "strategy_id": r["strategy_id"],
            "name": r["name"],
            "category": r["category"],
            "description": r["description"],
            "timeframe": r["timeframe"],
            "supported_assets": json.loads(r["supported_assets_json"]),
            "enabled": bool(r["enabled"]),
            "version": r["version"],
            "rules": json.loads(r["rules_json"]),
            "params": json.loads(r["params_json"]),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def list_custom_strategies(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM custom_strategies ORDER BY created_at ASC"
            ).fetchall()
            return [self._row_to_custom_strategy(r) for r in rows]

    def get_custom_strategy(self, strategy_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM custom_strategies WHERE strategy_id = ?",
                (strategy_id,),
            ).fetchone()
            return self._row_to_custom_strategy(row) if row else None

    def delete_custom_strategy(self, strategy_id: str) -> bool:
        with self._lock:
            self._conn.execute("DELETE FROM custom_strategy_revisions WHERE strategy_id = ?", (strategy_id,))
            cur = self._conn.execute("DELETE FROM custom_strategies WHERE strategy_id = ?", (strategy_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def list_custom_strategy_revisions(self, strategy_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM custom_strategy_revisions WHERE strategy_id = ? ORDER BY version DESC",
                (strategy_id,),
            ).fetchall()
            return [
                {
                    "strategy_id": r["strategy_id"],
                    "version": r["version"],
                    "rules": json.loads(r["rules_json"]),
                    "params": json.loads(r["params_json"]),
                    "source": r["source"],
                    "note": r["note"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    def get_custom_strategy_revision(self, strategy_id: str, version: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM custom_strategy_revisions WHERE strategy_id = ? AND version = ?",
                (strategy_id, version),
            ).fetchone()
            if not row:
                return None
            return {
                "strategy_id": row["strategy_id"],
                "version": row["version"],
                "rules": json.loads(row["rules_json"]),
                "params": json.loads(row["params_json"]),
                "source": row["source"],
                "note": row["note"],
                "created_at": row["created_at"],
            }

    # --- Backtest Runs ---

    def save_backtest_run(
        self,
        run_id: str,
        strategy_id: str,
        symbol: str,
        timeframe: str,
        status: str,
        progress_pct: float,
        config: dict[str, Any],
        result: Optional[dict[str, Any]] = None,
        created_at: Optional[str] = None,
        completed_at: Optional[str] = None,
    ) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO backtest_runs (
                    run_id, strategy_id, symbol, timeframe, status, progress_pct,
                    config_json, result_json, created_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    status = excluded.status,
                    progress_pct = excluded.progress_pct,
                    result_json = excluded.result_json,
                    completed_at = excluded.completed_at
                """,
                (
                    run_id,
                    strategy_id,
                    symbol.upper(),
                    timeframe.lower(),
                    status,
                    float(progress_pct),
                    json.dumps(config),
                    json.dumps(result) if result is not None else None,
                    created_at or now,
                    completed_at,
                ),
            )
            self._conn.commit()

    def get_backtest_run(self, run_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM backtest_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if not row:
                return None
            return {
                "run_id": row["run_id"],
                "strategy_id": row["strategy_id"],
                "symbol": row["symbol"],
                "timeframe": row["timeframe"],
                "status": row["status"],
                "progress_pct": row["progress_pct"],
                "config": json.loads(row["config_json"]),
                "result": json.loads(row["result_json"]) if row["result_json"] else None,
                "created_at": row["created_at"],
                "completed_at": row["completed_at"],
            }

    def list_backtest_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM backtest_runs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                res = json.loads(row["result_json"]) if row["result_json"] else None
                summary = None
                if isinstance(res, dict):
                    summary = res.get("metrics")
                out.append(
                    {
                        "run_id": row["run_id"],
                        "strategy_id": row["strategy_id"],
                        "symbol": row["symbol"],
                        "timeframe": row["timeframe"],
                        "status": row["status"],
                        "progress_pct": row["progress_pct"],
                        "config": json.loads(row["config_json"]),
                        "metrics": summary,
                        "created_at": row["created_at"],
                        "completed_at": row["completed_at"],
                    }
                )
            return out



    # --- Persistent All-Time Trade Journal & Session Reviews ---

    def save_trade_journal_entry(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO trade_journal (
                    trade_id, session_id, broker, mode, symbol, asset_class, strategy_id,
                    side, qty, entry_price, exit_price, gross_pnl, commission, net_pnl,
                    return_pct, r_multiple, hold_seconds, entry_reason, exit_reason,
                    regime, opened_at, closed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry["trade_id"],
                    entry.get("session_id", "default"),
                    entry.get("broker", "paper"),
                    entry.get("mode", "paper"),
                    str(entry["symbol"]).upper(),
                    str(getattr(entry.get("asset_class", "equity"), "value", entry.get("asset_class", "equity"))).lower(),
                    entry.get("strategy_id") or "manual",
                    str(entry.get("side", "long")),
                    float(entry["qty"]),
                    float(entry["entry_price"]),
                    float(entry["exit_price"]),
                    float(entry["gross_pnl"]),
                    float(entry["commission"]),
                    float(entry["net_pnl"]),
                    float(entry["return_pct"]),
                    float(entry.get("r_multiple", 0.0)),
                    float(entry.get("hold_seconds", 0.0)),
                    entry.get("entry_reason"),
                    entry.get("exit_reason"),
                    entry.get("regime"),
                    entry["opened_at"],
                    entry["closed_at"],
                ),
            )
            self._conn.commit()

    def list_trade_journal(
        self,
        limit: int = 500,
        broker: Optional[str] = None,
        asset_class: Optional[str] = None,
        strategy_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if broker:
            clauses.append("broker = ?")
            params.append(broker.lower())
        if asset_class:
            clauses.append("asset_class = ?")
            params.append(asset_class.lower())
        if strategy_id:
            clauses.append("strategy_id = ?")
            params.append(strategy_id)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM trade_journal {where} ORDER BY closed_at DESC, rowid DESC LIMIT ?",
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def save_session_review(self, review: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO session_reviews (
                    review_id, session_id, broker, mode, created_at, trades_analyzed,
                    lifetime_trades, session_net_pnl, lifetime_net_pnl, win_rate,
                    profit_factor, summary_json, applied, applied_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    review["review_id"],
                    review["session_id"],
                    review.get("broker", "paper"),
                    review.get("mode", "paper"),
                    review["created_at"],
                    int(review.get("trades_analyzed", 0)),
                    int(review.get("lifetime_trades", 0)),
                    float(review.get("session_net_pnl", 0.0)),
                    float(review.get("lifetime_net_pnl", 0.0)),
                    float(review.get("win_rate", 0.0)),
                    float(review.get("profit_factor", 1.0)),
                    json.dumps(review["summary"]),
                    1 if review.get("applied") else 0,
                    review.get("applied_at"),
                ),
            )
            self._conn.commit()

    def _row_to_review(self, r: sqlite3.Row) -> dict[str, Any]:
        return {
            "review_id": r["review_id"],
            "session_id": r["session_id"],
            "broker": r["broker"],
            "mode": r["mode"],
            "created_at": r["created_at"],
            "trades_analyzed": r["trades_analyzed"],
            "lifetime_trades": r["lifetime_trades"],
            "session_net_pnl": r["session_net_pnl"],
            "lifetime_net_pnl": r["lifetime_net_pnl"],
            "win_rate": r["win_rate"],
            "profit_factor": r["profit_factor"],
            "summary": json.loads(r["summary_json"]),
            "applied": bool(r["applied"]),
            "applied_at": r["applied_at"],
        }

    def list_session_reviews(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM session_reviews ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._row_to_review(r) for r in rows]

    def get_session_review(self, review_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM session_reviews WHERE review_id = ?",
                (review_id,),
            ).fetchone()
            return self._row_to_review(row) if row else None

    def mark_session_review_applied(self, review_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE session_reviews SET applied = 1, applied_at = ? WHERE review_id = ?",
                (utc_now_iso(), review_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def clear_paper_trading_records(self) -> None:
        """Reset active paper orders/fills/positions/equity curve while keeping trade_journal & session_reviews."""
        with self._lock:
            self._conn.execute("DELETE FROM orders WHERE broker = 'paper'")
            self._conn.execute("DELETE FROM fills WHERE broker = 'paper'")
            self._conn.execute("DELETE FROM positions WHERE broker = 'paper'")
            self._conn.execute("DELETE FROM equity_curve WHERE broker = 'paper'")
            self._conn.commit()
