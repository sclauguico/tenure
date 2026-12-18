"""Turn an approved role template into a working employee.

check the template -> create (or re-version) the employee in the sandbox -> run its
evals -> promote to supervised if they pass. A new hire costs one eval run.
"""

from . import db, evals, promotion, roles


class TemplateError(Exception):
    pass


def hire(template: str, employee_id: str | None = None) -> dict:
    role = roles.load(template)
    problems = roles.problems(role)
    if problems:
        raise TemplateError("; ".join(problems))
    employee_id = employee_id or role.id
    with db.tx() as conn:
        emp = conn.execute(
            "SELECT * FROM employees WHERE id = %s FOR UPDATE", (employee_id,)
        ).fetchone()
        if emp is None:
            conn.execute(
                "INSERT INTO employees (id, template, template_version) VALUES (%s, %s, %s)",
                (employee_id, template, role.version),
            )
            conn.execute(
                "INSERT INTO stage_events (employee_id, to_stage, reason)"
                " VALUES (%s, 'sandbox', %s)",
                (employee_id, f"hired from {template} v{role.version}"),
            )
        elif emp["template_version"] != role.version:
            promotion.set_stage(conn, employee_id, "sandbox",
                                f"template updated to v{role.version}")
            conn.execute(
                "UPDATE employees SET template_version = %s WHERE id = %s",
                (role.version, employee_id),
            )
    return evals.run(employee_id)
