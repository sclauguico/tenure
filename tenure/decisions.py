"""What a person does with a draft: approve, edit or reject.

In the supervised stage these decisions are the promotion signal. An approval
without edits extends the streak; an edit or a rejection resets it.
"""

from . import db, harness, promotion, reviewer, roles


class DecisionError(Exception):
    pass


def decide(task_id: int, action: str, who: str, edited_text: str | None = None,
           force: bool = False) -> str:
    if action not in ("approve", "edit", "reject"):
        raise DecisionError(f"unknown action {action}")
    with db.tx() as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = %s FOR UPDATE", (task_id,)).fetchone()
        if not task or task["status"] not in ("awaiting_review", "held"):
            raise DecisionError("that draft has already been dealt with")
        draft = conn.execute("SELECT * FROM drafts WHERE task_id = %s", (task_id,)).fetchone()
        emp = conn.execute("SELECT * FROM employees WHERE id = %s", (task["employee_id"],)).fetchone()
        role = roles.load(emp["template"])
        counts = task["status"] == "awaiting_review"

        if action == "reject":
            text, status = None, "rejected"
        else:
            if draft is None and action == "approve":
                raise DecisionError("nothing to approve; write the reply with edit")
            original = harness.text_of(role, draft["output"]) if draft else ""
            text = original if action == "approve" else (edited_text or "").strip()
            if action == "edit" and text == original:
                action = "approve"
            if not text:
                raise DecisionError("the reply is empty")
            # a person's edit goes through the same rules, so a typo can't skip them
            context = {"input": task["input"],
                       "tool_results": draft["tool_results"] if draft else []}
            findings = reviewer.check_rules(role, text, context)
            if findings and not force:
                raise DecisionError("the reviewer flags this text: "
                                    + "; ".join(f"{f['rule']}: {f['detail']}" for f in findings))
            status = "sent"
            harness.send(conn, task, role, text)

        conn.execute(
            "UPDATE tasks SET status = %s, updated_at = now() WHERE id = %s", (status, task_id)
        )
        if draft:
            conn.execute(
                "UPDATE drafts SET human_action = %s, final_text = %s, decided_by = %s,"
                " decided_at = now() WHERE task_id = %s",
                ({"approve": "approved", "edit": "edited", "reject": "rejected"}[action],
                 text, who, task_id),
            )
        if counts and emp["stage"] == "supervised":
            if action == "approve":
                promotion.streak_hit(conn, emp["id"], role)
            else:
                promotion.streak_miss(conn, emp["id"], f"{who} {action}ed task {task_id}")
    return status

