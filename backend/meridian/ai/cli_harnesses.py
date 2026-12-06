"""Local CLI subprocess harnesses for claude, codex, agy, and hermes (never shell=True)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from meridian.ai.base import AIHarness
from meridian.models import AIResponse


class _SubprocessCLIHarness(AIHarness):
    """Safe asyncio.create_subprocess_exec wrapper for local AI CLIs."""

    kind = "cli"

    def __init__(
        self,
        harness_id: str,
        display_name: str,
        env_var: str,
        default_bin: str,
        default_model: str,
        timeout_sec: float = 45.0,
        getenv: Callable[[str, str], str] = os.getenv,
        env_provider: Optional[Callable[[], dict[str, str]]] = None,
    ) -> None:
        self.harness_id = harness_id
        self.display_name = display_name
        self.env_var = env_var
        self.default_bin = default_bin
        self.default_model = default_model
        self.timeout_sec = timeout_sec
        self.getenv = getenv
        self.env_provider = env_provider

    def _resolve_binary(self) -> Optional[str]:
        configured = (self.getenv(self.env_var, "") or "").strip() or self.default_bin
        if os.path.isabs(configured) or os.path.sep in configured:
            return configured if os.path.isfile(configured) and os.access(configured, os.X_OK) else None
        if self.env_provider is not None:
            custom_path = self.env_provider().get("PATH")
            if custom_path and custom_path != os.environ.get("PATH"):
                return shutil.which(configured, path=custom_path)
        return shutil.which(configured)

    def _build_args(self, binary: str, prompt: str, system_prompt: Optional[str]) -> list[str]:
        combined = f"{system_prompt}\n\n{prompt}" if system_prompt else prompt
        if self.harness_id == "claude":
            return [binary, "-p", combined, "--output-format", "json"]
        if self.harness_id == "codex":
            return [binary, "exec", combined]
        return [binary, "-p", combined]

    def status(self) -> dict[str, Any]:
        resolved = self._resolve_binary()
        return {
            "harness_id": self.harness_id,
            "display_name": self.display_name,
            "kind": self.kind,
            "available": resolved is not None,
            "status": "ready" if resolved else "binary_not_found",
            "binary": resolved or ((self.getenv(self.env_var, "") or "").strip() or self.default_bin),
            "default_model": self.default_model,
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
        now = datetime.now(timezone.utc).isoformat()
        started = time.perf_counter()
        binary = self._resolve_binary()
        if not binary:
            return AIResponse(
                invocation_id=inv_id,
                harness_id=self.harness_id,
                model=chosen_model,
                ok=False,
                content="",
                latency_ms=0.0,
                error=f"CLI binary '{(self.getenv(self.env_var, self.default_bin) or self.default_bin)}' not found on PATH",
                created_at=now,
            )

        args = self._build_args(binary, prompt, system_prompt)
        try:
            proc_env = self.env_provider() if self.env_provider is not None else None
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=proc_env,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=self.timeout_sec)
            elapsed = round((time.perf_counter() - started) * 1000.0, 2)
            out_txt = stdout_b.decode("utf-8", errors="replace").strip()
            err_txt = stderr_b.decode("utf-8", errors="replace").strip()

            if proc.returncode != 0:
                return AIResponse(
                    invocation_id=inv_id,
                    harness_id=self.harness_id,
                    model=chosen_model,
                    ok=False,
                    content=out_txt,
                    latency_ms=elapsed,
                    error=err_txt or f"Exit code {proc.returncode}",
                    created_at=now,
                )

            content = out_txt
            if self.harness_id == "claude" and out_txt.startswith("{"):
                try:
                    parsed = json.loads(out_txt)
                    content = str(parsed.get("result") or parsed.get("content") or out_txt)
                except json.JSONDecodeError:
                    pass

            return AIResponse(
                invocation_id=inv_id,
                harness_id=self.harness_id,
                model=chosen_model,
                ok=True,
                content=content,
                latency_ms=elapsed,
                created_at=now,
            )
        except asyncio.TimeoutError:
            elapsed = round((time.perf_counter() - started) * 1000.0, 2)
            return AIResponse(
                invocation_id=inv_id,
                harness_id=self.harness_id,
                model=chosen_model,
                ok=False,
                content="",
                latency_ms=elapsed,
                error=f"CLI execution timed out after {self.timeout_sec}s",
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
        binary = self._resolve_binary()
        configured = (self.getenv(self.env_var, "") or "").strip() or self.default_bin
        if not binary:
            return {
                "harness_id": self.harness_id,
                "display_name": self.display_name,
                "kind": self.kind,
                "ok": False,
                "status": "binary_not_found",
                "binary": configured,
                "latency_ms": 0.0,
                "detail": f"Binary '{configured}' not found on PATH",
            }
        try:
            proc_env = self.env_provider() if self.env_provider is not None else None
            proc = await asyncio.create_subprocess_exec(
                binary,
                "--version",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=proc_env,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=5.0)
            elapsed = round((time.perf_counter() - started) * 1000.0, 2)
            ver = stdout_b.decode("utf-8", errors="replace").strip() or stderr_b.decode("utf-8", errors="replace").strip()
            ok = proc.returncode == 0
            out: dict[str, Any] = {
                "harness_id": self.harness_id,
                "display_name": self.display_name,
                "kind": self.kind,
                "ok": ok,
                "status": "ready" if ok else f"exit_{proc.returncode}",
                "binary": binary,
                "version_output": ver[:160],
                "latency_ms": elapsed,
                "detail": ver[:160] if ok else (ver[:160] or f"--version exited {proc.returncode}"),
            }
            if live_prompt and ok:
                resp = await self.complete("Reply with OK.")
                out["ok"] = resp.ok
                out["latency_ms"] = resp.latency_ms
                out["reply_preview"] = resp.content[:120]
                if not resp.ok:
                    out["status"] = "prompt_failed"
                    out["detail"] = resp.error or "CLI prompt error"
            return out
        except Exception as exc:
            elapsed = round((time.perf_counter() - started) * 1000.0, 2)
            return {
                "harness_id": self.harness_id,
                "display_name": self.display_name,
                "kind": self.kind,
                "ok": False,
                "status": "error",
                "binary": binary,
                "latency_ms": elapsed,
                "detail": str(exc),
            }


class ClaudeCLIHarness(_SubprocessCLIHarness):
    def __init__(
        self,
        getenv: Callable[[str, str], str] = os.getenv,
        env_provider: Optional[Callable[[], dict[str, str]]] = None,
    ) -> None:
        super().__init__("claude", "Claude Code CLI", "CLAUDE_CLI_BIN", "claude", "claude-cli", getenv=getenv, env_provider=env_provider)


class CodexCLIHarness(_SubprocessCLIHarness):
    def __init__(
        self,
        getenv: Callable[[str, str], str] = os.getenv,
        env_provider: Optional[Callable[[], dict[str, str]]] = None,
    ) -> None:
        super().__init__("codex", "OpenAI Codex CLI", "CODEX_CLI_BIN", "codex", "codex-cli", getenv=getenv, env_provider=env_provider)


class AgyCLIHarness(_SubprocessCLIHarness):
    def __init__(
        self,
        getenv: Callable[[str, str], str] = os.getenv,
        env_provider: Optional[Callable[[], dict[str, str]]] = None,
    ) -> None:
        super().__init__("agy", "Antigravity (agy) CLI", "AGY_CLI_BIN", "agy", "agy-cli", getenv=getenv, env_provider=env_provider)


class HermesCLIHarness(_SubprocessCLIHarness):
    def __init__(
        self,
        getenv: Callable[[str, str], str] = os.getenv,
        env_provider: Optional[Callable[[], dict[str, str]]] = None,
    ) -> None:
        super().__init__("hermes", "Hermes Agent CLI", "HERMES_CLI_BIN", "hermes", "hermes-cli", getenv=getenv, env_provider=env_provider)
