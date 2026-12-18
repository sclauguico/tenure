"""Runs one task for one employee, end to end.

load role -> model + tools loop -> parse output -> Quality Reviewer -> route by stage

Everything a run decides (draft, verdict, new task status, outbox row, streak change)
is written in one transaction at the end, fenced on the worker's lease. If the process
dies before that, nothing happened and the task runs again.
"""

import json
import logging

from . import db, promotion, reviewer, roles, tools
from .alerts import raise_alert
from .live import LiveTrace
from .router import AllModelsFailed, Budget, BudgetExceeded, Router

log = logging.getLogger("tenure.harness")
MAX_ATTEMPTS = 5


class BadOutput(Exception):
    pass


class _LeaseLost(Exception):
    pass


def parse_output(text: str, fields: dict[str, str]) -> dict | None:
    t = reviewer._strip_fences(text or "")
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end < 0:
        return None
    try:
        data = json.loads(t[start:end + 1])
    except ValueError:
        return None
    types = {"string": str, "boolean": bool}
    for k, typ in fields.items():
        if k not in data or not isinstance(data[k], types[typ]):
            if typ == "string" and k == "reason":
                data.setdefault(k, "")
                continue
            return None
    return data


def work(role: roles.Role, data: dict, router: Router) -> tuple[dict, dict]:
    """The agent loop. Returns (output, context the reviewer checks against)."""
    context = {"input": data, "tool_results": []}
    messages = [
        {"role": "system", "content": role.system},
        {"role": "user", "content": role.render_input(data)},
    ]
    schemas = tools.schemas(role.tools)
    repaired = False
    for _ in range(role.max_steps):
        reply = router.complete(role.work_models, messages, schemas)
        if reply.tool_calls:
            messages.append({
                "role": "assistant", "content": reply.text or "",
                "tool_calls": [
                    {"id": c.id, "type": "function",
                     "function": {"name": c.name, "arguments": json.dumps(c.args)}}
                    for c in reply.tool_calls
                ],
            })
            for c in reply.tool_calls:
                result = tools.call(c.name, c.args, role.tools)
                context["tool_results"].append(result)
                router.trace.append({"event": "tool", "name": c.name, "args": c.args,
                                     "ok": "error" not in result})
                messages.append({"role": "tool", "tool_call_id": c.id, "content": json.dumps(result)})
            continue
        output = parse_output(reply.text, role.fields)
        if output is not None:
            return output, context
        if repaired:
            break
        # one repair turn: models often wrap JSON in chatter
        repaired = True
        router.trace.append({"event": "repair", "why": "output wasn't the JSON the role asks for"})
        messages.append({"role": "assistant", "content": reply.text})
        messages.append({"role": "user", "content":
                         "That wasn't valid. Return only the JSON object with fields: "
                         + ", ".join(role.fields)})
    raise BadOutput("no usable output after repair" if repaired else "ran out of steps")


def text_of(role: roles.Role, output: dict) -> str:
    if "body" in output:
        return f"{output.get('title', '')}\n\n{output['body']}".strip()
    return output.get("reply", "")


def run(task: dict, worker_id: str | None = None) -> str:
    """Returns the task's new status."""
    with db.tx() as conn:
        emp = conn.execute("SELECT * FROM employees WHERE id = %s", (task["employee_id"],)).fetchone()
    role = roles.load(emp["template"])

    if role.version != emp["template_version"] and not task["is_eval"]:
        # the template on disk changed under a live employee: don't run unproven prompts
        with db.tx() as conn:
            promotion.set_stage(conn, emp["id"], "sandbox",
                                f"template changed to v{role.version}; evals must pass again")
            conn.execute("UPDATE employees SET template_version = %s WHERE id = %s",
                         (role.version, emp["id"]))
            from . import tasks
            tasks.retry_later(conn, task["id"], worker_id, 0, "template changed")
        return "queued"

    stage = "sandbox" if task["is_eval"] else emp["stage"]
    with db.tx() as conn:
        run_id = conn.execute(
            "INSERT INTO runs (task_id, employee_id, stage) VALUES (%s, %s, %s) RETURNING id",
            (task["id"], emp["id"], stage),
        ).fetchone()["id"]

    budget = Budget(emp["id"], role.max_run_usd, role.daily_usd)
    trace = LiveTrace(emp["id"], task["id"])
    router = Router(emp["id"], budget, run_id, trace)
    inp = task["input"]
    who = inp.get("name") or inp.get("tower") or "a task"
    what = inp.get("message") or f"weekly note for {inp.get('tower')}"
    trace.note("start", f"{'Eval: ' if task['is_eval'] else ''}Picked up {who}: \"{what[:90]}\"")
    try:
        output, context = work(role, task["input"], router)
        trace.note("handover", "Draft written; sending it to the Quality Reviewer")
        trace.note("reviewing", f"Checking {role.persona}'s draft", actor="reviewer")
        verdict = reviewer.review(role, output, context, router)
        if verdict["verdict"] == "pass":
            trace.note("passed", f"Passed {role.persona}'s draft", actor="reviewer")
        else:
            why = "; ".join(f"{f['rule']}: {f['detail']}" for f in verdict["findings"])[:160]
            trace.note("blocked", f"{'Blocked' if verdict['verdict'] == 'block' else 'Unsure about'} "
                       f"{role.persona}'s draft: {why}", actor="reviewer")
    except BudgetExceeded as e:
        return _budget_hit(task, worker_id, run_id, router, emp, e)
    except AllModelsFailed as e:
        return _models_down(task, worker_id, run_id, router, emp, e)
    except BadOutput as e:
        return _settle(task, worker_id, run_id, router, None, None, "held", "bad_output", str(e))

    if task["is_eval"] or stage == "sandbox":
        status, outcome = "sandboxed", verdict["verdict"]
    elif output.get("needs_human"):
        status, outcome = "held", "handoff"
    elif verdict["verdict"] != "pass":
        status, outcome = "held", "blocked" if verdict["verdict"] == "block" else "unsure"
    elif stage == "supervised":
        status, outcome = "awaiting_review", "drafted"
    else:
        status, outcome = "sent", "sent"

    def side_effects(conn):
        if outcome in ("blocked", "unsure") and stage in ("supervised", "production"):
            promotion.streak_miss(conn, emp["id"], f"reviewer {outcome} task {task['id']}")
        if status == "sent":
            send(conn, task, role, text_of(role, output))
        if outcome == "handoff":
            raise_alert(conn, f"handoff:{task['id']}",
                        f"{emp['id']} handed task {task['id']} to a person: {output.get('reason', '')}")

    trace.note(outcome, {
        "sandboxed": "Eval done; nothing sent",
        "handoff": f"Handed to a person: {output.get('reason', '')}",
        "blocked": "Held for a person after the reviewer blocked it",
        "unsure": "Held for a person; the reviewer couldn't check it",
        "drafted": "Waiting for your approval",
        "sent": f"Sent to {task['input'].get('email') or role.channel}",
    }.get(status if status == "sandboxed" else outcome, outcome))
    verdict["_tool_results"] = context["tool_results"]
    status = _settle(task, worker_id, run_id, router, output, verdict, status, outcome, None,
                     side_effects)
    if outcome == "blocked" and stage == "production":
        with db.tx() as conn:
            promotion.production_block(conn, emp["id"], role)
    return status


def send(conn, task: dict, role: roles.Role, body: str) -> None:
    to = task["input"].get("email") or role.channel
    conn.execute(
        "INSERT INTO outbox (task_id, channel, to_addr, body) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (task_id) DO NOTHING",
        (task["id"], role.channel, to, body),
    )


def _settle(task, worker_id, run_id, router, output, verdict, status, outcome, error,
            side_effects=None) -> str:
    from . import tasks
    try:
        with db.tx() as conn:
            _write(conn, tasks, task, worker_id, run_id, router, output, verdict, status,
                   outcome, error, side_effects)
    except _LeaseLost:
        # another worker has the task now; everything above rolled back
        log.warning("task %s: lease lost, dropping result", task["id"])
        return "lost"
    return status


def _write(conn, tasks, task, worker_id, run_id, router, output, verdict, status, outcome,
           error, side_effects):
        if task.get("_inline"):
            conn.execute("UPDATE tasks SET status = %s, last_error = %s, updated_at = now()"
                         " WHERE id = %s", (status, error, task["id"]))
        elif not tasks.finish(conn, task["id"], worker_id, status, error):
            raise _LeaseLost()
        if output is not None:
            verdict = dict(verdict)
            results = verdict.pop("_tool_results", [])
            conn.execute(
                "INSERT INTO drafts (task_id, output, review, tool_results) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (task_id) DO UPDATE SET output = excluded.output,"
                " review = excluded.review, tool_results = excluded.tool_results",
                (task["id"], json.dumps(output), json.dumps(verdict), json.dumps(results)),
            )
        conn.execute(
            "UPDATE runs SET finished_at = now(), outcome = %s, error = %s, trace = %s WHERE id = %s",
            (outcome, error, json.dumps(router.trace), run_id),
        )
        if side_effects:
            side_effects(conn)


def _budget_hit(task, worker_id, run_id, router, emp, e: BudgetExceeded) -> str:
    from . import tasks
    with db.tx() as conn:
        conn.execute("UPDATE runs SET finished_at = now(), outcome = 'budget', error = %s,"
                     " trace = %s WHERE id = %s", (str(e), json.dumps(router.trace), run_id))
        if e.scope == "daily":
            promotion.pause(conn, emp["id"], str(e))
            if task.get("_inline"):
                conn.execute("UPDATE tasks SET status='queued', last_error=%s WHERE id=%s",
                             (str(e), task["id"]))
            else:
                tasks.retry_later(conn, task["id"], worker_id, 0, str(e))
            return "queued"
    return _settle(task, worker_id, run_id, router, None, None, "held", "budget", str(e))


def _models_down(task, worker_id, run_id, router, emp, e: AllModelsFailed) -> str:
    from . import tasks
    with db.tx() as conn:
        conn.execute("UPDATE runs SET finished_at = now(), outcome = 'error', error = %s,"
                     " trace = %s WHERE id = %s", (str(e)[:500], json.dumps(router.trace), run_id))
        if task.get("_inline") or task["attempts"] >= MAX_ATTEMPTS:
            raise_alert(conn, f"failed:{task['id']}",
                        f"{emp['id']} task {task['id']} failed: every model is down ({str(e)[:150]})")
            if task.get("_inline"):
                conn.execute("UPDATE tasks SET status='failed', last_error=%s WHERE id=%s",
                             (str(e)[:500], task["id"]))
            else:
                tasks.finish(conn, task["id"], worker_id, "failed", str(e)[:500])
            return "failed"
        delay = 30 * 2 ** (task["attempts"] - 1)
        tasks.retry_later(conn, task["id"], worker_id, delay, str(e)[:500])
    return "queued"
