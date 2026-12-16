"""SANDBOX booking connector (florist, clinic, freight).

This is a simulated source system backed by the sandbox_* tables. Every response carries ``sandbox: True`` and
the UI labels results as sandbox bookings. Nothing here contacts a real florist, clinic or carrier.

The connector behaves like a real one where it matters for the platform:
  * capacity is reserved atomically (no overbooking),
  * create is idempotent per idempotency key (retries never double-book),
  * bookings can be read back independently for verification,
  * failures can be injected (``FAULTS``) to exercise retry, reconciliation and recovery paths in tests.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any, Protocol

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import BusinessRuleError, NotFoundError, TransientError
from app.core.util import utcnow
from app.persistence.models import SandboxBooking, SandboxItem, SandboxSlot

CONNECTOR_NAME = "sandbox-booking-v1"

# Test hook: {"create": ["transient", "crash_after_commit"], "search": ["transient"]}; consumed FIFO.
FAULTS: dict[str, list[str]] = {}


class SimulatedCrash(Exception):
    """Simulates the worker dying after the external side effect happened but before the platform recorded it."""


class BookingConnector(Protocol):
    name: str
    sandbox: bool

    def search(self, db: Session, domain: str, params: dict, org_id: str) -> dict: ...
    def create(self, db: Session, domain: str, offer: dict, params: dict, idempotency_key: str, org_id: str) -> dict: ...
    def get(self, db: Session, booking_id: str, org_id: str) -> dict | None: ...
    def find_by_idempotency_key(self, db: Session, key: str, org_id: str) -> dict | None: ...
    def cancel(self, db: Session, booking_id: str, org_id: str) -> dict: ...
    def reschedule(self, db: Session, booking_id: str, new_date: str, new_time: str | None, org_id: str) -> dict: ...


def _fault(op: str) -> str | None:
    q = FAULTS.get(op)
    return q.pop(0) if q else None


class SandboxBookingConnector:
    name = CONNECTOR_NAME
    sandbox = True

    # -------------------------------------------------------------- search
    def search(self, db: Session, domain: str, params: dict, org_id: str) -> dict:
        if _fault("search") == "transient":
            raise TransientError("Sandbox connector temporarily unavailable (injected fault)")
        items = db.scalars(select(SandboxItem).where(SandboxItem.domain == domain)).all()
        matcher = {"florist": self._match_florist, "clinic": self._match_clinic, "freight": self._match_freight}.get(domain)
        if matcher is None:
            raise BusinessRuleError(f"Sandbox connector has no '{domain}' catalog")
        eligible, reasons = [], []
        for it in items:
            ok, why = matcher(it, params)
            (eligible.append(it) if ok else reasons.append(why))
        want = date.fromisoformat(params["_date"])
        exact, alternatives = [], []
        for it in eligible:
            slots = db.scalars(select(SandboxSlot).where(SandboxSlot.item_id == it.id,
                                                         SandboxSlot.slot_date >= want - timedelta(days=3),
                                                         SandboxSlot.slot_date <= want + timedelta(days=7))
                               .order_by(SandboxSlot.slot_date, SandboxSlot.slot_time)).all()
            for s in slots:
                need = params.get("_units", 1)
                if s.capacity - s.booked < need:
                    continue
                offer = self._offer(it, s, params)
                (exact if s.slot_date == want else alternatives).append(offer)
        pref_time = params.get("_time")
        if pref_time:
            exact.sort(key=lambda o: abs(_minutes(o["time"]) - _minutes(pref_time)) if o["time"] else 0)
        alternatives.sort(key=lambda o: (abs((date.fromisoformat(o["date"]) - want).days), o["price_total"] or 0))
        return {"offers": exact, "alternatives": alternatives[:6], "eligible_items": len(eligible),
                "unmatched_reasons": sorted(set(reasons))[:5], "sandbox": True, "connector": self.name}

    def _offer(self, it: SandboxItem, s: SandboxSlot, params: dict) -> dict:
        units = params.get("quantity") or 1 if it.attributes.get("price_unit") == "stem" else 1
        return {"offer_id": s.id, "item_id": it.id, "name": it.name, "city": it.city, "date": s.slot_date.isoformat(),
                "time": s.slot_time, "available": s.capacity - s.booked,
                "price_total": round((it.price or 0) * units, 2) if it.price is not None else None,
                "currency": it.currency, "attributes": it.attributes, "sandbox": True}

    @staticmethod
    def _match_florist(it: SandboxItem, p: dict) -> tuple[bool, str]:
        a = it.attributes
        if a.get("product") != p.get("product"):
            return False, f"product '{p.get('product')}' not offered by {it.name}"
        if p.get("color") and p["color"].lower() not in [c.lower() for c in a.get("colors", [])]:
            return False, f"{p['color']} {p.get('product')} not available"
        if (it.city or "").lower() != (p.get("delivery_city") or "").lower().replace("bangalore", "bengaluru"):
            return False, f"no florist delivering to {p.get('delivery_city')}"
        if p.get("quantity", 0) > a.get("max_stems", 0):
            return False, f"quantity exceeds {a.get('max_stems')} stems"
        return True, ""

    @staticmethod
    def _match_clinic(it: SandboxItem, p: dict) -> tuple[bool, str]:
        if it.attributes.get("specialty") != p.get("specialty"):
            return False, f"no {p.get('specialty')} doctor"
        if (it.city or "").lower() != (p.get("city") or "").lower().replace("bangalore", "bengaluru"):
            return False, f"no {p.get('specialty')} doctor in {p.get('city')}"
        return True, ""

    @staticmethod
    def _match_freight(it: SandboxItem, p: dict) -> tuple[bool, str]:
        a = it.attributes
        lane = [p.get("origin_city", "").lower(), p.get("destination_city", "").lower()]
        if lane not in [[x.lower() for x in ln] for ln in a.get("lanes", [])]:
            return False, f"no carrier on lane {lane[0]} -> {lane[1]}"
        if (p.get("weight_kg") or 0) > a.get("max_weight_kg", 0):
            return False, f"weight exceeds {a.get('max_weight_kg')} kg capacity"
        if p.get("hazardous") and not a.get("hazardous_allowed"):
            return False, "carrier does not accept hazardous cargo"
        if p.get("vehicle_type") and p["vehicle_type"] != a.get("vehicle_type"):
            return False, "vehicle type mismatch"
        return True, ""

    # -------------------------------------------------------------- create (idempotent)
    def create(self, db: Session, domain: str, offer: dict, params: dict, idempotency_key: str, org_id: str) -> dict:
        existing = self.find_by_idempotency_key(db, idempotency_key, org_id)
        if existing:
            return {**existing, "idempotent_replay": True}
        fault = _fault("create")
        if fault == "transient":
            raise TransientError("Sandbox connector timed out before booking (injected fault)")
        units = params.get("_units", 1)
        res = db.execute(update(SandboxSlot).where(SandboxSlot.id == offer["offer_id"],
                                                   SandboxSlot.booked + units <= SandboxSlot.capacity)
                         .values(booked=SandboxSlot.booked + units))
        if res.rowcount != 1:
            raise BusinessRuleError("The selected slot is no longer available", details={"offer_id": offer["offer_id"]})
        booking = SandboxBooking(id="SBX-" + uuid.uuid4().hex[:8].upper(), org_id=org_id, domain=domain,
                                 item_id=offer["item_id"], slot_id=offer["offer_id"], quantity=units,
                                 params={k: v for k, v in params.items() if not k.startswith("_")},
                                 status="confirmed", idempotency_key=idempotency_key,
                                 history=[{"at": utcnow().isoformat(), "event": "created"}])
        db.add(booking)
        try:
            db.flush()
        except IntegrityError:  # concurrent duplicate with same key
            db.rollback()
            again = self.find_by_idempotency_key(db, idempotency_key, org_id)
            if again:
                return {**again, "idempotent_replay": True}
            raise
        if fault == "crash_after_commit":
            db.commit()  # the external system has the booking...
            raise SimulatedCrash("worker crashed after external commit (injected fault)")
        return self._public(db, booking)

    # -------------------------------------------------------------- read-back
    def get(self, db: Session, booking_id: str, org_id: str) -> dict | None:
        b = db.get(SandboxBooking, booking_id)
        if b is None or b.org_id != org_id:
            return None
        return self._public(db, b)

    def find_by_idempotency_key(self, db: Session, key: str, org_id: str) -> dict | None:
        b = db.scalar(select(SandboxBooking).where(SandboxBooking.idempotency_key == key,
                                                   SandboxBooking.org_id == org_id))
        return self._public(db, b) if b else None

    def _public(self, db: Session, b: SandboxBooking) -> dict:
        item = db.get(SandboxItem, b.item_id)
        slot = db.get(SandboxSlot, b.slot_id)
        return {"booking_id": b.id, "status": b.status, "provider_domain": b.domain, "item_id": b.item_id,
                "item_name": item.name if item else None, "city": item.city if item else None,
                "date": slot.slot_date.isoformat() if slot else None, "time": slot.slot_time if slot else None,
                "quantity": b.quantity, "params": b.params, "idempotency_key": b.idempotency_key,
                "price_total": _price(item, b),
                "currency": item.currency if item else None, "history": b.history, "sandbox": True,
                "connector": self.name}

    # -------------------------------------------------------------- changes
    def cancel(self, db: Session, booking_id: str, org_id: str) -> dict:
        b = db.get(SandboxBooking, booking_id)
        if b is None or b.org_id != org_id:
            raise NotFoundError(f"Booking {booking_id} not found in the sandbox system")
        if b.status == "cancelled":
            return {**self._public(db, b), "idempotent_replay": True}
        db.execute(update(SandboxSlot).where(SandboxSlot.id == b.slot_id).values(booked=SandboxSlot.booked - b.quantity))
        b.status = "cancelled"
        b.history = b.history + [{"at": utcnow().isoformat(), "event": "cancelled"}]
        db.flush()
        return self._public(db, b)

    def reschedule(self, db: Session, booking_id: str, new_date: str, new_time: str | None, org_id: str) -> dict:
        b = db.get(SandboxBooking, booking_id)
        if b is None or b.org_id != org_id:
            raise NotFoundError(f"Booking {booking_id} not found in the sandbox system")
        if b.status != "confirmed":
            raise BusinessRuleError(f"Booking {booking_id} is {b.status} and cannot be rescheduled")
        q = select(SandboxSlot).where(SandboxSlot.item_id == b.item_id,
                                      SandboxSlot.slot_date == date.fromisoformat(new_date),
                                      SandboxSlot.booked + b.quantity <= SandboxSlot.capacity)
        if new_time:
            q = q.where(SandboxSlot.slot_time == new_time)
        slot = db.scalars(q.order_by(SandboxSlot.slot_time)).first()
        if slot is None:
            raise BusinessRuleError(f"No availability on {new_date}{' at ' + new_time if new_time else ''}")
        if slot.id == b.slot_id:
            return {**self._public(db, b), "idempotent_replay": True}
        db.execute(update(SandboxSlot).where(SandboxSlot.id == b.slot_id).values(booked=SandboxSlot.booked - b.quantity))
        slot.booked += b.quantity
        old = b.slot_id
        b.slot_id = slot.id
        b.history = b.history + [{"at": utcnow().isoformat(), "event": "rescheduled", "from_slot": old,
                                  "to_slot": slot.id}]
        db.flush()
        return self._public(db, b)


def _price(item: SandboxItem | None, b: SandboxBooking) -> float | None:
    if item is None or item.price is None:
        return None
    stems = (b.params or {}).get("quantity") or 1 if item.attributes.get("price_unit") == "stem" else 1
    return round(item.price * stems, 2)


def _minutes(t: str | None) -> int:
    if not t:
        return 0
    h, m = t.split(":")
    return int(h) * 60 + int(m)


_connector = SandboxBookingConnector()


def get_connector(domain: str) -> BookingConnector:
    """Connector registry. Real connectors would be registered here per domain from configuration."""
    if domain in ("florist", "clinic", "freight"):
        return _connector
    raise BusinessRuleError(f"No booking connector is registered for domain '{domain}'")


def booking_units(domain: str, params: dict[str, Any]) -> int:
    """How much slot capacity a booking consumes (florist slots count bouquets; clinic/freight count 1)."""
    return 1
