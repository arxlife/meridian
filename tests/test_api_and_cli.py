"""End-to-end FastAPI API, WebSocket, headless mode, and meridian-cli tests."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from meridian.api import create_app
from meridian.cli import main as cli_main
from meridian.config import Settings


def test_api_end_to_end_and_websocket(client: TestClient):
    # Health & status
    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"

    st = client.get("/api/status").json()
    assert st["active_broker"] == "paper"
    assert len(st["enabled_strategies"]) == 6

    # Market quotes & bars
    quotes = client.get("/api/market/quotes").json()
    assert len(quotes) >= 13
    bars = client.get("/api/market/bars/SPY?limit=50").json()
    assert len(bars) == 50

    # Risk sizing preview & order placement
    sz = client.post("/api/risk/size-preview", json={"symbol": "SPY", "side": "buy"})
    assert sz.status_code == 200
    assert sz.json()["final_qty"] >= 1

    ord_res = client.post("/api/orders", json={"symbol": "NVDA", "side": "buy", "auto_size": True})
    assert ord_res.status_code == 200
    assert ord_res.json()["status"] == "filled"

    # Engine start, step, kill-switch
    assert client.post("/api/engine/start").json()["autonomous_enabled"] is True
    step = client.post("/api/engine/step")
    assert step.status_code == 200
    assert step.json()["status"]["tick_count"] >= 1

    ks = client.post("/api/engine/kill-switch", json={"active": True, "reason": "Test halt"}).json()
    assert ks["kill_switch_active"] is True
    assert ks["autonomous_enabled"] is False

    # Orders blocked while kill switch active
    blocked = client.post("/api/orders", json={"symbol": "AAPL", "side": "buy", "qty": 2})
    assert blocked.status_code == 400

    client.post("/api/engine/kill-switch", json={"active": False})

    # Options endpoints
    opt = client.post(
        "/api/options/price",
        json={"spot": 100.0, "strike": 100.0, "dte_days": 30.0, "rate": 0.05, "volatility": 0.25, "option_type": "call"},
    )
    assert opt.status_code == 200
    opt_px = opt.json()["price"]

    iv = client.post(
        "/api/options/iv",
        json={"market_price": opt_px, "spot": 100.0, "strike": 100.0, "dte_days": 30.0, "rate": 0.05, "option_type": "call"},
    )
    assert iv.status_code == 200
    assert abs(iv.json()["implied_volatility"] - 0.25) < 1e-4

    chain = client.get("/api/options/chain/SPY")
    assert chain.status_code == 200
    assert len(chain.json()["chain"]) == 9

    # Walk-Forward Lab API
    wf = client.post(
        "/api/lab/run",
        json={"strategy_id": "dual_ema_macd_trend", "symbol": "QQQ", "n_folds": 3, "train_ratio": 0.7, "embargo_bars": 2},
    )
    assert wf.status_code == 200
    assert wf.json()["n_folds"] == 3

    # News ingest & sentiment
    ni = client.post("/api/news/ingest", json={"headline": "Bitcoin rallies strongly on institutional inflows"})
    assert ni.status_code == 200
    assert ni.json()["sentiment_score"] > 0.0

    # WebSocket snapshot & ping/pong
    with client.websocket_connect("/ws") as ws:
        initial = ws.receive_json()
        assert initial["type"] == "snapshot"
        assert "account" in initial
        ws.send_text("ping")
        assert ws.receive_json()["type"] == "pong"


def test_headless_mode_does_not_serve_html(tmp_path: Path):
    cfg = Settings(
        data_dir=str(tmp_path / "headless"),
        db_path=str(tmp_path / "headless" / "h.db"),
        headless=True,
        autonomous=True,
    )
    app = create_app(settings=cfg, autostart_loop=False)
    with TestClient(app) as tc:
        r = tc.get("/")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/json")
        assert r.json()["mode"] == "headless"


def test_meridian_cli_offline_commands(capsys):
    rc1 = cli_main(["greeks", "price", "--spot", "100", "--strike", "100", "--dte", "30", "--rate", "0.05", "--vol", "0.25"])
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert abs(out1["delta"] - 0.537) < 0.01

    rc2 = cli_main(["strategies", "list"])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert len(out2) == 6

    rc3 = cli_main(["lab", "run", "--strategy", "momentum_breakout", "--symbol", "SPY", "--folds", "3", "--local"])
    assert rc3 == 0
    out3 = json.loads(capsys.readouterr().out)
    assert out3["n_folds"] == 3


def test_root_meridian_cli_executable():
    repo_root = Path(__file__).resolve().parents[1]
    res = subprocess.run(
        [str(repo_root / "meridian-cli"), "--help"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == 0
    assert "Meridian Autonomous Trading System CLI" in res.stdout
