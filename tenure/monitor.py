"""Health checks. Run every minute (cron, systemd timer, or `tenure monitor --loop`).

Each check raises an alert when something is wrong and resolves it when it isn't, so
an alert channel only hears about changes.
"""

from . import db, roles
from .alerts import raise_alert, resolve

BACKLOG_S = 300
WAITING_ON_PERSON_S = 1800
SPEND_WARN = 0.8


def check() -> list[str]:
    fired = []

    def flag(conn, key, bad, message):
        if bad:
            if raise_alert(conn, key, message):
                fired.append(message)
        else:
            resolve(conn, key)

    with db.tx() as conn:
        q = conn.execute(
            "SELECT count(*) AS n, extract(epoch FROM now() - min(run_after)) AS oldest"
            " FROM tasks WHERE status = 'queued' AND run_after <= now()"
        ).fetchone()
        live = conn.execute(
            "SELECT count(*) AS n FROM heartbeats WHERE at > now() - interval '90 seconds'"
        ).fetchone()["n"]
        conn.execute("DELETE FROM heartbeats WHERE at < now() - interval '10 minutes'")
        flag(conn, "no-workers", q["n"] and not live,
             f"no workers running and {q['n']} tasks waiting")
        flag(conn, "backlog", (q["oldest"] or 0) > BACKLOG_S,
             f"oldest queued task has waited {int(q['oldest'] or 0)}s")

        waiting = conn.execute(
            "SELECT count(*) AS n FROM tasks WHERE status IN ('awaiting_review', 'held')"
            " AND updated_at < now() - make_interval(secs => %s)", (WAITING_ON_PERSON_S,)
        ).fetchone()["n"]
        flag(conn, "waiting-on-person", waiting,
             f"{waiting} drafts have been waiting for a person over 30 minutes")

        for b in conn.execute("SELECT model, open_until > now() AS open FROM breakers").fetchall():
            flag(conn, f"breaker:{b['model']}", b["open"],
                 f"{b['model']} keeps failing; its traffic is going to the next model")

        for emp in conn.execute("SELECT id, template FROM employees").fetchall():
            role = roles.load(emp["template"])
            spent = conn.execute(
                "SELECT coalesce(sum(cost_usd), 0) AS s FROM model_calls"
                " WHERE employee_id = %s AND at >= date_trunc('day', now())", (emp["id"],)
            ).fetchone()["s"]
            flag(conn, f"spend:{emp['id']}", float(spent) >= SPEND_WARN * role.daily_usd,
                 f"{emp['id']} has spent ${float(spent):.2f} of its ${role.daily_usd:.2f} daily limit")

            r = conn.execute(
                "SELECT count(*) AS n, count(*) FILTER (WHERE outcome = 'error') AS bad FROM runs"
                " WHERE employee_id = %s AND started_at > now() - interval '30 minutes'",
                (emp["id"],),
            ).fetchone()
            flag(conn, f"errors:{emp['id']}", r["n"] >= 4 and r["bad"] / r["n"] > 0.5,
                 f"{emp['id']}: {r['bad']} of its last {r['n']} runs failed")
    return fired
