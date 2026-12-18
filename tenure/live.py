"""Live step-by-step events, so the ops floor can show employees working.

The run trace is a list the harness and router append to. LiveTrace is that list,
plus a row in `events` for every step as it happens. It never raises: losing a
progress line is fine, failing a task over one is not.
"""

import logging

from . import db

log = logging.getLogger("tenure.live")


def emit(actor: str, employee_id: str, task_id: int | None, kind: str, text: str) -> None:
    try:
        with db.tx() as conn:
            conn.execute(
                "INSERT INTO events (actor, employee_id, task_id, kind, text) VALUES (%s, %s, %s, %s, %s)",
                (actor, employee_id, task_id, kind, text[:300]),
            )
    except Exception:
        log.exception("couldn't record event")


def short(model: str) -> str:
    return model.split("/")[-1]


TOOL_TEXT = {
    "search_listings": "Looking up listings at {tower}",
    "building_facts": "Checking building facts for {tower}",
    "recent_sales": "Pulling recent sales at {tower}",
}


class LiveTrace(list):
    def __init__(self, employee_id: str, task_id: int | None):
        super().__init__()
        self.employee_id, self.task_id = employee_id, task_id

    def note(self, kind: str, text: str, actor: str | None = None) -> None:
        emit(actor or self.employee_id, self.employee_id, self.task_id, kind, text)

    def append(self, t: dict) -> None:
        super().append(t)
        ev = t["event"]
        actor = "reviewer" if t.get("purpose") == "review" else self.employee_id
        if ev == "tool":
            text = TOOL_TEXT.get(t["name"], t["name"]).format(tower=t["args"].get("tower", ""))
            self.note("tool", text + ("" if t["ok"] else " (not found)"))
        elif ev == "error":
            extra = ", taking it out of rotation for a minute" if t.get("breaker") else ""
            self.note("fallback", f"{short(t['model'])} failed{extra}; trying the next model")
        elif ev == "429":
            self.note("fallback", f"{short(t['model'])} is rate limited; trying the next model")
        elif ev == "skip":
            self.note("fallback", f"Skipping {short(t['model'])}: {t['why']}")
        elif ev == "repair":
            self.note("repair", "The draft came back malformed; asking for it again", actor)
