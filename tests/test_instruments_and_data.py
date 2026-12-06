"""Tests for dynamic broker instrument lookup, categorized watchlists, timeframes, data vault/download, and AI harness diagnostics."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_instrument_lookup_add_and_delete(client: TestClient):
    res = client.get("/api/instruments/lookup?query=TSLA&broker=auto")
    assert res.status_code == 200
    items = res.json()
    assert any(i["symbol"] == "TSLA" for i in items)

    add_res = client.post(
        "/api/instruments",
        json={
            "symbol": "TSLA",
            "name": "Tesla Inc.",
            "asset_class": "equity",
            "exchange": "NASDAQ",
            "base_price": 365.0,
            "annual_vol": 0.55,
            "fetch_real": False,
        },
    )
    assert add_res.status_code == 200
    assert add_res.json()["quote"]["symbol"] == "TSLA"

    quotes = client.get("/api/market/quotes").json()
    assert any(q["symbol"] == "TSLA" for q in quotes)

    insts = client.get("/api/instruments").json()
    assert any(i["symbol"] == "TSLA" for i in insts)

    del_res = client.delete("/api/instruments/TSLA")
    assert del_res.status_code == 200
    assert not any(q["symbol"] == "TSLA" for q in del_res.json()["quotes"])


def test_categorized_watchlists_and_engine_step(client: TestClient):
    wls = client.get("/api/watchlists").json()
    cats = {w["category"] for w in wls}
    assert {"paper", "live", "custom"}.issubset(cats)

    created = client.post(
        "/api/watchlists",
        json={
            "name": "Intraday Scalps",
            "category": "custom",
            "description": "Custom scalp basket",
            "symbols": ["SPY", "BTC-USD"],
        },
    )
    assert created.status_code == 200
    wl = created.json()
    wl_id = wl["watchlist_id"]
    assert set(wl["symbols"]) == {"SPY", "BTC-USD"}

    added = client.post(f"/api/watchlists/{wl_id}/symbols", json={"symbol": "AMD"})
    assert added.status_code == 200
    assert "AMD" in added.json()["symbols"]

    removed = client.delete(f"/api/watchlists/{wl_id}/symbols/AMD")
    assert removed.status_code == 200
    assert "AMD" not in removed.json()["symbols"]

    # Engine autonomous step runs cleanly using active paper watchlist symbols
    assert client.post("/api/engine/start").status_code == 200
    step = client.post("/api/engine/step")
    assert step.status_code == 200

    deleted = client.delete(f"/api/watchlists/{wl_id}")
    assert deleted.status_code == 200


def test_timeframes_data_vault_import_and_download(client: TestClient):
    for tf in ("1m", "5m", "15m", "1h", "4h", "1d"):
        r = client.get(f"/api/market/bars/SPY?limit=40&timeframe={tf}")
        assert r.status_code == 200
        assert len(r.json()) > 0

    fetched = client.post(
        "/api/data/fetch",
        json={"symbol": "SPY", "timeframe": "1h", "limit": 120, "source": "recorded"},
    )
    assert fetched.status_code == 200
    assert fetched.json()["bar_count"] >= 50

    csv_payload = (
        "timestamp,open,high,low,close,volume\n"
        "2026-01-01T00:00:00+00:00,100.0,101.5,99.5,101.0,15000\n"
        "2026-01-01T00:15:00+00:00,101.0,102.0,100.2,101.8,18000\n"
        "2026-01-01T00:30:00+00:00,101.8,103.0,101.5,102.6,21000\n"
    )
    imp = client.post(
        "/api/data/import",
        json={"symbol": "CUSTOMCSV", "timeframe": "15m", "csv_text": csv_payload},
    )
    assert imp.status_code == 200
    assert imp.json()["imported"] == 3

    datasets = client.get("/api/data/datasets").json()
    assert any(d["symbol"] == "CUSTOMCSV" and d["timeframe"] == "15m" for d in datasets)

    dl_csv = client.get("/api/data/download/SPY?timeframe=1h&format=csv&limit=60")
    assert dl_csv.status_code == 200
    assert "text/csv" in dl_csv.headers["content-type"]
    assert "attachment" in dl_csv.headers["content-disposition"]
    assert dl_csv.text.startswith("symbol,timestamp,open,high,low,close,volume")

    dl_json = client.get("/api/data/download/SPY?timeframe=1h&format=json&limit=60")
    assert dl_json.status_code == 200
    assert len(dl_json.json()) >= 50


def test_ai_harness_diagnostic_tests(client: TestClient):
    single = client.post("/api/ai/harnesses/openrouter/test", json={"live_prompt": False})
    assert single.status_code == 200
    body = single.json()
    assert body["harness_id"] == "openrouter"
    assert "ok" in body and "latency_ms" in body and "detail" in body

    all_res = client.post("/api/ai/harnesses/test-all", json={"live_prompt": False})
    assert all_res.status_code == 200
    items = all_res.json()
    assert len(items) == 7
    for item in items:
        assert "harness_id" in item
        assert "ok" in item
        assert "latency_ms" in item
