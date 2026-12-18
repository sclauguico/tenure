import pytest

from tenure import db, router
from tenure.models import scripted
from tenure.router import AllModelsFailed, Budget, BudgetExceeded, Router

from .helpers import one

CHAIN = ["a/one", "b/two", "c/three"]
MSG = [{"role": "system", "content": "quality reviewer"}, {"role": "user", "content": "x"},
       {"role": "user", "content": "Draft: hello"}]


@pytest.fixture
def r():
    with db.tx() as conn:
        conn.execute("INSERT INTO employees (id, template, template_version) VALUES ('e', 'concierge', 1)")
    return Router("e", Budget("e", max_run_usd=1, daily_usd=1))


def test_falls_back_when_a_model_errors(r):
    scripted.inject("a/one", "500", "500")
    reply = r.complete(CHAIN, MSG)
    assert reply.model == "b/two"
    calls = [(e["event"], e["model"]) for e in r.trace]
    assert calls == [("error", "a/one"), ("error", "a/one"), ("call", "b/two")]


def test_short_retry_after_waits_on_the_same_model(r, monkeypatch):
    monkeypatch.setattr(router.time, "sleep", lambda s: None)
    scripted.inject("a/one", "429:1")
    assert r.complete(CHAIN, MSG).model == "a/one"


def test_long_retry_after_moves_on(r):
    scripted.inject("a/one", "429:120")
    assert r.complete(CHAIN, MSG).model == "b/two"
    assert one("SELECT failures FROM breakers WHERE model = 'a/one'") is None  # 429 isn't a fault


def test_permanent_error_goes_straight_to_the_next_model(r):
    scripted.inject("a/one", "400")
    assert r.complete(CHAIN, MSG).model == "b/two"
    assert [e["event"] for e in r.trace] == ["error", "call"]


def test_breaker_trips_and_later_calls_skip_the_model(r):
    scripted.inject("a/one", "500", "500", "500")
    r.complete(CHAIN, MSG)
    r.complete(CHAIN, MSG)  # third failure trips it
    r.trace.clear()
    assert r.complete(CHAIN, MSG).model == "b/two"
    assert r.trace[0] == {"event": "skip", "model": "a/one", "why": "breaker open"}


def test_all_models_down(r):
    for m in CHAIN:
        scripted.inject(m, "400")
    with pytest.raises(AllModelsFailed):
        r.complete(CHAIN, MSG)


def test_every_call_is_logged_with_cost(r):
    scripted.inject("a/one", "500", "500")
    r.complete(CHAIN, MSG)
    row = one("SELECT count(*) FILTER (WHERE ok) AS ok, count(*) FILTER (WHERE NOT ok) AS bad,"
              " sum(cost_usd) AS cost FROM model_calls")
    assert (row["ok"], row["bad"]) == (1, 2) and row["cost"] > 0


def test_run_budget(r):
    r.budget.max_run_usd = 0.000001
    r.complete(CHAIN, MSG)
    with pytest.raises(BudgetExceeded) as e:
        r.complete(CHAIN, MSG)
    assert e.value.scope == "run"


def test_daily_budget(r):
    with db.tx() as conn:
        conn.execute("INSERT INTO model_calls (employee_id, purpose, model, ok, cost_usd)"
                     " VALUES ('e', 'work', 'a/one', true, 1.5)")
    with pytest.raises(BudgetExceeded) as e:
        r.complete(CHAIN, MSG)
    assert e.value.scope == "daily"
