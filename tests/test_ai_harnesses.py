"""Tests for all 7 AI and CLI harnesses (HTTP gateways + safe subprocess CLI)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from meridian.ai.router import AIHarnessRouter
from meridian.config import Settings
from meridian.db import Database
from meridian.models import AIRequest


@pytest.mark.asyncio
async def test_all_seven_ai_harnesses_and_mocked_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test-key")
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "vercel-test-key")

    db = Database(tmp_path / "ai.db")
    try:
        router = AIHarnessRouter(Settings(), db=db)
        harnesses = router.list_harnesses()
        assert len(harnesses) == 7
        assert {h["harness_id"] for h in harnesses} == {
            "openrouter",
            "vercel_ai_gateway",
            "lm_studio",
            "claude",
            "codex",
            "agy",
            "hermes",
        }

        # Mock HTTP completion for OpenRouter
        fake_resp = MagicMock()
        fake_resp.raise_for_status = MagicMock()
        fake_resp.json.return_value = {
            "model": "anthropic/claude-3.5-sonnet",
            "choices": [{"message": {"content": "Bullish momentum regime with controlled ATR."}}],
        }
        mock_client = AsyncMock()
        mock_client.post = AsyncMock(return_value=fake_resp)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with patch("meridian.ai.http_harnesses.httpx.AsyncClient", return_value=mock_client):
            res = await router.complete(AIRequest(harness_id="openrouter", prompt="Check SPY", template="analyze_market", symbol="SPY"))
            assert res.ok is True
            assert "Bullish momentum" in res.content

        # Mock safe subprocess exec for claude CLI (verifying create_subprocess_exec, never shell=True)
        fake_proc = MagicMock()
        fake_proc.returncode = 0
        fake_proc.communicate = AsyncMock(return_value=(b'{"result": "CLI Thesis OK"}', b""))

        with patch("meridian.ai.cli_harnesses.shutil.which", return_value="/usr/local/bin/claude"), patch(
            "meridian.ai.cli_harnesses.asyncio.create_subprocess_exec", new=AsyncMock(return_value=fake_proc)
        ) as mock_exec:
            cli_res = await router.complete(AIRequest(harness_id="claude", prompt="Summarize risk"))
            assert cli_res.ok is True
            assert "CLI Thesis OK" in cli_res.content
            mock_exec.assert_called_once()
            called_args = mock_exec.call_args.args
            assert called_args[0] == "/usr/local/bin/claude"
            assert "-p" in called_args

        history = router.history()
        assert len(history) == 2
    finally:
        db.close()
