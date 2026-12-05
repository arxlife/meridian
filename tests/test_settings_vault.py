"""Tests for encrypted SQLite SettingsVault, masking, hot-reload, and Web UI API endpoints."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import stat
from pathlib import Path

from fastapi.testclient import TestClient

from meridian.api import create_app
from meridian.config import Settings


def test_settings_vault_encryption_masking_and_hot_reload(tmp_path: Path):
    data_dir = tmp_path / "vault_data"
    cfg = Settings(
        data_dir=str(data_dir),
        db_path=str(data_dir / "meridian.db"),
        headless=False,
        autonomous=False,
        webhook_secret="initial-secret",
    )
    app = create_app(settings=cfg, autostart_loop=False)

    with TestClient(app) as tc:
        engine = app.state.engine

        # 1) Initial GET /api/settings returns catalog with masked/unset states
        r0 = tc.get("/api/settings")
        assert r0.status_code == 200
        body0 = r0.json()
        assert body0["vault_encrypted"] is True
        assert any(v["key"] == "APCA_API_SECRET_KEY" for v in body0["variables"])
        assert any(v["key"] == "OPENROUTER_API_KEY" for v in body0["variables"])

        # Key file exists with restricted 0o600 permissions
        key_path = Path(body0["key_file"])
        assert key_path.is_file()
        assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600

        # 2) Save Alpaca, OpenRouter, Risk, and Custom Secret via PUT /api/settings
        r_put = tc.put(
            "/api/settings",
            json={
                "updates": [
                    {"key": "APCA_API_KEY_ID", "value": "PKTEST123456"},
                    {"key": "APCA_API_SECRET_KEY", "value": "alpaca-super-secret-9988"},
                    {"key": "OPENROUTER_API_KEY", "value": "sk-or-v1-secret-4321"},
                    {"key": "MERIDIAN_MAX_OPEN_POSITIONS", "value": "18"},
                    {
                        "key": "CUSTOM_POLYGON_KEY",
                        "value": "poly_live_7766",
                        "is_secret": True,
                        "category": "custom",
                        "description": "Polygon market data key",
                    },
                ]
            },
        )
        assert r_put.status_code == 200
        put_body = r_put.json()
        assert put_body["updated_count"] == 5
        assert put_body["custom_count"] == 1

        # Verify secrets are masked in API responses (never plaintext!)
        vars_by_key = {v["key"]: v for v in put_body["variables"]}
        assert vars_by_key["APCA_API_SECRET_KEY"]["value"] == "••••9988"
        assert vars_by_key["OPENROUTER_API_KEY"]["value"] == "••••4321"
        assert vars_by_key["CUSTOM_POLYGON_KEY"]["value"] == "••••7766"
        assert "alpaca-super-secret-9988" not in json.dumps(put_body)
        assert "sk-or-v1-secret-4321" not in json.dumps(put_body)
        assert "poly_live_7766" not in json.dumps(put_body)

        # Verify Fernet ciphertext stored in SQLite app_settings != plaintext
        raw_row = engine.db.get_app_setting("APCA_API_SECRET_KEY")
        assert raw_row is not None
        assert raw_row["is_secret"] is True
        assert raw_row["value"] != "alpaca-super-secret-9988"
        assert raw_row["value"].startswith("gAAAAA")

        # Verify zero leakage into global os.environ
        assert os.getenv("CUSTOM_POLYGON_KEY") is None
        assert engine.vault.resolved_env_map()["CUSTOM_POLYGON_KEY"] == "poly_live_7766"

        # Verify hot-reload updated live adapters, AI harnesses, and Risk settings!
        adapters = {a["adapter_id"]: a for a in tc.get("/api/adapters").json()}
        assert adapters["alpaca"]["configured"] is True

        harnesses = {h["harness_id"]: h for h in tc.get("/api/ai/harnesses").json()}
        assert harnesses["openrouter"]["available"] is True

        assert engine.settings.max_open_positions == 18
        assert engine.risk.settings.max_open_positions == 18

        # 3) Sending masked placeholder "••••9988" must NOT clobber real secret
        r_noop = tc.put(
            "/api/settings",
            json={"updates": [{"key": "APCA_API_SECRET_KEY", "value": "••••9988"}]},
        )
        assert r_noop.status_code == 200
        assert engine.vault.get_str("APCA_API_SECRET_KEY") == "alpaca-super-secret-9988"

        # 4) Generate TradingView webhook secret and verify immediate HMAC auth activation
        r_gen = tc.post("/api/settings/generate-webhook-secret")
        assert r_gen.status_code == 200
        gen_secret = r_gen.json()["generated_secret"]
        assert len(gen_secret) >= 32
        assert engine.webhooks.settings.webhook_secret == gen_secret

        wh_payload = json.dumps({"symbol": "SPY", "action": "buy", "qty": 2, "alert_id": "vault-wh-1"}).encode("utf-8")
        wh_sig = hmac.new(gen_secret.encode("utf-8"), wh_payload, hashlib.sha256).hexdigest()
        r_wh = tc.post(
            "/api/webhooks/tradingview",
            content=wh_payload,
            headers={"Content-Type": "application/json", "X-Meridian-Signature": wh_sig},
        )
        assert r_wh.status_code == 200
        assert r_wh.json()["status"] == "executed"

        # 5) Delete override -> adapter reverts to unconfigured & base webhook secret restored
        r_del = tc.delete("/api/settings/APCA_API_SECRET_KEY")
        assert r_del.status_code == 200
        adapters_after = {a["adapter_id"]: a for a in tc.get("/api/adapters").json()}
        assert adapters_after["alpaca"]["configured"] is False

        r_del_wh = tc.delete("/api/settings/MERIDIAN_WEBHOOK_SECRET")
        assert r_del_wh.status_code == 200
        assert engine.webhooks.settings.webhook_secret == "initial-secret"

        # 6) Invalid variable name rejected cleanly
        r_bad = tc.put("/api/settings", json={"updates": [{"key": "BAD KEY!", "value": "x"}]})
        assert r_bad.status_code == 400
