"""Calls a role's models in order, with fallback, a circuit breaker and spend limits.

Every call, good or bad, lands in model_calls. That table is where the cost limits,
the monitor and the ops page get their numbers.
"""

import random
import time
from dataclasses import dataclass, field

from . import db
from .config import settings
from .models.base import ModelError, Permanent, RateLimited, Reply, Transient

BREAKER_TRIPS_AFTER = 3
BREAKER_OPEN_S = 60
MAX_INLINE_WAIT_S = 3.0  # a longer Retry-After means: go to the next model instead


class AllModelsFailed(Exception):
    pass


class BudgetExceeded(Exception):
    def __init__(self, scope: str, spent: float, limit: float):
        super().__init__(f"{scope} budget hit: ${spent:.4f} of ${limit:.2f}")
        self.scope = scope


def backend():
    if settings.model_backend == "openrouter":
        from .models import openrouter
        return openrouter
    from .models import scripted
    return scripted


@dataclass
class Budget:
    employee_id: str
    max_run_usd: float
    daily_usd: float
    run_spent: float = 0.0

    def check(self) -> None:
        if self.run_spent >= self.max_run_usd:
            raise BudgetExceeded("run", self.run_spent, self.max_run_usd)
        today = spent_today(self.employee_id)
        if today >= self.daily_usd:
            raise BudgetExceeded("daily", today, self.daily_usd)


def spent_today(employee_id: str) -> float:
    with db.tx() as conn:
        row = conn.execute(
            "SELECT coalesce(sum(cost_usd), 0) AS s FROM model_calls"
            " WHERE employee_id = %s AND at >= date_trunc('day', now())",
            (employee_id,),
        ).fetchone()
    return float(row["s"])


def _breaker_open(model: str) -> bool:
    with db.tx() as conn:
        row = conn.execute(
            "SELECT open_until > now() AS open FROM breakers WHERE model = %s", (model,)
        ).fetchone()
    return bool(row and row["open"])


def _breaker(model: str, ok: bool) -> bool:
    """Record an outcome. Returns True if this failure just tripped the breaker."""
    with db.tx() as conn:
        if ok:
            conn.execute(
                "UPDATE breakers SET failures = 0, open_until = NULL WHERE model = %s", (model,)
            )
            return False
        row = conn.execute(
            """
            INSERT INTO breakers (model, failures) VALUES (%s, 1)
            ON CONFLICT (model) DO UPDATE SET failures = breakers.failures + 1
            RETURNING failures
            """,
            (model,),
        ).fetchone()
        if row["failures"] >= BREAKER_TRIPS_AFTER:
            conn.execute(
                "UPDATE breakers SET open_until = now() + make_interval(secs => %s), failures = 0"
                " WHERE model = %s",
                (BREAKER_OPEN_S, model),
            )
            return True
    return False


def _log(run_id, employee_id, purpose, model, ok, err, reply: Reply | None, ms):
    with db.tx() as conn:
        conn.execute(
            """
            INSERT INTO model_calls (run_id, employee_id, purpose, model, ok, error,
                                     tokens_in, tokens_out, cost_usd, latency_ms)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                run_id, employee_id, purpose, model, ok, err,
                reply.tokens_in if reply else 0, reply.tokens_out if reply else 0,
                reply.cost_usd if reply else 0, ms,
            ),
        )


@dataclass
class Router:
    employee_id: str
    budget: Budget
    run_id: int | None = None
    trace: list = field(default_factory=list)

    def complete(self, chain: list[str], messages: list[dict], tools=None, purpose="work") -> Reply:
        errors = []
        for model in chain:
            if _breaker_open(model):
                self.trace.append({"event": "skip", "model": model, "why": "breaker open"})
                errors.append(f"{model}: breaker open")
                continue
            for attempt in (1, 2):
                self.budget.check()
                if hasattr(self.trace, "note") and purpose == "work":
                    self.trace.note("thinking", f"Thinking ({model.split('/')[-1]})")
                t0 = time.monotonic()
                try:
                    reply = backend().complete(model, messages, tools)
                except RateLimited as e:
                    ms = int((time.monotonic() - t0) * 1000)
                    _log(self.run_id, self.employee_id, purpose, model, False, str(e), None, ms)
                    self.trace.append({"event": "429", "model": model, "retry_after": e.retry_after})
                    if attempt == 1 and e.retry_after <= MAX_INLINE_WAIT_S:
                        time.sleep(e.retry_after)
                        continue
                    errors.append(str(e))
                    break  # don't count a 429 against the breaker; just move on
                except (Transient, Permanent, ModelError) as e:
                    ms = int((time.monotonic() - t0) * 1000)
                    _log(self.run_id, self.employee_id, purpose, model, False, str(e), None, ms)
                    tripped = _breaker(model, ok=False)
                    self.trace.append({
                        "event": "error", "model": model, "error": str(e)[:200],
                        **({"breaker": "opened"} if tripped else {}),
                    })
                    errors.append(str(e))
                    if isinstance(e, Transient) and attempt == 1 and not tripped:
                        time.sleep(random.uniform(0.1, 0.5))
                        continue
                    break
                ms = int((time.monotonic() - t0) * 1000)
                _log(self.run_id, self.employee_id, purpose, model, True, None, reply, ms)
                _breaker(model, ok=True)
                self.budget.run_spent += reply.cost_usd
                self.trace.append({
                    "event": "call", "purpose": purpose, "model": model, "ms": ms,
                    "cost": round(reply.cost_usd, 6),
                    "tools": [c.name for c in reply.tool_calls] or None,
                })
                return reply
        raise AllModelsFailed("; ".join(errors) or "no models configured")
