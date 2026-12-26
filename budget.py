"""Atomic hard-stop ledger for zero-cost monthly API allowances."""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import fcntl


class BudgetExhausted(RuntimeError):
    pass


class MonthlyFreeBudget:
    """Track a provider allowance and refuse calls before paid usage.

    The ledger is intentionally conservative. It cannot see usage made outside
    this plugin, so ``hard_stop`` should stay below the provider's published limit.
    """

    def __init__(
        self,
        path: str | Path,
        provider: str,
        published_limit: int,
        hard_stop: int,
    ) -> None:
        if not (0 < hard_stop <= published_limit):
            raise ValueError("hard_stop must be within the published allowance")
        self.path = Path(path)
        self.provider = provider
        self.published_limit = published_limit
        self.hard_stop = hard_stop

    @staticmethod
    def _month() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m")

    @contextmanager
    def _locked_state(self) -> Iterator[dict[str, Any]]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        with lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                if self.path.exists():
                    try:
                        state = json.loads(self.path.read_text(encoding="utf-8"))
                    except (json.JSONDecodeError, OSError):
                        state = {}
                else:
                    state = {}
                if state.get("month") != self._month():
                    state = {"month": self._month(), "providers": {}}
                state.setdefault("providers", {})
                yield state
                tmp = self.path.with_suffix(self.path.suffix + ".tmp")
                tmp.write_text(
                    json.dumps(state, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                os.replace(tmp, self.path)
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def snapshot(self) -> dict[str, Any]:
        with self._locked_state() as state:
            used = int(state["providers"].get(self.provider, 0))
            return {
                "provider": self.provider,
                "month": state["month"],
                "used": used,
                "remaining_before_hard_stop": max(0, self.hard_stop - used),
                "hard_stop": self.hard_stop,
                "published_limit": self.published_limit,
            }

    def can_spend(self, credits: int) -> bool:
        if credits < 0:
            return False
        return self.snapshot()["remaining_before_hard_stop"] >= credits

    def spend(self, credits: int) -> dict[str, Any]:
        if credits <= 0:
            return self.snapshot()
        with self._locked_state() as state:
            used = int(state["providers"].get(self.provider, 0))
            if used + credits > self.hard_stop:
                raise BudgetExhausted(
                    f"{self.provider} free allowance hard-stop reached: "
                    f"{used}+{credits}>{self.hard_stop}"
                )
            state["providers"][self.provider] = used + credits
            return {
                "provider": self.provider,
                "month": state["month"],
                "used": used + credits,
                "remaining_before_hard_stop": self.hard_stop - used - credits,
                "hard_stop": self.hard_stop,
                "published_limit": self.published_limit,
            }
