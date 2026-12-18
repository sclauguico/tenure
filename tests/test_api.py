import base64

from fastapi.testclient import TestClient

from tenure.api import app
from tenure.worker import Worker

from .helpers import employee, one

client = TestClient(app)
BEARER = {"Authorization": "Bearer test-admin"}
BASIC = {"Authorization": "Basic " + base64.b64encode(b"admin:test-admin").decode()}
INQ = {"id": "abc", "name": "Mara Quinn", "email": "mara@example.com", "tower": "The Aldermere",
       "message": "What 3 bedrooms do you have?"}


def test_inbound_needs_the_token(concierge):
    assert client.post("/inbound/concierge", json=INQ).status_code == 401


def test_inbound_is_idempotent(concierge):
    a = client.post("/inbound/concierge", json=INQ, headers=BEARER).json()
    b = client.post("/inbound/concierge", json=INQ, headers=BEARER).json()
    assert a["status"] == "accepted" and b == {"task_id": a["task_id"], "status": "duplicate"}


def test_unknown_employee(concierge):
    assert client.post("/inbound/nobody", json=INQ, headers=BEARER).status_code == 404


def test_ops_needs_basic_auth(concierge):
    for path in ("/ops", "/ops/review", "/ops/feed"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=BASIC).status_code == 200


def test_approve_from_the_ops_page(concierge):
    task_id = client.post("/inbound/concierge", json=INQ, headers=BEARER).json()["task_id"]
    Worker("w1").tick()
    page = client.get("/ops/review", headers=BASIC).text
    assert "62A" in page and "Needs approval" in page
    r = client.post(f"/ops/tasks/{task_id}/decide", data={"action": "approve", "text": ""},
                    headers=BASIC, follow_redirects=False)
    assert r.status_code == 303 and "Streak+is+now+1" in r.headers["location"].replace("%20", "+")
    assert one("SELECT count(*) AS n FROM outbox")["n"] == 1
    assert employee()["streak"] == 1


def test_draft_text_is_escaped(concierge):
    evil = dict(INQ, id="x2", message="<img src=x onerror=alert(1)> do you have 3 beds?")
    client.post("/inbound/concierge", json=evil, headers=BEARER)
    Worker("w1").tick()
    page = client.get("/ops/review", headers=BASIC).text
    assert "<img src=x" not in page and "&lt;img src=x" in page
