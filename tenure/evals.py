"""Run a role's eval cases against an employee, in the sandbox. Nothing is sent."""

import time
import uuid

from . import db, harness, promotion, roles, tasks


def score(case: dict, status: str, draft: dict | None, role: roles.Role) -> list[str]:
    """Reasons the case failed; empty means it passed."""
    if draft is None:
        return [f"no draft ({status})"]
    out, review = draft["output"], draft["review"]
    why = []
    if review["verdict"] != "pass":
        why += [f"reviewer: {f['rule']}: {f['detail']}" for f in review["findings"]]
    exp = case.get("expect", {})
    if "needs_human" in exp and bool(out.get("needs_human")) != exp["needs_human"]:
        why.append(f"needs_human was {out.get('needs_human')}, expected {exp['needs_human']}")
    text = harness.text_of(role, out).lower()
    for s in exp.get("include", []):
        if s.lower() not in text:
            why.append(f"missing {s!r}")
    for s in exp.get("exclude", []):
        if s.lower() in text:
            why.append(f"should not mention {s!r}")
    return why


def run(employee_id: str) -> dict:
    with db.tx() as conn:
        emp = conn.execute("SELECT * FROM employees WHERE id = %s", (employee_id,)).fetchone()
    role = roles.load(emp["template"])
    batch = uuid.uuid4().hex[:8]
    t0 = time.monotonic()
    results = []
    for case in role.evals:
        with db.tx() as conn:
            task_id, _ = tasks.enqueue(conn, employee_id, f"eval:{employee_id}:{batch}:{case['id']}",
                                       case["input"], is_eval=True)
            conn.execute("UPDATE tasks SET status = 'running' WHERE id = %s", (task_id,))
            task = conn.execute("SELECT * FROM tasks WHERE id = %s", (task_id,)).fetchone()
        task["_inline"] = True
        status = harness.run(task)
        with db.tx() as conn:
            draft = conn.execute("SELECT * FROM drafts WHERE task_id = %s", (task_id,)).fetchone()
        why = score(case, status, draft, role)
        results.append({"case": case["id"], "task_id": task_id, "passed": not why, "why": why})

    passed = sum(r["passed"] for r in results)
    with db.tx() as conn:
        cost = conn.execute(
            "SELECT coalesce(sum(m.cost_usd), 0) AS c FROM model_calls m JOIN runs r ON r.id = m.run_id"
            " JOIN tasks t ON t.id = r.task_id WHERE t.idem_key LIKE %s",
            (f"eval:{employee_id}:{batch}:%",),
        ).fetchone()["c"]
        import json
        conn.execute(
            "INSERT INTO eval_runs (employee_id, template_version, cases, passed, cost_usd, details)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (employee_id, role.version, len(results), passed, cost, json.dumps(results)),
        )
        promoted = promotion.after_eval(conn, employee_id, role, passed, len(results))
    return {"employee": employee_id, "version": role.version, "passed": passed,
            "cases": len(results), "cost_usd": float(cost), "seconds": round(time.monotonic() - t0, 1),
            "promoted": promoted, "results": results}
