import os

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://tenure:tenure@localhost:5436/tenure_test"
)
os.environ["MODEL_BACKEND"] = "scripted"
os.environ["ADMIN_TOKEN"] = "test-admin"

import psycopg  # noqa: E402
import pytest  # noqa: E402

from tenure import db  # noqa: E402
from tenure.models import scripted  # noqa: E402


def _ensure_db():
    base = os.environ["DATABASE_URL"].rsplit("/", 1)[0] + "/postgres"
    with psycopg.connect(base, autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = 'tenure_test'").fetchone():
            c.execute("CREATE DATABASE tenure_test")


_ensure_db()
db.migrate()

TABLES = ("events, demo_faults, alerts, heartbeats, eval_runs, breakers, outbox, drafts, model_calls, runs, "
          "tasks, stage_events, employees")


@pytest.fixture(autouse=True)
def clean():
    with db.tx() as conn:
        conn.execute(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE")
    scripted.reset()
    yield
    scripted.reset()


@pytest.fixture
def concierge():
    from tenure.factory import hire
    r = hire("concierge")
    assert r["promoted"], r
    return "concierge"
