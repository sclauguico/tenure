"""The task queue: Postgres rows claimed with SKIP LOCKED and a lease.

A worker that dies mid-task leaves an expired lease; reap() puts the task back.
"""

import json

from .config import settings


def enqueue(conn, employee_id: str, idem_key: str, data: dict, is_eval=False) -> tuple[int, bool]:
    row = conn.execute(
        """
        INSERT INTO tasks (employee_id, idem_key, input, is_eval) VALUES (%s, %s, %s, %s)
        ON CONFLICT (idem_key) DO NOTHING RETURNING id
        """,
        (employee_id, idem_key, json.dumps(data), is_eval),
    ).fetchone()
    if row:
        return row["id"], True
    old = conn.execute("SELECT id FROM tasks WHERE idem_key = %s", (idem_key,)).fetchone()
    return old["id"], False


def claim(conn, worker_id: str):
    return conn.execute(
        """
        UPDATE tasks SET status = 'running', worker_id = %s, attempts = attempts + 1,
               lease_until = now() + make_interval(secs => %s), updated_at = now()
        WHERE id = (
          SELECT t.id FROM tasks t JOIN employees e ON e.id = t.employee_id
          WHERE t.status = 'queued' AND t.run_after <= now() AND e.stage <> 'paused'
          ORDER BY t.run_after, t.id
          FOR UPDATE OF t SKIP LOCKED LIMIT 1
        )
        RETURNING *
        """,
        (worker_id, settings.lease_seconds),
    ).fetchone()


def finish(conn, task_id: int, worker_id: str | None, status: str, error: str | None = None) -> bool:
    """Fenced: only the worker that holds the lease can finish the task."""
    row = conn.execute(
        """
        UPDATE tasks SET status = %s, last_error = %s, lease_until = NULL, updated_at = now()
        WHERE id = %s AND status = 'running' AND worker_id IS NOT DISTINCT FROM %s
        RETURNING id
        """,
        (status, error, task_id, worker_id),
    ).fetchone()
    return row is not None


def retry_later(conn, task_id: int, worker_id: str | None, seconds: float, error: str) -> bool:
    row = conn.execute(
        """
        UPDATE tasks SET status = 'queued', last_error = %s, lease_until = NULL,
               run_after = now() + make_interval(secs => %s), updated_at = now()
        WHERE id = %s AND status = 'running' AND worker_id IS NOT DISTINCT FROM %s
        RETURNING id
        """,
        (error, seconds, task_id, worker_id),
    ).fetchone()
    return row is not None


def reap(conn) -> int:
    rows = conn.execute(
        """
        UPDATE tasks SET status = 'queued', worker_id = NULL, lease_until = NULL,
               last_error = 'lease expired, worker presumed dead', updated_at = now()
        WHERE status = 'running' AND lease_until < now()
        RETURNING id
        """
    ).fetchall()
    return len(rows)


def extend(conn, task_id: int, worker_id: str) -> None:
    conn.execute(
        "UPDATE tasks SET lease_until = now() + make_interval(secs => %s)"
        " WHERE id = %s AND worker_id = %s AND status = 'running'",
        (settings.lease_seconds, task_id, worker_id),
    )
