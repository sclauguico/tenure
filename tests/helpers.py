from tenure import db, harness, tasks

N = 0


def inquiry(**kw):
    global N
    N += 1
    data = {"name": "Mara Quinn", "email": "mara@example.com", "tower": "The Aldermere",
            "message": "What 3 bedrooms do you have at the Aldermere?"}
    data.update(kw)
    return data


def submit(employee="concierge", **kw) -> int:
    global N
    N += 1
    with db.tx() as conn:
        task_id, _ = tasks.enqueue(conn, employee, f"t:{N}", inquiry(**kw))
    return task_id


def run_next(worker="w1") -> tuple[int, str]:
    with db.tx() as conn:
        task = tasks.claim(conn, worker)
    assert task, "nothing to claim"
    return task["id"], harness.run(task, worker)


def one(sql, *args):
    with db.tx() as conn:
        return conn.execute(sql, args).fetchone()


def employee(emp="concierge"):
    return one("SELECT * FROM employees WHERE id = %s", emp)


def set_stage(emp, stage):
    with db.tx() as conn:
        conn.execute("UPDATE employees SET stage = %s WHERE id = %s", (stage, emp))
