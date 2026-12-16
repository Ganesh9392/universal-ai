"""Security-relevant unit tests: uploads, storage keys, tenant isolation, manifests, plan tampering, model routing."""
import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.capabilities.registry import parse_manifest
from app.contracts.workflow_ir import WorkflowGraph
from app.core.exceptions import AuthorizationError, InvalidInputError, NotFoundError
from app.files.processing import safe_filename, validate_upload
from app.identity.principal import load_principal
from app.integrations.storage import LocalObjectStore
from app.intelligence.model_gateway import candidate_routes
from app.persistence.database import db_session

MANIFESTS = Path(__file__).resolve().parents[1] / "app" / "capabilities" / "manifests"


# ------------------------------------------------------------------ uploads & storage
def test_rejects_disallowed_extension():
    with pytest.raises(InvalidInputError):
        validate_upload("payload.exe", b"MZ\x90\x00", 1000)


def test_rejects_spoofed_pdf():
    with pytest.raises(InvalidInputError):
        validate_upload("report.pdf", b"not a pdf at all", 1000)


def test_rejects_oversized_upload():
    with pytest.raises(InvalidInputError):
        validate_upload("a.txt", b"x" * 2000, 1000)


def test_safe_filename_strips_paths():
    name = safe_filename("../../etc/passwd")
    assert "/" not in name and "\\" not in name and ".." not in name


def test_storage_rejects_traversal(tmp_path):
    store = LocalObjectStore(str(tmp_path))
    for key in ("../escape", "uploads/../../x", "/abs/path", "uploads/a b"):
        with pytest.raises(ValueError):
            store.put(key, b"x", "text/plain")


def test_artifact_not_visible_across_tenants(flow):
    from app.files.service import get_artifact_checked, store_upload
    with db_session() as db:
        art = store_upload(db, load_principal(db, "usr_ops"), "note.txt", b"hello world")
        aid = art.id
    with db_session() as db:
        with pytest.raises(NotFoundError):
            get_artifact_checked(db, load_principal(db, "usr_globex"), aid)
        with pytest.raises((NotFoundError, AuthorizationError)):  # same tenant, other user without audit.read
            get_artifact_checked(db, load_principal(db, "usr_view"), aid)


# ------------------------------------------------------------------ capability manifests
def _manifest(name: str) -> dict:
    return json.loads((MANIFESTS / name).read_text(encoding="utf-8"))


def test_external_write_without_approval_is_rejected():
    raw = _manifest("booking.create.json")
    raw["approval"] = "none"
    with pytest.raises(Exception):
        parse_manifest(raw)


def test_non_idempotent_write_cannot_safe_retry():
    raw = _manifest("booking.create.json")
    raw["idempotent"] = False
    raw["execution"]["retry"]["strategy"] = "safe_retry"
    with pytest.raises(Exception):
        parse_manifest(raw)


def test_manifest_cannot_name_arbitrary_handler(flow):
    from app.capabilities.registry import register
    raw = _manifest("knowledge.answer.json")
    raw["id"], raw["handler"] = "custom.evil", "os.system"
    with db_session() as db:
        with pytest.raises(Exception):
            register(db, raw, "usr_admin")


# ------------------------------------------------------------------ plan tampering
def test_edited_plan_removing_approval_gate_is_rejected(flow):
    from app.core.exceptions import CompilationError
    from app.persistence.models import Task, WorkflowVersion
    from app.tasks.service import save_edited_plan
    f = flow("usr_ops").say("Book a bouquet of 11 red roses for tomorrow delivered to 8 Hosur Road, Bengaluru")
    assert f.task.state == "PLAN_READY"
    with db_session() as db:
        t = db.get(Task, f.task_id)
        graph = WorkflowGraph.model_validate(db.get(WorkflowVersion, t.current_workflow_row).graph)
        body = graph.model_dump(mode="json")
        body["nodes"] = [n for n in body["nodes"] if n["node_type"] != "approval"]
        for n in body["nodes"]:
            n["dependencies"] = [d for d in n["dependencies"] if not d.startswith("a_")]
        with pytest.raises(CompilationError):
            save_edited_plan(db, load_principal(db, "usr_ops"), t, body)


def test_edited_plan_with_unpublished_capability_is_rejected(flow):
    from app.core.exceptions import CompilationError
    from app.persistence.models import Task, WorkflowVersion
    from app.tasks.service import save_edited_plan
    f = flow("usr_ops").say("Book a bouquet of 13 red roses for tomorrow delivered to 9 Hosur Road, Bengaluru")
    with db_session() as db:
        t = db.get(Task, f.task_id)
        body = db.get(WorkflowVersion, t.current_workflow_row).graph
        body = json.loads(json.dumps(body))
        body["nodes"][0]["capability_id"] = "shell.exec"
        with pytest.raises(CompilationError):
            save_edited_plan(db, load_principal(db, "usr_ops"), t, body)


# ------------------------------------------------------------------ model routing
def test_restricted_data_never_routes_to_external_llm():
    with db_session() as db:
        routes, skipped = candidate_routes(db, "extraction", "restricted")
        names = [r.profile.provider for r in routes]
        assert "anthropic" not in names
        assert any("not approved for restricted" in s["reason"] for s in skipped)
