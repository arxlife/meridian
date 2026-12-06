"""Shared pytest fixtures for Meridian backend tests."""

from __future__ import annotations

from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from meridian.api import create_app
from meridian.config import Settings


@pytest.fixture
def temp_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        data_dir=str(data_dir),
        db_path=str(data_dir / "test_meridian.db"),
        headless=False,
        autonomous=False,
        webhook_secret="meridian-test-secret",
        initial_capital=100_000.0,
        market_data_mode="simulated",
    )


@pytest.fixture
def client(temp_settings: Settings):
    app = create_app(settings=temp_settings, autostart_loop=False)
    with TestClient(app) as tc:
        yield tc
