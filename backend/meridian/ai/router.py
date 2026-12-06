"""AI harness router with template prompt builders, fallback routing, and SQLite audit trail."""

from __future__ import annotations

import os
from typing import Any, Callable, Optional

from meridian.ai.base import AIHarness
from meridian.ai.cli_harnesses import (
    AgyCLIHarness,
    ClaudeCLIHarness,
    CodexCLIHarness,
    HermesCLIHarness,
)
from meridian.ai.http_harnesses import (
    LMStudioHarness,
    OpenRouterHarness,
    VercelAIGatewayHarness,
)
from meridian.config import Settings
from meridian.db import Database
from meridian.models import AIRequest, AIResponse


class AIHarnessRouter:
    """Manages all 7 HTTP and CLI AI harnesses."""

    def __init__(
        self,
        settings: Settings,
        db: Optional[Database] = None,
        getenv: Callable[[str, str], str] = os.getenv,
        env_provider: Optional[Callable[[], dict[str, str]]] = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self._getenv = getenv
        self._env_provider = env_provider
        self._harnesses: dict[str, AIHarness] = {}
        self._build_harnesses(getenv, env_provider)
        self._memory_history: list[dict[str, Any]] = []

    def _build_harnesses(
        self,
        getenv: Callable[[str, str], str],
        env_provider: Optional[Callable[[], dict[str, str]]],
    ) -> None:
        self._harnesses = {
            "openrouter": OpenRouterHarness(getenv=getenv),
            "vercel_ai_gateway": VercelAIGatewayHarness(getenv=getenv),
            "lm_studio": LMStudioHarness(getenv=getenv),
            "claude": ClaudeCLIHarness(getenv=getenv, env_provider=env_provider),
            "codex": CodexCLIHarness(getenv=getenv, env_provider=env_provider),
            "agy": AgyCLIHarness(getenv=getenv, env_provider=env_provider),
            "hermes": HermesCLIHarness(getenv=getenv, env_provider=env_provider),
        }

    def reload(
        self,
        settings: Settings,
        getenv: Optional[Callable[[str, str], str]] = None,
        env_provider: Optional[Callable[[], dict[str, str]]] = None,
    ) -> None:
        self.settings = settings
        fn = getenv or self._getenv
        ep = env_provider if env_provider is not None else self._env_provider
        self._getenv = fn
        self._env_provider = ep
        self._build_harnesses(fn, ep)

    def list_harnesses(self) -> list[dict[str, Any]]:
        default_id = self.settings.default_ai_harness.lower()
        out = []
        for hid, h in self._harnesses.items():
            info = h.status()
            info["default"] = hid == default_id
            out.append(info)
        return out

    def get(self, harness_id: str) -> AIHarness:
        key = harness_id.lower()
        if key not in self._harnesses:
            raise KeyError(f"Unknown AI harness: {key}")
        return self._harnesses[key]

    @staticmethod
    def build_template_prompt(req: AIRequest, context_summary: str = "") -> tuple[str, str]:
        system = req.system_prompt or (
            "You are Meridian Quant Analyst, an institutional multi-asset trading co-pilot. "
            "Provide concise, risk-aware, quantitative commentary grounded in the supplied telemetry."
        )
        sym = req.symbol or "PORTFOLIO"
        if req.template == "analyze_market":
            prompt = f"Analyze market regime, volatility, and sentiment for {sym}.\nTelemetry:\n{context_summary}\n\nRequest: {req.prompt}"
        elif req.template == "review_lab_run":
            prompt = f"Review the latest Walk-Forward OOS lab optimization results and advise on overfitting risk.\nTelemetry:\n{context_summary}\n\nRequest: {req.prompt}"
        elif req.template == "trade_thesis":
            prompt = f"Synthesize a structured trade thesis with entry, ATR stop-loss, target, and invalidation for {sym}.\nTelemetry:\n{context_summary}\n\nRequest: {req.prompt}"
        else:
            prompt = f"{req.prompt}\n\nContext:\n{context_summary}" if context_summary else req.prompt
        return system, prompt

    async def complete(self, req: AIRequest, context_summary: str = "") -> AIResponse:
        target_id = (req.harness_id or self.settings.default_ai_harness).lower()
        harness = self.get(target_id)
        system_prompt, full_prompt = self.build_template_prompt(req, context_summary=context_summary)

        resp = await harness.complete(
            prompt=full_prompt,
            system_prompt=system_prompt,
            model=req.model,
            temperature=req.temperature,
            max_tokens=req.max_tokens,
        )

        # Optional automatic fallback if explicit harness was not specified and primary failed
        if not resp.ok and not req.harness_id:
            for alt_id, alt in self._harnesses.items():
                if alt_id == target_id:
                    continue
                if alt.status().get("available") and alt_id != "lm_studio":
                    alt_resp = await alt.complete(
                        prompt=full_prompt,
                        system_prompt=system_prompt,
                        model=req.model,
                        temperature=req.temperature,
                        max_tokens=req.max_tokens,
                    )
                    if alt_resp.ok:
                        resp = alt_resp
                        break

        if self.db:
            self.db.save_ai_invocation(req.prompt, resp)
        else:
            self._memory_history.insert(
                0,
                {
                    "invocation_id": resp.invocation_id,
                    "harness_id": resp.harness_id,
                    "model": resp.model,
                    "ok": resp.ok,
                    "prompt": req.prompt,
                    "content": resp.content,
                    "latency_ms": resp.latency_ms,
                    "error": resp.error,
                    "created_at": resp.created_at,
                },
            )
        return resp

    def history(self, limit: int = 30) -> list[dict[str, Any]]:
        if self.db:
            return self.db.list_ai_invocations(limit=limit)
        return self._memory_history[:limit]

    async def test_harness(self, harness_id: str, live_prompt: bool = False) -> dict[str, Any]:
        harness = self.get(harness_id)
        return await harness.test_connection(live_prompt=live_prompt)

    async def test_all(self, live_prompt: bool = False) -> list[dict[str, Any]]:
        import asyncio

        results = await asyncio.gather(
            *(h.test_connection(live_prompt=live_prompt) for h in self._harnesses.values())
        )
        return list(results)

