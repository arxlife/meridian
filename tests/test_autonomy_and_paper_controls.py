"""Tests for paper account balance/reset, broker/mode overview, trade desks, persistent journal, reviews, and autonomy safeguards."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from meridian.config import Settings
from meridian.models import AssetClass, OrderSide, Position
from meridian.risk.manager import RiskManager


def test_paper_balance_adjustments_and_validation(client: TestClient):
    # Set exact cash balance -> equity updates & drawdown rebases to 0%
    r_set = client.post("/api/paper/balance", json={"amount": 120_000.0, "mode": "set"})
    assert r_set.status_code == 200
    acct_set = r_set.json()["account"]
    assert acct_set["cash"] == 120_000.0
    assert acct_set["equity"] == 120_000.0
    assert acct_set["drawdown_pct"] == 0.0

    # Deposit cash
    r_dep = client.post("/api/paper/balance", json={"amount": 15_000.0, "mode": "deposit"})
    assert r_dep.status_code == 200
    acct_dep = r_dep.json()["account"]
    assert acct_dep["cash"] == 135_000.0
    assert acct_dep["equity"] == 135_000.0
    assert acct_dep["drawdown_pct"] == 0.0

    # Withdraw cash
    r_wd = client.post("/api/paper/balance", json={"amount": 10_000.0, "mode": "withdraw"})
    assert r_wd.status_code == 200
    acct_wd = r_wd.json()["account"]
    assert acct_wd["cash"] == 125_000.0
    assert acct_wd["equity"] == 125_000.0
    assert acct_wd["drawdown_pct"] == 0.0

    # Reject negative amount (422 schema), over-withdrawal (400), and invalid mode (400)
    assert client.post("/api/paper/balance", json={"amount": -100.0, "mode": "set"}).status_code == 422
    assert client.post("/api/paper/balance", json={"amount": 999_999.0, "mode": "withdraw"}).status_code == 400
    assert client.post("/api/paper/balance", json={"amount": 500.0, "mode": "invalid"}).status_code == 400


def test_paper_reset_clears_trading_state_preserves_all_time_learning(client: TestClient):
    # Execute a round-trip buy + close sell so trade_journal captures an all-time record
    buy_res = client.post("/api/orders", json={"symbol": "NVDA", "side": "buy", "qty": 4})
    assert buy_res.status_code == 200
    assert buy_res.json()["status"] == "filled"

    assert client.post("/api/engine/step").status_code == 200

    sell_res = client.post("/api/orders", json={"symbol": "NVDA", "side": "sell", "qty": 4})
    assert sell_res.status_code == 200
    assert sell_res.json()["status"] == "filled"

    port = client.get("/api/portfolio").json()
    assert port["positions"] == []

    jrnl = client.get("/api/autonomy/journal").json()
    assert len(jrnl["trades"]) == 1
    assert jrnl["trades"][0]["symbol"] == "NVDA"
    assert jrnl["trades"][0]["asset_class"] == "equity"

    rev_res = client.post("/api/autonomy/review", json={"use_ai": False})
    assert rev_res.status_code == 200
    assert rev_res.json()["lifetime_trades"] == 1
    assert len(client.get("/api/autonomy/reviews").json()) == 1

    # Reset paper account with custom capital -> clears paper blotter/fills/positions but keeps all-time journal & reviews
    rst = client.post("/api/paper/reset", json={"initial_capital": 75_000.0, "clear_history": True})
    assert rst.status_code == 200
    rst_data = rst.json()
    assert rst_data["account"]["cash"] == 75_000.0
    assert rst_data["account"]["equity"] == 75_000.0
    assert rst_data["account"]["drawdown_pct"] == 0.0
    assert rst_data["positions"] == []
    assert rst_data["orders"] == []
    assert rst_data["fills"] == []

    jrnl_after = client.get("/api/autonomy/journal").json()
    revs_after = client.get("/api/autonomy/reviews").json()
    assert len(jrnl_after["trades"]) == 1
    assert len(revs_after) == 1


def test_overview_accounts_and_mode_switching(client: TestClient):
    ov = client.get("/api/overview/accounts")
    assert ov.status_code == 200
    ov_data = ov.json()
    assert ov_data["trading_mode"] == "paper"
    assert ov_data["active_broker"] == "paper"
    paper_entry = next((b for b in ov_data["brokers"] if b["adapter_id"] == "paper"), None)
    assert paper_entry is not None
    assert paper_entry["account"]["equity"] == 100_000.0

    # Reject live mode when no live broker is configured & reject invalid modes
    assert client.post("/api/mode", json={"mode": "live"}).status_code == 400
    assert client.post("/api/mode", json={"mode": "sandbox"}).status_code == 400

    # Valid switch to paper mode returns updated snapshot
    ok = client.post("/api/mode", json={"mode": "paper", "broker": "paper"})
    assert ok.status_code == 200
    assert ok.json()["status"]["trading_mode"] == "paper"
    assert ok.json()["status"]["active_broker"] == "paper"


def test_desks_summary_filtering_by_asset_class_and_strategy(client: TestClient):
    for ac in ("equity", "options", "futures", "crypto", "forex"):
        res = client.get(f"/api/desks/summary?asset_class={ac}")
        assert res.status_code == 200
        data = res.json()
        assert data["asset_class"] == ac
        assert len(data["strategies"]) >= 1
        for s in data["strategies"]:
            assert ac in [str(a).lower() for a in s["supported_assets"]]
        allowed_quote_ac = {"equity", "options"} if ac == "options" else {ac}
        for q in data["quotes"]:
            assert q["asset_class"] in allowed_quote_ac

    # Seed two trades on different strategies & filter dynamically by strategy_id
    engine = client.app.state.engine  # type: ignore[attr-defined]
    now = datetime.now(timezone.utc).isoformat()
    engine.db.save_trade_journal_entry(
        {
            "trade_id": "tr-eq-mom",
            "session_id": engine.session_id,
            "broker": "paper",
            "mode": "paper",
            "symbol": "SPY",
            "asset_class": "equity",
            "strategy_id": "momentum_breakout",
            "side": "long",
            "qty": 5.0,
            "entry_price": 500.0,
            "exit_price": 510.0,
            "gross_pnl": 50.0,
            "commission": 2.0,
            "net_pnl": 48.0,
            "return_pct": 0.019,
            "r_multiple": 1.2,
            "hold_seconds": 120.0,
            "exit_reason": "risk:take_profit",
            "regime": "trending",
            "opened_at": now,
            "closed_at": now,
        }
    )
    engine.db.save_trade_journal_entry(
        {
            "trade_id": "tr-eq-rev",
            "session_id": engine.session_id,
            "broker": "paper",
            "mode": "paper",
            "symbol": "NVDA",
            "asset_class": "equity",
            "strategy_id": "mean_reversion_zscore",
            "side": "long",
            "qty": 5.0,
            "entry_price": 120.0,
            "exit_price": 118.0,
            "gross_pnl": -10.0,
            "commission": 1.0,
            "net_pnl": -11.0,
            "return_pct": -0.018,
            "r_multiple": -0.5,
            "hold_seconds": 90.0,
            "exit_reason": "risk:stop_loss",
            "regime": "choppy",
            "opened_at": now,
            "closed_at": now,
        }
    )

    filtered = client.get("/api/desks/summary?asset_class=equity&strategy_id=momentum_breakout")
    assert filtered.status_code == 200
    f_data = filtered.json()
    assert f_data["strategy_id"] == "momentum_breakout"
    assert len(f_data["trades"]) == 1
    assert f_data["trades"][0]["trade_id"] == "tr-eq-mom"
    assert f_data["attribution"]["overall"]["net_pnl"] == 48.0


def test_cross_session_review_and_apply_recommendations(client: TestClient):
    engine = client.app.state.engine  # type: ignore[attr-defined]
    now = datetime.now(timezone.utc).isoformat()

    # Session 1 prior losses (whipsaw signal_flip churn)
    for i in range(3):
        engine.db.save_trade_journal_entry(
            {
                "trade_id": f"tr-prior-{i}",
                "session_id": "sess-prior-1",
                "broker": "paper",
                "mode": "paper",
                "symbol": "BTC-USD",
                "asset_class": "crypto",
                "strategy_id": "momentum_breakout",
                "side": "long",
                "qty": 0.2,
                "entry_price": 95_000.0,
                "exit_price": 92_500.0,
                "gross_pnl": -500.0,
                "commission": 15.0,
                "net_pnl": -515.0,
                "return_pct": -0.027,
                "r_multiple": -1.1,
                "hold_seconds": 30.0,
                "exit_reason": "signal_flip:mean_reversion_zscore",
                "regime": "choppy",
                "opened_at": now,
                "closed_at": now,
            }
        )

    rev1_res = client.post("/api/autonomy/review", json={"use_ai": False})
    assert rev1_res.status_code == 200

    # Session 2 stop-loss exits in current session
    for i in range(3):
        engine.db.save_trade_journal_entry(
            {
                "trade_id": f"tr-curr-{i}",
                "session_id": engine.session_id,
                "broker": "paper",
                "mode": "paper",
                "symbol": "SPY",
                "asset_class": "equity",
                "strategy_id": "momentum_breakout",
                "side": "long",
                "qty": 10.0,
                "entry_price": 590.0,
                "exit_price": 570.0,
                "gross_pnl": -200.0,
                "commission": 3.0,
                "net_pnl": -203.0,
                "return_pct": -0.034,
                "r_multiple": -1.0,
                "hold_seconds": 45.0,
                "exit_reason": "risk:stop_loss",
                "regime": "choppy",
                "opened_at": now,
                "closed_at": now,
            }
        )

    rev2_res = client.post("/api/autonomy/review", json={"use_ai": False})
    assert rev2_res.status_code == 200
    rev2 = rev2_res.json()
    assert rev2["lifetime_trades"] == 6
    assert rev2["trades_analyzed"] == 3
    summary = rev2["summary"]
    assert len(summary["what_went_well"]) >= 1
    assert len(summary["what_went_wrong"]) >= 2
    assert "6 closed trades" in summary["prior_sessions_context"]
    assert "1 prior recorded review" in summary["prior_sessions_context"]
    assert len(summary["changes_for_next_time"]) >= 2
    assert len(summary["recommended_actions"]) >= 3

    # Apply recommended improvements in 1 click
    cfg_before = client.get("/api/autonomy/config").json()["config"]
    apply_res = client.post(f"/api/autonomy/reviews/{rev2['review_id']}/apply")
    assert apply_res.status_code == 200
    applied_body = apply_res.json()
    assert applied_body["review"]["applied"] is True
    assert len(applied_body["applied_changes"]) >= 3

    cfg_after = client.get("/api/autonomy/config").json()["config"]
    assert cfg_after["min_hold_ticks"] > cfg_before["min_hold_ticks"]
    assert cfg_after["min_confidence"] > cfg_before["min_confidence"]
    assert cfg_after["cooldown_ticks"] > cfg_before["cooldown_ticks"]

    strats = client.get("/api/strategies").json()
    mom = next(s for s in strats if s["strategy_id"] == "momentum_breakout")
    assert mom["enabled"] is False


def test_autonomous_safeguards_sizing_trailing_and_cooldown(client: TestClient):
    # 1. Trailing stop-loss must NOT tighten before +0.5R favorable movement
    rm = RiskManager(Settings(atr_sl_mult=2.0, breakeven_trigger_r=1.0, trailing_atr_mult=1.5))
    now = datetime.now(timezone.utc).isoformat()
    pos = Position(
        symbol="SPY",
        asset_class=AssetClass.EQUITY,
        qty=10,
        side="long",
        avg_entry_price=100.0,
        market_price=100.0,
        stop_loss=92.0,
        take_profit=120.0,
        initial_risk_per_unit=8.0,
        high_water_mark=100.0,
        low_water_mark=100.0,
        opened_at=now,
        updated_at=now,
    )
    # +0.125R move and +0.5625R move (below delayed +0.85R threshold) keep initial SL untouched at 92.0
    u_early = rm.update_trailing_levels(pos, current_price=101.0, current_atr=1.0)
    assert u_early.trigger is None
    assert u_early.stop_loss == 92.0

    pos.high_water_mark = u_early.high_water_mark
    u_mid = rm.update_trailing_levels(pos, current_price=104.5, current_atr=1.0)
    assert u_mid.stop_loss == 92.0

    # +0.90R move (>= 0.85R) activates trailing ratchet
    pos.high_water_mark = u_mid.high_water_mark
    u_prog = rm.update_trailing_levels(pos, current_price=107.2, current_atr=1.0)
    assert u_prog.stop_loss is not None and u_prog.stop_loss > 92.0

    # 2. High-notional whole-contract futures (ES) skipped when equity is too small ($10,000)
    sz_es = rm.size_position(
        equity=10_000.0,
        entry_price=5_800.0,
        atr=30.0,
        side=OrderSide.BUY,
        contract_multiplier=50.0,
        asset_class=AssetClass.FUTURES,
    )
    assert sz_es.notional_cap_qty < 1.0

    engine = client.app.state.engine  # type: ignore[attr-defined]
    for wl in client.get("/api/watchlists?category=paper").json():
        client.delete(f"/api/watchlists/{wl['watchlist_id']}")
    client.post(
        "/api/watchlists",
        json={"watchlist_id": "wl-paper-es-only", "name": "ES Only", "category": "paper", "symbols": ["ES"]},
    )
    assert client.post("/api/paper/balance", json={"amount": 10_000.0, "mode": "set"}).status_code == 200
    assert (
        client.put(
            "/api/autonomy/config",
            json={"min_confidence": 0.40, "consensus_required": False, "regime_filter_enabled": False},
        ).status_code
        == 200
    )
    assert client.post("/api/engine/start").status_code == 200
    asyncio.run(engine.step_once())
    asyncio.run(engine.step_once())
    assert client.get("/api/portfolio").json()["positions"] == []

    # 3. Post-loss cooldown is armed after closing a losing paper trade
    assert client.post("/api/engine/stop").status_code == 200
    assert client.post("/api/paper/balance", json={"amount": 100_000.0, "mode": "set"}).status_code == 200
    assert client.post("/api/orders", json={"symbol": "SPY", "side": "buy", "qty": 10}).status_code == 200
    # Immediate close pays spread/commission -> net_pnl < 0 triggers symbol cooldown
    assert client.post("/api/orders", json={"symbol": "SPY", "side": "sell", "qty": 10}).status_code == 200

    auto_st = client.get("/api/autonomy/config").json()
    assert auto_st["cooldowns"].get("SPY", 0) > 0
