"""Hermes provider: free search first, Tavily only below a local monthly stop."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict

from agent.web_search_provider import WebSearchProvider
from plugins.web.keenable.provider import KeenableWebSearchProvider
from plugins.web.parallel.provider import ParallelWebSearchProvider
from plugins.web.tavily.provider import TavilyWebSearchProvider

from .budget import MonthlyFreeBudget
from .router_core import KlavaWebRouterCore


def _load_tavily_key() -> None:
    if os.getenv("TAVILY_API_KEY"):
        return
    home = Path(os.getenv("HERMES_HOME", str(Path.home() / ".hermes")))
    credential = home / "credentials" / "tavily.env"
    if not credential.is_file():
        return
    for raw_line in credential.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() == "TAVILY_API_KEY" and value.strip():
            os.environ["TAVILY_API_KEY"] = value.strip().strip("\"").strip("'")
            return


class _TavilyOff:
    """Stands in for the budget when there is no Tavily key."""

    def can_spend(self, credits: int) -> bool:
        return False

    def spend(self, credits: int) -> None:
        return None


class KlavaWebRouterProvider(KlavaWebRouterCore, WebSearchProvider):
    """Route through free providers with a Tavily hard stop."""

    def __init__(self) -> None:
        _load_tavily_key()
        tavily = TavilyWebSearchProvider()
        state_path = Path(
            os.getenv(
                "KLAVA_WEB_BUDGET_PATH",
                str(Path.home() / ".hermes" / "state" / "web-free-budget.json"),
            )
        )
        budget = MonthlyFreeBudget(
            state_path,
            provider="tavily",
            published_limit=1000,
            hard_stop=int(os.getenv("KLAVA_TAVILY_HARD_STOP", "900")),
        )
        if not os.getenv("TAVILY_API_KEY"):
            budget = _TavilyOff()
        super().__init__(
            search_primary=ParallelWebSearchProvider(),
            search_crosscheck=tavily,
            search_rescue=KeenableWebSearchProvider(),
            extract_primary=tavily,
            extract_fallbacks=[
                KeenableWebSearchProvider(),
                ParallelWebSearchProvider(),
            ],
            precision_budget=budget,
        )

    @property
    def name(self) -> str:
        return self.NAME

    def supports_search(self) -> bool:
        return True

    def supports_extract(self) -> bool:
        return True

    def is_available(self) -> bool:
        return True

    def get_setup_schema(self) -> Dict[str, Any]:
        return {
            "required": [],
            "optional": ["TAVILY_API_KEY"],
            "notes": (
                "Zero-cost router. Tavily is allowed only below the local monthly hard stop; "
                "Parallel and Keenable remain free fallbacks. No paid fallback is configured."
            ),
        }
