import hmac
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from . import db, floor, ops, tasks
from .config import settings


@asynccontextmanager
async def lifespan(_app):
    db.migrate()
    yield


app = FastAPI(title="tenure", lifespan=lifespan)
app.include_router(ops.router)
app.include_router(floor.router)


def admin(authorization: str = Header("")):
    if not hmac.compare_digest(authorization, f"Bearer {settings.admin_token}"):
        raise HTTPException(401)


class Inquiry(BaseModel):
    id: str
    name: str
    email: str
    tower: str = ""
    message: str


@app.post("/inbound/{employee_id}", status_code=202, dependencies=[Depends(admin)])
def inbound(employee_id: str, body: Inquiry):
    with db.tx() as conn:
        if not conn.execute("SELECT 1 FROM employees WHERE id = %s", (employee_id,)).fetchone():
            raise HTTPException(404, "no such employee")
        task_id, new = tasks.enqueue(conn, employee_id, f"inbound:{employee_id}:{body.id}",
                                     body.model_dump())
    return {"task_id": task_id, "status": "accepted" if new else "duplicate"}


@app.get("/healthz")
def healthz():
    with db.tx() as conn:
        conn.execute("SELECT 1")
    return {"ok": True}


@app.get("/status", dependencies=[Depends(admin)])
def status():
    with db.tx() as conn:
        return {
            "employees": conn.execute(
                "SELECT id, template, template_version, stage, streak, note FROM employees ORDER BY id"
            ).fetchall(),
            "tasks": {r["status"]: r["n"] for r in conn.execute(
                "SELECT status, count(*) AS n FROM tasks WHERE NOT is_eval GROUP BY status"
            ).fetchall()},
            "open_alerts": conn.execute(
                "SELECT key, message, first_at FROM alerts WHERE resolved_at IS NULL"
            ).fetchall(),
        }
