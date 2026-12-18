from tenure import db, harness, tasks
from tenure.worker import Worker

from .helpers import one, submit


def test_worker_runs_a_task(concierge):
    task_id = submit()
    assert Worker("w1").tick()
    assert one("SELECT status FROM tasks WHERE id = %s", task_id)["status"] == "awaiting_review"
    assert not Worker("w1").tick()


def test_dead_workers_task_comes_back(concierge):
    task_id = submit()
    with db.tx() as conn:
        tasks.claim(conn, "dead")
        conn.execute("UPDATE tasks SET lease_until = now() - interval '1 second' WHERE id = %s",
                     (task_id,))
    assert Worker("w2").tick()
    t = one("SELECT status, worker_id, attempts FROM tasks WHERE id = %s", task_id)
    assert (t["status"], t["worker_id"], t["attempts"]) == ("awaiting_review", "w2", 2)


def test_a_worker_that_lost_its_lease_writes_nothing(concierge):
    task_id = submit()
    with db.tx() as conn:
        task = tasks.claim(conn, "slow")
        # the lease ran out and another worker took the task
        conn.execute("UPDATE tasks SET worker_id = 'fast' WHERE id = %s", (task_id,))
    assert harness.run(task, "slow") == "lost"
    assert one("SELECT count(*) AS n FROM drafts WHERE task_id = %s", task_id)["n"] == 0
    assert one("SELECT status FROM tasks WHERE id = %s", task_id)["status"] == "running"


def test_duplicate_inbound_is_one_task(concierge):
    with db.tx() as conn:
        a, new_a = tasks.enqueue(conn, "concierge", "inbound:x", {"message": "hi"})
        b, new_b = tasks.enqueue(conn, "concierge", "inbound:x", {"message": "hi"})
    assert a == b and new_a and not new_b
