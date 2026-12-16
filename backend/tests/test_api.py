"""HTTP API tests through FastAPI's TestClient (worker disabled; runs are drained synchronously)."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from conftest import EXAMPLES
from app.main import create_app
from app.persistence.database import db_session
from app.persistence.models import Task, WorkflowRun
from app.runtime.engine import drain


@pytest.fixture(scope="module")
def client():
    with TestClient(create_app()) as c:
        yield c


def _login(client, username):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": "ChangeMe!123"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _drain(task_id):
    for _ in range(10):
        with db_session() as db:
            t = db.get(Task, task_id)
            run = db.get(WorkflowRun, t.current_run_id) if t.current_run_id else None
            if run is None or not run.wake_requested:
                return
            rid = run.id
        drain(rid)


def test_health(client):
    assert client.get("/api/v1/health/live").json() == {"status": "ok"}
    r = client.get("/api/v1/health/ready")
    assert r.status_code == 200 and r.json()["checks"]["database"]["ok"]


def test_login_failure_and_auth_required(client):
    assert client.post("/api/v1/auth/login", json={"username": "ops", "password": "wrong"}).status_code == 401
    assert client.get("/api/v1/conversations").status_code == 401
    assert client.get("/api/v1/conversations", headers={"Authorization": "Bearer garbage"}).status_code == 401


def test_me_has_no_secrets(client):
    h = _login(client, "ops")
    me = client.get("/api/v1/auth/me", headers=h).json()
    assert me["username"] == "ops" and "password_hash" not in me


def test_full_booking_over_http(client):
    h = _login(client, "ops")
    r = client.post("/api/v1/messages", headers=h,
                    json={"text": "Book a bouquet of 14 red roses for tomorrow delivered to 6 St Marks Road, Bengaluru"})
    assert r.status_code == 200, r.text
    tid = r.json()["task_id"]
    b = client.get(f"/api/v1/tasks/{tid}", headers=h).json()
    assert b["task"]["state"] == "PLAN_READY"
    assert b["contract"]["side_effect_policy"]["allow_external_writes"] is True
    assert any(n["node_type"] == "approval" for n in b["workflow"]["graph"]["nodes"])
    assert client.post(f"/api/v1/tasks/{tid}/run", headers=h).status_code == 200
    _drain(tid)
    b = client.get(f"/api/v1/tasks/{tid}", headers=h).json()
    assert b["task"]["state"] == "AWAITING_APPROVAL"
    appr = [a for a in b["approvals"] if a["status"] == "pending"][0]
    # another tenant cannot see or decide it
    hg = _login(client, "globex")
    assert client.get(f"/api/v1/tasks/{tid}", headers=hg).status_code == 404
    assert client.post(f"/api/v1/tasks/{tid}/approvals/{appr['id']}/approve", headers=hg, json={}).status_code == 404
    r = client.post(f"/api/v1/tasks/{tid}/approvals/{appr['id']}/approve", headers=h, json={"note": "ok"})
    assert r.status_code == 200, r.text
    _drain(tid)
    b = client.get(f"/api/v1/tasks/{tid}", headers=h).json()
    assert b["task"]["final_status"] == "VERIFIED_SUCCESS"
    assert b["evidence"] and all(e["verification_status"] for e in b["evidence"])
    ev = client.get(f"/api/v1/tasks/{tid}/events", headers=h).json()
    assert any(e["type"] == "approval.requested" or e["type"].startswith("approval") for e in ev)


def test_upload_and_extract_over_http(client):
    h = _login(client, "ops")
    path = EXAMPLES / "logistics_extraction" / "shipment_request_complete.txt"
    r = client.post("/api/v1/files", headers=h, files={"file": (path.name, path.read_bytes(), "text/plain")})
    assert r.status_code == 200, r.text
    aid = r.json()["artifact_id"]
    r = client.post("/api/v1/messages", headers=h, json={"text": "Extract the shipment details", "attachment_ids": [aid]})
    tid = r.json()["task_id"]
    _drain(tid)
    b = client.get(f"/api/v1/tasks/{tid}", headers=h).json()
    assert b["task"]["state"] == "COMPLETED"
    # other user in same tenant cannot download it
    hv = _login(client, "viewer")
    assert client.get(f"/api/v1/files/{aid}/download", headers=hv).status_code in (403, 404)
    assert client.get(f"/api/v1/files/{aid}/download", headers=h).status_code == 200


def test_upload_rejects_executable(client):
    h = _login(client, "ops")
    r = client.post("/api/v1/files", headers=h, files={"file": ("x.exe", b"MZ\x90\x00", "application/octet-stream")})
    assert r.status_code == 422
    assert r.json()["error"]["code"]


def test_admin_endpoints_require_permissions(client):
    hv = _login(client, "viewer")
    assert client.get("/api/v1/audit", headers=hv).status_code == 403
    assert client.get("/api/v1/models/profiles", headers=hv).status_code == 403
    ha = _login(client, "admin")
    profiles = client.get("/api/v1/models/profiles", headers=ha).json()
    assert profiles and all("api_key" not in str(p).lower() or p.get("secret_ref") for p in profiles)
    assert client.get("/api/v1/audit", headers=ha).status_code == 200
    caps = client.get("/api/v1/capabilities", headers=ha).json()
    assert len(caps) >= 17


def test_knowledge_collections_visibility(client):
    ha = _login(client, "archivist")
    cols = {c["id"]: c for c in client.get("/api/v1/knowledge/collections", headers=ha).json()}
    assert cols["ess_archive"]["accessible"] and not cols["hss_charts"]["accessible"]
    assert "globex_archive" not in cols
    assert client.post("/api/v1/knowledge/collections/hss_charts/search", headers=ha,
                       json={"query": "HbA1c"}).status_code == 403
