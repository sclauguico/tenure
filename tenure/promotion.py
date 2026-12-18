"""Stages and the rules for moving between them.

sandbox     runs only evals and shadow tasks; nothing is sent
supervised  every draft waits for a person; approvals without edits build a streak
production  drafts that pass the reviewer go out on their own
paused      nothing runs (budget hit, too many failures, or a person paused it)

sandbox -> supervised   the latest eval run for the current template version passes
supervised -> production   the streak reaches the role's supervised_streak
production -> supervised   too many reviewer blocks in 7 days
any -> sandbox          the template changed; the new version has to pass evals again
"""

from .alerts import raise_alert
from .roles import Role


def set_stage(conn, employee_id: str, to: str, reason: str) -> None:
    row = conn.execute(
        "SELECT stage FROM employees WHERE id = %s FOR UPDATE", (employee_id,)
    ).fetchone()
    if row["stage"] == to:
        return
    conn.execute(
        "UPDATE employees SET stage = %s, streak = 0, note = %s, updated_at = now(),"
        " paused_from = CASE WHEN %s = 'paused' THEN stage ELSE NULL END WHERE id = %s",
        (to, reason, to, employee_id),
    )
    conn.execute(
        "INSERT INTO stage_events (employee_id, from_stage, to_stage, reason) VALUES (%s, %s, %s, %s)",
        (employee_id, row["stage"], to, reason),
    )


def pause(conn, employee_id: str, reason: str) -> None:
    set_stage(conn, employee_id, "paused", reason)
    raise_alert(conn, f"paused:{employee_id}", f"{employee_id} paused: {reason}")


def resume(conn, employee_id: str, who: str) -> None:
    row = conn.execute("SELECT stage, paused_from FROM employees WHERE id = %s", (employee_id,)).fetchone()
    if row["stage"] != "paused":
        return
    back = row["paused_from"] or "supervised"
    set_stage(conn, employee_id, back, f"resumed by {who}")


def after_eval(conn, employee_id: str, role: Role, passed: int, cases: int) -> bool:
    emp = conn.execute("SELECT stage FROM employees WHERE id = %s", (employee_id,)).fetchone()
    rate = passed / cases if cases else 0
    if emp["stage"] == "sandbox" and rate >= role.eval_pass_rate:
        set_stage(conn, employee_id, "supervised",
                  f"passed {passed}/{cases} evals on template v{role.version}")
        return True
    return False


def streak_hit(conn, employee_id: str, role: Role) -> None:
    emp = conn.execute(
        "UPDATE employees SET streak = streak + 1, updated_at = now() WHERE id = %s"
        " AND stage = 'supervised' RETURNING streak",
        (employee_id,),
    ).fetchone()
    if emp and emp["streak"] >= role.supervised_streak:
        set_stage(conn, employee_id, "production",
                  f"{emp['streak']} approvals in a row without edits")


def streak_miss(conn, employee_id: str, why: str) -> None:
    conn.execute(
        "UPDATE employees SET streak = 0, note = %s, updated_at = now() WHERE id = %s",
        (why, employee_id),
    )


def production_block(conn, employee_id: str, role: Role) -> None:
    n = conn.execute(
        "SELECT count(*) AS n FROM runs WHERE employee_id = %s AND stage = 'production'"
        " AND outcome = 'blocked' AND started_at > now() - interval '7 days'",
        (employee_id,),
    ).fetchone()["n"]
    if n >= role.demote_after_blocks:
        set_stage(conn, employee_id, "supervised",
                  f"{n} drafts blocked by the reviewer in production this week")
        raise_alert(conn, f"demoted:{employee_id}",
                    f"{employee_id} moved back to supervised after {n} blocked drafts")
