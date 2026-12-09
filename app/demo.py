"""Protections for a publicly hosted demo.

A public URL means strangers can press every button, so the dangerous ones are limited:

* RateLimiter   - caps write requests per client, so nobody can hammer the AI or the database.
* LLMBudget     - caps paid AI calls per UTC day. The count lives in the database, so restarting the
                  server does not reset it. When the budget is spent, runs keep working: they fall
                  back to the built-in rules engine and the run log says why.
* reset_demo    - wipes the shared workspace on a schedule and loads the sample runs again, so
                  nothing a visitor uploads lives for long and the dashboard is never empty.

None of this is active unless DEMO_MODE (or the individual limits) is configured.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import delete
from sqlalchemy.orm import Session

from . import rules as rules_mod
from .db import Contact, Database, Invoice, Notification, RuleOverride, Run, RunLog, Task, UsageCounter
from .llm import HeuristicLLM

log = logging.getLogger("handoff.demo")

BUDGET_FALLBACK_REASON = "Daily AI budget reached; used the built-in rules engine"


# --------------------------------------------------------------------------- rate limiting
class RateLimiter:
    """Sliding-window limiter. `rules` is a list of (max_requests, window_seconds) pairs; a request is
    allowed only if it is within every rule. In-memory, which is right for a single-process demo."""

    def __init__(self, rules: list[tuple[int, int]], clock: Callable[[], float] = time.monotonic):
        self.rules = rules
        self.clock = clock
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> float:
        """Record a request. Returns 0 if allowed, otherwise the seconds to wait before retrying."""
        now = self.clock()
        horizon = max(window for _, window in self.rules)
        with self._lock:
            events = self._events.setdefault(key, deque())
            while events and events[0] <= now - horizon:
                events.popleft()
            wait = 0.0
            for limit, window in self.rules:
                recent = [t for t in events if t > now - window]
                if len(recent) >= limit:
                    wait = max(wait, recent[len(recent) - limit] + window - now)
            if wait > 0:
                return wait
            events.append(now)
            if len(self._events) > 10_000:  # keep memory bounded under a flood of distinct clients
                self._events = {k: v for k, v in self._events.items() if v and v[-1] > now - horizon}
            return 0.0


def client_ip(peer: str | None, forwarded_for: str | None, hops: int) -> str:
    """Identify the caller. With `hops` reverse proxies in front of the app, the real client is the
    entry the nearest proxy appended, counted from the right. Anything further left is supplied by
    the client and can be forged, so it is never trusted."""
    if hops > 0 and forwarded_for:
        parts = [p.strip() for p in forwarded_for.split(",") if p.strip()]
        if len(parts) >= hops:
            return parts[-hops]
    return peer or "unknown"


# --------------------------------------------------------------------------- AI spending cap
def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class LLMBudget:
    """Counts AI calls per UTC day in the database."""

    def __init__(self, database: Database, cap: int, today: Callable[[], str] = _today):
        self.database = database
        self.cap = cap
        self._today = today
        self._lock = threading.Lock()

    def try_consume(self) -> bool:
        with self._lock, self.database.sessionmaker() as db:
            row = db.get(UsageCounter, self._today())
            if row is None:
                row = UsageCounter(day=self._today(), llm_calls=0)
                db.add(row)
            if row.llm_calls >= self.cap:
                return False
            row.llm_calls += 1
            db.commit()
            return True

    def left(self) -> int:
        with self.database.sessionmaker() as db:
            row = db.get(UsageCounter, self._today())
            return max(0, self.cap - (row.llm_calls if row else 0))


class BudgetedLLM:
    """Wraps a paid LLM. Each call spends one unit of budget; once it is spent the call is answered by
    the rules engine instead, flagged with a fallback_reason so the run log and UI can say so."""

    def __init__(self, inner: Any, budget: LLMBudget, fallback: HeuristicLLM | None = None):
        self.inner = inner
        self.budget = budget
        self.fallback = fallback or HeuristicLLM()
        self.name = inner.name

    def _call(self, method: str, text: str) -> dict[str, Any]:
        if self.budget.try_consume():
            return getattr(self.inner, method)(text)
        result = getattr(self.fallback, method)(text)
        result["fallback_reason"] = BUDGET_FALLBACK_REASON
        return result

    def classify_email(self, text: str) -> dict[str, Any]:
        return self._call("classify_email", text)

    def extract_invoice(self, text: str) -> dict[str, Any]:
        return self._call("extract_invoice", text)


# --------------------------------------------------------------------------- scheduled reset
def reset_demo(database: Database, workflows: dict, defaults: dict, seed: Callable[[Session], Any]) -> None:
    """Delete everything visitors created, restore the default rules and load the samples again.
    The AI usage counter is deliberately kept: a reset must never refill the spending budget."""
    with database.sessionmaker() as db:
        for model in (RunLog, Task, Invoice, Notification, Contact, Run, RuleOverride):  # logs before runs (FK)
            db.execute(delete(model))
        db.commit()
        for name, wf in workflows.items():
            rules_mod.restore_defaults(wf, defaults[name])
        seed(db)
    log.info("Demo workspace reset")


async def reset_loop(hours: float, job: Callable[[], None]) -> None:
    while True:
        await asyncio.sleep(hours * 3600)
        try:
            await asyncio.to_thread(job)
        except Exception:  # noqa: BLE001 - a failed reset must not stop the next one
            log.exception("Demo reset failed")
