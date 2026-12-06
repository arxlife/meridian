"""Tests for declarative custom strategy builder, revisions/rollback, AI assistance, and backtesting engine."""

from __future__ import annotations

import time
from fastapi.testclient import TestClient


SAMPLE_RULES = {
    "entry_long_logic": "all",
    "entry_long": [
        {"left": {"indicator": "ema", "period": 9}, "op": ">", "right": {"indicator": "ema", "period": 21}},
        {"left": {"indicator": "rsi", "period": 14}, "op": "<", "right": {"indicator": "const", "value": 65}},
    ],
    "entry_short_logic": "all",
    "entry_short": [
        {"left": {"indicator": "ema", "period": 9}, "op": "<", "right": {"indicator": "ema", "period": 21}},
        {"left": {"indicator": "rsi", "period": 14}, "op": ">", "right": {"indicator": "const", "value": 35}},
    ],
}


def test_custom_strategy_builder_validation_revisions_and_rollback(client: TestClient):
    # Invalid indicator rejected cleanly with HTTP 400
    bad = client.post(
        "/api/strategies/custom",
        json={
            "name": "Bad Eval",
            "rules": {
                "entry_long": [{"left": {"indicator": "__import__"}, "op": ">", "right": {"indicator": "const", "value": 1}}],
                "entry_short": [],
            },
        },
    )
    assert bad.status_code == 400

    # Create valid custom strategy
    created = client.post(
        "/api/strategies/custom",
        json={
            "name": "EMA RSI Custom",
            "category": "Scalping",
            "timeframe": "15m",
            "description": "Custom EMA + RSI rule set",
            "params": {"atr_period": 14, "atr_sl_mult": 1.5, "atr_tp_mult": 2.5},
            "rules": SAMPLE_RULES,
            "note": "Initial v1",
        },
    )
    assert created.status_code == 200
    s = created.json()
    sid = s["strategy_id"]
    assert s["is_custom"] is True
    assert s["version"] == 1

    # Revise to v2
    revised = client.put(
        f"/api/strategies/custom/{sid}",
        json={
            "params": {"atr_period": 14, "atr_sl_mult": 1.2, "atr_tp_mult": 3.0},
            "note": "Tightened SL and extended TP",
        },
    )
    assert revised.status_code == 200
    assert revised.json()["version"] == 2
    assert revised.json()["params"]["atr_sl_mult"] == 1.2

    versions = client.get(f"/api/strategies/{sid}/versions").json()
    assert len(versions) >= 2

    # Rollback to v1
    rb = client.post(f"/api/strategies/{sid}/rollback", json={"version": 1})
    assert rb.status_code == 200
    assert rb.json()["params"]["atr_sl_mult"] == 1.5

    # Delete custom strategy
    deleted = client.delete(f"/api/strategies/custom/{sid}")
    assert deleted.status_code == 200
    assert not any(st["strategy_id"] == sid for st in client.get("/api/strategies").json())


def test_ai_strategy_assist_draft_and_revise(client: TestClient):
    res = client.post(
        "/api/strategies/ai-assist",
        json={"prompt": "Build a 15m VWAP + RSI scalping strategy with tight stops."},
    )
    assert res.status_code == 200
    data = res.json()
    draft = data["draft"]
    assert draft["rules"]["entry_long"]
    assert draft["rules"]["entry_short"]

    created = client.post(
        "/api/strategies/custom",
        json={
            "name": draft["name"],
            "category": draft["category"],
            "timeframe": draft["timeframe"],
            "description": draft["description"],
            "params": draft["params"],
            "rules": draft["rules"],
            "source": f"ai:{data['harness_id']}",
            "note": draft["rationale"],
        },
    )
    assert created.status_code == 200
    sid = created.json()["strategy_id"]

    rev_assist = client.post(
        "/api/strategies/ai-assist",
        json={"prompt": "Tighten stop loss and add trend filter to cut drawdown.", "strategy_id": sid},
    )
    assert rev_assist.status_code == 200
    assert rev_assist.json()["draft"]["rules"]["entry_long"]


def test_backtest_sync_and_async_execution(client: TestClient):
    # Create a custom strategy to verify both built-in and custom backtests
    custom = client.post(
        "/api/strategies/custom",
        json={
            "name": "Backtest Rule Strat",
            "timeframe": "1h",
            "rules": SAMPLE_RULES,
            "params": {"atr_period": 14, "atr_sl_mult": 1.6, "atr_tp_mult": 2.8},
        },
    ).json()
    custom_id = custom["strategy_id"]

    for sid in ("momentum_breakout", custom_id):
        sync_res = client.post(
            "/api/backtest/run?sync=true",
            json={
                "strategy_id": sid,
                "symbol": "SPY",
                "timeframe": "1h",
                "data_source": "auto",
                "initial_capital": 50000,
                "limit_bars": 220,
            },
        )
        assert sync_res.status_code == 200
        body = sync_res.json()
        assert body["status"] == "completed"
        assert "total_return_pct" in body["metrics"]
        assert "buy_and_hold_return_pct" in body["metrics"]
        assert len(body["equity_curve"]) >= 100
        assert len(body["bars"]) >= 100

    # Asynchronous job tracking + SQLite history
    async_res = client.post(
        "/api/backtest/run?sync=false",
        json={
            "strategy_id": "mean_reversion_zscore",
            "symbol": "BTC-USD",
            "timeframe": "1h",
            "initial_capital": 100000,
            "limit_bars": 240,
        },
    )
    assert async_res.status_code == 200
    run_id = async_res.json()["run_id"]

    job_state = None
    for _ in range(50):
        poll = client.get(f"/api/backtest/jobs/{run_id}").json()
        if poll["status"] in ("completed", "failed"):
            job_state = poll
            break
        time.sleep(0.05)

    assert job_state is not None
    assert job_state["status"] == "completed"
    assert job_state["progress_pct"] == 100.0
    assert job_state["result"]["run_id"] == run_id

    runs = client.get("/api/backtest/runs").json()
    assert any(r["run_id"] == run_id for r in runs)

    fetched_run = client.get(f"/api/backtest/runs/{run_id}").json()
    assert fetched_run["result"]["metrics"]["initial_capital"] == 100000.0
