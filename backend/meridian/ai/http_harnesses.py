"""HTTP AI harnesses for OpenRouter, Vercel AI Gateway, and LM Studio."""

from __future__ import annotations

import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import httpx

from meridian.ai.base import AIHarness
from meridian.models import AIResponse


class _OpenAICompatHarness(AIHarness):
    """Shared OpenAI-compatible chat completions HTTP harness."""

    kind = "http"

    def __init__(
        self,
        harness_id: str,
        display_name: str,
        base_url: str,
        api_key: str,
        default_model: str,
        require_api_key: bool = True,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        self.harness_id = harness_id
        self.display_name = display_name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.default_model = default_model
        self.require_api_key = require_api_key
        self.extra_headers = extra_headers or {}

    def status(self) -> dict[str, Any]:
        if self.require_api_key and not self.api_key:
            return {
                "harness_id": self.harness_id,
                "display_name": self.display_name,
                "kind": self.kind,
                "available": False,
                "status": "missing_api_key",
                "default_model": self.default_model,
                "endpoint": self.base_url,
            }
        return {
            "harness_id": self.harness_id,
            "display_name": self.display_name,
            "kind": self.kind,
            "available": True,
            "status": "ready",
            "default_model": self.default_model,
            "endpoint": self.base_url,
        }

    async def complete(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        model: Optional[str] = None,
        temperature: float = 0.2,
        max_tokens: int = 800,
    ) -> AIResponse:
        inv_id = f"ai-{uuid.uuid4().hex[:10]}"
        chosen_model = model or self.default_model
        started = time.perf_counter()
        now = datetime.now(timezone.utc).isoformat()

        if self.require_api_key and not self.api_key:
            return AIResponse(
                invocation_id=inv_id,
                harness_id=self.harness_id,
                model=chosen_model,
                ok=False,
                content="",
                latency_ms=0.0,
                error=f"{self.display_name} API key is not configured",
                created_at=now,
            )

        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        headers = {"Content-Type": "application/json", **self.extra_headers}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload = {
            "model": chosen_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                r = await client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
                r.raise_for_status()
                data = r.json()
            content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
            elapsed = round((time.perf_counter() - started) * 1000.0, 2)
            return AIResponse(
                invocation_id=inv_id,
                harness_id=self.harness_id,
                model=data.get("model", chosen_model),
                ok=True,
                content=content,
                latency_ms=elapsed,
                created_at=now,
            )
        except Exception as exc:
            elapsed = round((time.perf_counter() - started) * 1000.0, 2)
            return AIResponse(
                invocation_id=inv_id,
                harness_id=self.harness_id,
                model=chosen_model,
                ok=False,
                content="",
                latency_ms=elapsed,
                error=str(exc),
                created_at=now,
            )

    async def test_connection(self, live_prompt: bool = False) -> dict[str, Any]:
        started = time.perf_counter()
        if self.require_api_key and not self.api_key:
            return {
                "harness_id": self.harness_id,
                "display_name": self.display_name,
                "kind": self.kind,
                "ok": False,
                "status": "missing_api_key",
                "endpoint": self.base_url,
                "latency_ms": 0.0,
                "detail": f"Configure API key for {self.display_name} in Settings & Vault",
            }

        headers = {"Content-Type": "application/json", **self.extra_headers}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.get(f"{self.base_url}/models", headers=headers)
            elapsed = round((time.perf_counter() - started) * 1000.0, 2)
            if r.status_code >= 400:
                return {
                    "harness_id": self.harness_id,
                    "display_name": self.display_name,
                    "kind": self.kind,
                    "ok": False,
                    "status": f"http_{r.status_code}",
                    "endpoint": self.base_url,
                    "latency_ms": elapsed,
                    "detail": r.text[:200],
                }
            data = r.json()
            models = data.get("data", []) if isinstance(data, dict) else []
            out: dict[str, Any] = {
                "harness_id": self.harness_id,
                "display_name": self.display_name,
                "kind": self.kind,
                "ok": True,
                "status": "connected",
                "endpoint": self.base_url,
                "model_count": len(models),
                "latency_ms": elapsed,
                "detail": f"Models endpoint reachable ({len(models)} models)",
            }
            if live_prompt:
                resp = await self.complete("Reply with OK.", max_tokens=16, temperature=0.0)
                out["ok"] = resp.ok
                out["latency_ms"] = resp.latency_ms
                out["reply_preview"] = resp.content[:120]
                if not resp.ok:
                    out["status"] = "prompt_failed"
                    out["detail"] = resp.error or "Completion error"
            return out
        except Exception as exc:
            elapsed = round((time.perf_counter() - started) * 1000.0, 2)
            return {
                "harness_id": self.harness_id,
                "display_name": self.display_name,
                "kind": self.kind,
                "ok": False,
                "status": "unreachable",
                "endpoint": self.base_url,
                "latency_ms": elapsed,
                "detail": str(exc),
            }


class OpenRouterHarness(_OpenAICompatHarness):
    def __init__(self, getenv: Callable[[str, str], str] = os.getenv) -> None:
        super().__init__(
            harness_id="openrouter",
            display_name="OpenRouter",
            base_url="https://openrouter.ai/api/v1",
            api_key=(getenv("OPENROUTER_API_KEY", "") or "").strip(),
            default_model=(getenv("OPENROUTER_MODEL", "anthropic/claude-3.5-sonnet") or "").strip() or "anthropic/claude-3.5-sonnet",
            require_api_key=True,
            extra_headers={
                "HTTP-Referer": "https://github.com/arxlife/meridian",
                "X-Title": "Meridian Trading Terminal",
            },
        )


class VercelAIGatewayHarness(_OpenAICompatHarness):
    def __init__(self, getenv: Callable[[str, str], str] = os.getenv) -> None:
        api_key = (getenv("AI_GATEWAY_API_KEY", "") or "").strip() or (getenv("VERCEL_AI_GATEWAY_API_KEY", "") or "").strip()
        super().__init__(
            harness_id="vercel_ai_gateway",
            display_name="Vercel AI Gateway",
            base_url=(getenv("VERCEL_AI_GATEWAY_URL", "https://ai-gateway.vercel.sh/v1") or "").strip() or "https://ai-gateway.vercel.sh/v1",
            api_key=api_key,
            default_model=(getenv("VERCEL_AI_MODEL", "openai/gpt-4o-mini") or "").strip() or "openai/gpt-4o-mini",
            require_api_key=True,
        )


class LMStudioHarness(_OpenAICompatHarness):
    def __init__(self, getenv: Callable[[str, str], str] = os.getenv) -> None:
        super().__init__(
            harness_id="lm_studio",
            display_name="LM Studio (Local OpenAI API)",
            base_url=(getenv("LM_STUDIO_BASE_URL", "http://localhost:1234/v1") or "").strip() or "http://localhost:1234/v1",
            api_key=(getenv("LM_STUDIO_API_KEY", "lm-studio") or "").strip(),
            default_model=(getenv("LM_STUDIO_MODEL", "local-model") or "").strip() or "local-model",
            require_api_key=False,
        )

    def status(self) -> dict[str, Any]:
        return {
            "harness_id": self.harness_id,
            "display_name": self.display_name,
            "kind": self.kind,
            "available": True,
            "status": "local_endpoint_configured",
            "default_model": self.default_model,
            "endpoint": self.base_url,
        }
