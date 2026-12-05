"""Tests for News & Sentiment Engine scoring, negation, symbol extraction, and time decay."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from meridian.db import Database
from meridian.sentiment.engine import SentimentEngine, extract_symbols, score_text


def test_lexicon_and_negation_scoring():
    bull_score, bull_label, _ = score_text("Nvidia beats earnings guidance on strong AI revenue surge")
    assert bull_score > 0.4
    assert bull_label == "bullish"

    neg_score, neg_label, _ = score_text("Nvidia fails to beat expectations and warns of weak demand")
    assert neg_score < -0.3
    assert neg_label == "bearish"


def test_symbol_extraction():
    syms = extract_symbols("Bitcoin ETF inflows lift BTC while S&P 500 and NVDA rally")
    assert "BTC-USD" in syms
    assert "SPY" in syms
    assert "NVDA" in syms


def test_time_decay_aggregation(tmp_path: Path):
    db = Database(tmp_path / "sent.db")
    try:
        eng = SentimentEngine(db=db, half_life_hours=4.0)
        now = datetime.now(timezone.utc)
        # Old very bearish article (24h ago) vs fresh bullish article (5m ago)
        eng.ingest_item(
            headline="AAPL faces crash warning and weak sales slump",
            symbols=["AAPL"],
            published_at=(now - timedelta(hours=24)).isoformat(),
        )
        eng.ingest_item(
            headline="AAPL surges on record iPhone upgrade cycle and strong beat",
            symbols=["AAPL"],
            published_at=(now - timedelta(minutes=5)).isoformat(),
        )
        agg = eng.get_symbol_sentiment("AAPL", now=now)
        assert agg > 0.0  # Fresh bullish news dominates decayed old bearish news
    finally:
        db.close()
