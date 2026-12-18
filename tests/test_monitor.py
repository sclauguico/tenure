from tenure import db, monitor
from tenure.models import scripted
from tenure.router import Budget, Router

from .helpers import one, submit


def test_no_workers_with_work_waiting(concierge):
    submit()
    assert monitor.check() == ["no workers running and 1 tasks waiting"]
    assert monitor.check() == []  # deduped
    with db.tx() as conn:
        conn.execute("INSERT INTO heartbeats (worker_id) VALUES ('w1')")
    monitor.check()
    assert one("SELECT resolved_at FROM alerts WHERE key = 'no-workers'")["resolved_at"]


def test_open_breaker_is_reported(concierge):
    r = Router("concierge", Budget("concierge", 1, 5))
    scripted.inject("x/flaky", "500", "500", "500")
    msgs = [{"role": "system", "content": "quality reviewer"}, {"role": "user", "content": "x"}]
    r.complete(["x/flaky", "y/ok"], msgs)
    r.complete(["x/flaky", "y/ok"], msgs)
    assert any("x/flaky keeps failing" in m for m in monitor.check())


def test_spend_warning(concierge):
    with db.tx() as conn:
        conn.execute("INSERT INTO model_calls (employee_id, purpose, model, ok, cost_usd)"
                     " VALUES ('concierge', 'work', 'x', true, 4.2)")
    assert any("spent $4.2" in m for m in monitor.check())
