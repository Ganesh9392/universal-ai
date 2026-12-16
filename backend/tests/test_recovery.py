"""Failure handling: crash after external commit, transient retries, idempotent connector writes, approvals."""
import pytest
from sqlalchemy import func, select

from app.core.exceptions import AuthorizationError, NotFoundError
from app.integrations.booking import sandbox
from app.persistence.database import db_session
from app.persistence.models import ApprovalRequest, RetryRecord, SandboxBooking, Task
from app.runtime import engine


def _count() -> int:
    with db_session() as db:
        return db.scalar(select(func.count()).select_from(SandboxBooking))


def _ready_for_approval(flow, text="Book a bouquet of 15 pink roses for tomorrow delivered to 3 Lavelle Road, Bengaluru"):
    f = flow("usr_ops").say(text)
    f.run_plan()
    assert f.task.state == "AWAITING_APPROVAL", f.last()
    return f


def test_crash_after_external_commit_reconciles_without_duplicate(flow):
    f = _ready_for_approval(flow)
    before = _count()
    sandbox.FAULTS["create"] = ["crash_after_commit"]
    try:
        with pytest.raises(engine.WorkerCrash):
            f.approve()
    finally:
        sandbox.FAULTS.clear()
    assert _count() == before + 1  # the external system has the booking; the run does not know yet
    assert f.task_id in {t for t in [f.task_id]}
    recovered = engine.recover_runs(force=True)
    with db_session() as db:
        run_id = db.get(Task, f.task_id).current_run_id
    assert run_id in recovered
    f.drain()
    assert f.task.final_status == "VERIFIED_SUCCESS", f.last()
    assert _count() == before + 1, "recovery must reconcile, not create a duplicate booking"
    assert f.output_of("booking.create")["booking_confirmation"].get("reconciled") is True


def test_transient_search_failure_is_retried(flow):
    sandbox.FAULTS["search"] = ["transient"]
    try:
        f = _ready_for_approval(flow, "Book a bouquet of 8 red roses for tomorrow delivered to 7 Residency Road, "
                                      "Bengaluru")
    finally:
        sandbox.FAULTS.clear()
    with db_session() as db:
        run_id = db.get(Task, f.task_id).current_run_id
        assert db.scalar(select(func.count()).select_from(RetryRecord).where(RetryRecord.run_id == run_id)) == 1


def test_connector_create_is_idempotent():
    with db_session() as db:
        from datetime import date, timedelta

        from app.capabilities.handlers.booking import _connector_params
        conn = sandbox.get_connector("florist")
        params = _connector_params("florist", {"product": "roses", "color": "red", "quantity": 5,
                                               "delivery_city": "Bengaluru", "delivery_address": "x",
                                               "delivery_date": (date.today() + timedelta(days=5)).isoformat()})
        offers = conn.search(db, "florist", params, "org_acme")
        offer = (offers.get("offers") or [None])[0]
        if offer is None:
            pytest.skip("no sandbox offer available")
        a = conn.create(db, "florist", offer, params, "idem-test-1", "org_acme")
        b = conn.create(db, "florist", offer, params, "idem-test-1", "org_acme")
        assert a["booking_id"] == b["booking_id"]
        assert db.scalar(select(func.count()).select_from(SandboxBooking)
                         .where(SandboxBooking.idempotency_key == "idem-test-1")) == 1


def test_only_authorized_users_can_decide_approval(flow):
    f = _ready_for_approval(flow, "Book a bouquet of 6 white roses for tomorrow delivered to 2 Cubbon Road, Bengaluru")
    from app.identity.principal import load_principal
    with db_session() as db:
        t = db.get(Task, f.task_id)
        a = db.scalars(select(ApprovalRequest).where(ApprovalRequest.run_id == t.current_run_id)).one()
        for user in ("usr_view", "usr_globex"):
            with pytest.raises((AuthorizationError, NotFoundError)):
                engine.decide_approval(db, load_principal(db, user), t.current_run_id, a.id, True, "no")
    assert f.task.state == "AWAITING_APPROVAL"


def test_cancel_run_while_awaiting_approval(flow):
    f = _ready_for_approval(flow, "Book a bouquet of 9 red roses for tomorrow delivered to 4 Infantry Road, Bengaluru")
    before = _count()
    from app.identity.principal import load_principal
    with db_session() as db:
        t = db.get(Task, f.task_id)
        engine.cancel_run(db, load_principal(db, "usr_ops"), t.current_run_id)
    f.drain()
    assert f.task.state == "CANCELLED"
    assert _count() == before
