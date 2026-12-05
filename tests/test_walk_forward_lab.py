"""Tests for zero-leakage Walk-Forward OOS Lab, promotion, and rollback."""

from __future__ import annotations

from pathlib import Path

from meridian.db import Database
from meridian.lab.walk_forward import WalkForwardLab
from meridian.market_data import MarketDataHub
from meridian.strategies.implementations import StrategyRegistry


def test_walk_forward_embargo_and_promotion_rollback(tmp_path: Path):
    db = Database(tmp_path / "wf.db")
    try:
        reg = StrategyRegistry(db=db)
        lab = WalkForwardLab(registry=reg, db=db)
        hub = MarketDataHub(initial_bars=340, seed=42)
        bars = hub.get_bars("SPY", 340)

        res = lab.run_walk_forward(
            strategy_id="momentum_breakout",
            symbol="SPY",
            bars=bars,
            n_folds=4,
            train_ratio=0.7,
            embargo_bars=3,
            auto_promote=False,
        )

        assert res.n_folds == 4
        assert len(res.folds) == 4
        for fold in res.folds:
            assert fold.train_end_idx + 3 <= fold.test_start_idx
            assert fold.test_end_idx > fold.test_start_idx

        # Promote run -> increments strategy version
        v_before = reg.get("momentum_breakout").version
        promoted = lab.promote_run(res.run_id)
        assert promoted.promoted is True
        v_after = reg.get("momentum_breakout").version
        assert v_after == v_before + 1

        versions = reg.list_versions("momentum_breakout")
        assert len(versions) >= 2

        # Rollback back to v1
        rolled = reg.rollback("momentum_breakout", 1)
        assert rolled.version == v_after + 1
        assert rolled.params == reg.get("momentum_breakout").default_params
    finally:
        db.close()
