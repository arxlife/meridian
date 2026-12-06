"""Abstract base class for AI HTTP & CLI harnesses."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional

from meridian.models import AIResponse


class AIHarness(ABC):
    """Unified interface across HTTP model gateways and local AI agent CLIs."""

    harness_id: str
    display_name: str
    kind: str  # "http" | "cli"
    default_model: str

    @abstractmethod
    def status(self) -> dict[str, Any]:
        """Return availability/configuration status without throwing."""

    @abstractmethod
    async def complete(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        model: Optional[str] = None,
        temperature: float = 0.2,
        max_tokens: int = 800,
    ) -> AIResponse:
        """Execute completion and return structured AIResponse."""

    @abstractmethod
    async def test_connection(self, live_prompt: bool = False) -> dict[str, Any]:
        """Verify harness reachability, auth/binary availability, and optional live prompt roundtrip."""
