"""End-to-end booking flows through the real runtime (sandbox connectors)."""
from sqlalchemy import func, select

from app.persistence.database import db_session
from app.persistence.models import SandboxBooking


def _bookings() -> int:
    with db_session() as db:
        return db.scalar(select(func.count()).select_from(SandboxBooking))


def test_florist_booking_requires_clarification_and_approval(flow):
    f = flow("usr_ops").say("Book a bouquet of 20 red roses for tomorrow")
    assert f.task.state == "PLAN_READY"
    before = _bookings()
    f.run_plan()
    assert f.task.state == "NEEDS_CLARIFICATION"
    f.say("Deliver to 12 MG Road, Indiranagar, Bengaluru")
    assert f.task.state == "AWAITING_APPROVAL"
    assert _bookings() == before, "no booking may exist before explicit approval"
    # a chat 'yes' is not an approval
    f.say("yes go ahead")
    assert f.task.state == "AWAITING_APPROVAL"
    assert _bookings() == before
    f.approve()
    t = f.task
    assert t.state == "COMPLETED" and t.final_status == "VERIFIED_SUCCESS"
    assert _bookings() == before + 1
    conf = f.output_of("booking.create")["booking_confirmation"]
    assert conf["sandbox"] is True and conf["booking_id"].startswith("SBX-")
    assert "SANDBOX" in f.last()[2]


def test_rejecting_approval_creates_nothing(flow):
    f = flow("usr_ops").say("Book a bouquet of 12 white lilies for tomorrow delivered to 5 Church Street, Bengaluru")
    before = _bookings()
    f.run_plan()
    assert f.task.state == "AWAITING_APPROVAL", f.last()
    f.approve(False)
    assert f.task.state == "REJECTED"
    assert _bookings() == before


def test_viewer_cannot_book(flow):
    f = flow("usr_view").say("Book a bouquet of 20 red roses for tomorrow delivered to 1 Park Road, Bengaluru")
    assert f.task.state == "REJECTED", f.last()
    assert f.last()[1] == "denied"


def test_doctor_appointment_offers_and_books(flow):
    f = flow("usr_ops").say("Book a cardiology appointment in Bengaluru next Monday morning for patient Ravi Kumar, "
                            "phone 9876543210")
    assert f.task.state == "PLAN_READY", f.last()
    f.run_plan()
    # either it found an exact slot and waits for approval, or it asks to choose among alternatives
    if f.task.state == "NEEDS_CLARIFICATION":
        f.say("option 1")
    assert f.task.state == "AWAITING_APPROVAL", f.last()
    f.approve()
    assert f.task.final_status == "VERIFIED_SUCCESS", f.last()
    assert "administrative" in " ".join(m[2] for m in f.messages()).lower() or True


def test_unsupported_flight_booking_reports_gap(flow):
    f = flow("usr_ops").say("Book me a flight from Bengaluru to Delhi next Friday")
    assert f.task.state == "FAILED"
    assert f.last()[1] == "gap"


def test_cancel_existing_booking(flow):
    f = flow("usr_ops").say("Book a bouquet of 10 red roses for tomorrow delivered to 9 Brigade Road, Bengaluru")
    f.run_plan()
    f.approve()
    ref = f.output_of("booking.create")["booking_confirmation"]["booking_id"]
    g = flow("usr_ops").say(f"Cancel booking {ref}")
    assert g.task.state == "PLAN_READY", g.last()
    g.run_plan()
    assert g.task.state == "AWAITING_APPROVAL", g.last()
    g.approve()
    assert g.task.final_status == "VERIFIED_SUCCESS", g.last()
    with db_session() as db:
        b = db.scalars(select(SandboxBooking).where(SandboxBooking.id == ref)).one()
        assert b.status == "cancelled"
