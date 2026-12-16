"""Booking capabilities, generic across domains (florist, clinic, freight) via the connector registry.

Safety properties:
  * booking.create / cancel / reschedule have external side effects and run only after a specific approval
    bound to the exact parameters (enforced by the runtime).
  * booking.create is idempotent per idempotency key and reconcilable after a crash.
  * booking.verify independently reads the booking back from the source system; success is never inferred
    from the create response alone.
  * Medical appointments are administrative: no diagnosis, triage or treatment advice is produced.
"""
from __future__ import annotations

from sqlalchemy import select

from app.capabilities.base import CapabilityHandler, ExecutionContext
from app.contracts.evidence import Check, VerificationResult
from app.core.exceptions import BusinessRuleError, NeedsInput
from app.core.util import sha256_of
from app.extraction.engine import extract, get_schema, merge_corrections, questions_for
from app.extraction.normalization import to_date
from app.integrations.booking.sandbox import get_connector
from app.persistence.models import ExternalOperationRecord

DOMAIN_SCHEMA = {"florist": "florist_order", "clinic": "doctor_appointment", "freight": "freight_booking"}
DATE_FIELD = {"florist": "delivery_date", "clinic": "preferred_date", "freight": "pickup_date"}


def _domain(ctx: ExecutionContext) -> str:
    d = ctx.params.get("booking_domain") or ctx.contract.domain
    if d not in DOMAIN_SCHEMA:
        raise BusinessRuleError(f"No booking schema/connector for domain '{d}'")
    return d


def _apply_answers(ctx: ExecutionContext, schema_id: str, rec: dict) -> dict:
    sd = get_schema(schema_id)
    for ans in ctx.clarifications:
        pending = [q["field"] for q in questions_for(sd, rec)] or ctx.params.get("_pending_fields")
        upd = extract(sd, ans["text"], source={"kind": "message", "message_id": ans.get("message_id")},
                      reference_date=to_date(ans.get("at")) or ctx.reference_date, mode="message",
                      pending_fields=pending)
        rec, _ = merge_corrections(sd, rec, upd)
    return rec


class PrepareBookingRequestHandler(CapabilityHandler):
    key = "booking.prepare_request"
    description = "Builds a validated booking request from the user's message or an upstream validated record."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        domain = _domain(ctx)
        sd = get_schema(DOMAIN_SCHEMA[domain])
        src, typ = inputs["source"], inputs.get("source__type")
        policy = inputs.get("policy")
        if policy is not None and not policy["compliant"]:
            blocking = [f["finding"] for f in policy["findings"] if f["severity"] == "blocking"]
            raise BusinessRuleError("Booking blocked by organisational policy: " + " ".join(blocking),
                                    details={"findings": policy["findings"]})
        if typ == "validated_records":
            base = src["records"][0]
            data = {f["name"]: base["data"].get(f["name"]) for f in sd.fields}
            prov = {k: {**v, "status": "derived", "note": "mapped from validated record"}
                    for k, v in base["provenance"].items() if k in data}
            from app.extraction.engine import finalize_record
            rec = finalize_record({"record_id": base["record_id"], "source": base["source"], "data": data,
                                   "provenance": prov, "ambiguous": [], "invalid": [], "method": "mapping"}, sd)
        else:
            rec = extract(sd, src["text"], source={"kind": "message", "message_id": src.get("message_id")},
                          reference_date=to_date(src.get("received_at")) or ctx.reference_date, mode="message")
        rec = _apply_answers(ctx, sd.schema_id, rec)
        qs = questions_for(sd, rec)
        if qs:
            raise NeedsInput("Some booking details are missing.", questions=qs)
        return {"booking_request": {"provider_domain": domain, "params": rec["data"], "schema_id": sd.schema_id,
                                    "provenance": rec["provenance"]}}

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        req = outputs["booking_request"]
        sd = get_schema(req["schema_id"])
        checks = [Check(name=f"required:{f}", passed=req["params"].get(f) not in (None, "", []))
                  for f in sd.required_fields]
        return VerificationResult.from_checks("booking_request_completeness", checks)


def _connector_params(domain: str, params: dict) -> dict:
    p = dict(params)
    p["_date"] = params[DATE_FIELD[domain]]
    p["_time"] = params.get("preferred_time")
    p["_units"] = 1
    return p


class SearchOffersHandler(CapabilityHandler):
    key = "booking.search"
    description = "Searches the domain's booking connector for availability; asks the user to pick alternatives."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        req = inputs["request"]
        domain = req["provider_domain"]
        sd = get_schema(req["schema_id"])
        rec = {"record_id": "req", "source": {"kind": "booking_request"}, "data": dict(req["params"]),
               "provenance": dict(req.get("provenance") or {}), "ambiguous": [], "invalid": [], "method": "request"}
        from app.extraction.engine import finalize_record
        rec = finalize_record(rec, sd)
        ctx.params["_pending_fields"] = [DATE_FIELD[domain]]
        rec = _apply_answers(ctx, sd.schema_id, rec)
        params = rec["data"]
        conn = get_connector(domain)
        res = conn.search(ctx.db, domain, _connector_params(domain, params), ctx.org_id)
        if res["offers"]:
            return {"booking_offers": {"provider_domain": domain, "offers": res["offers"][:10], "sandbox": conn.sandbox,
                                       "connector": conn.name, "params": params, "schema_id": sd.schema_id}}
        if res["alternatives"]:
            alts = sorted({(o["date"], o["time"]) for o in res["alternatives"]})[:6]
            listing = ", ".join(f"{d}{' ' + t if t else ''}" for d, t in alts)
            raise NeedsInput(
                f"No availability on {params[DATE_FIELD[domain]]}.",
                questions=[{"field": DATE_FIELD[domain], "reason": "unavailable",
                            "question": f"Nothing is available on {params[DATE_FIELD[domain]]}. Available "
                                        f"alternatives: {listing}. Which date would you like?",
                            "candidates": [{"value": d, "time": t} for d, t in alts]}])
        reasons = "; ".join(res["unmatched_reasons"]) or "no matching items"
        raise BusinessRuleError(f"No availability found ({reasons}).", details=res)

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        out = outputs["booking_offers"]
        domain = out["provider_domain"]
        want = out["params"][DATE_FIELD[domain]]
        checks = [Check(name="offers_from_connector", passed=all(o.get("sandbox") == out["sandbox"] for o in out["offers"])),
                  Check(name="offers_match_requested_date", passed=all(o["date"] == want for o in out["offers"]))]
        return VerificationResult.from_checks("offer_consistency", checks)


class SelectOfferHandler(CapabilityHandler):
    key = "booking.select"
    description = "Deterministically selects the best offer (requested date, closest time, lowest price)."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        offers = inputs["offers"]
        best = offers["offers"][0]
        return {"booking_selection": {"provider_domain": offers["provider_domain"], "offer": best,
                                      "params": offers["params"], "sandbox": offers["sandbox"],
                                      "selection_reason": "first offer on the requested date (sorted by time "
                                                          "proximity, then price)"}}

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        sel = outputs["booking_selection"]["offer"]["offer_id"]
        return VerificationResult.from_checks("selection_consistency", [
            Check(name="selected_offer_was_offered", passed=sel in {o["offer_id"] for o in inputs["offers"]["offers"]})])


def _record_op(ctx: ExecutionContext, op: str, request: dict) -> ExternalOperationRecord:
    key = ctx.idempotency_key or sha256_of([ctx.run_id, ctx.node_id])[:40]
    rec = ctx.db.scalar(select(ExternalOperationRecord).where(ExternalOperationRecord.idempotency_key == key))
    if rec is None:
        rec = ExternalOperationRecord(id=f"xop_{key[:24]}", run_id=ctx.run_id, node_id=ctx.node_id,
                                      connector="sandbox-booking-v1", operation=op, idempotency_key=key,
                                      request_hash=sha256_of(request), status="started", sandbox=True)
        ctx.db.add(rec)
        ctx.db.flush()
    return rec


class CreateBookingHandler(CapabilityHandler):
    key = "booking.create"
    description = "Creates the booking in the source system (idempotent, reconcilable, compensatable)."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        sel = inputs["selection"]
        domain = sel["provider_domain"]
        op = _record_op(ctx, "create", sel)
        conn = get_connector(domain)
        booking = conn.create(ctx.db, domain, sel["offer"], _connector_params(domain, sel["params"]),
                              op.idempotency_key, ctx.org_id)
        op.status, op.external_id, op.response = "succeeded", booking["booking_id"], {
            "status": booking["status"], "date": booking["date"]}
        return {"booking_confirmation": booking}

    def reconcile(self, ctx: ExecutionContext, inputs: dict) -> dict | None:
        sel = inputs["selection"]
        found = get_connector(sel["provider_domain"]).find_by_idempotency_key(ctx.db, ctx.idempotency_key, ctx.org_id)
        if found:
            op = _record_op(ctx, "create", sel)
            op.status, op.external_id = "reconciled", found["booking_id"]
            return {"booking_confirmation": {**found, "reconciled": True}}
        return None

    def compensate(self, ctx: ExecutionContext, outputs: dict) -> dict | None:
        b = outputs["booking_confirmation"]
        return get_connector(b["provider_domain"]).cancel(ctx.db, b["booking_id"], ctx.org_id)

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        b = outputs["booking_confirmation"]
        live = get_connector(b["provider_domain"]).get(ctx.db, b["booking_id"], ctx.org_id)
        return VerificationResult.from_checks("connector_read_back", [
            Check(name="booking_exists_in_source_system", passed=live is not None),
            Check(name="status_confirmed", passed=bool(live) and live["status"] == "confirmed")],
            [{"external_operation_id": b["booking_id"], "sandbox": b["sandbox"]}])


class VerifyBookingHandler(CapabilityHandler):
    key = "booking.verify"
    description = "Independent read-back of a booking from the source system and field-by-field comparison."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        src, typ = inputs["booking"], inputs.get("booking__type")
        domain = src.get("provider_domain") or src.get("domain")
        live = get_connector(domain).get(ctx.db, src["booking_id"], ctx.org_id)
        checks = [{"name": "booking_exists", "passed": live is not None}]
        if live:
            checks.append({"name": "booking_id_matches", "passed": live["booking_id"] == src["booking_id"]})
            if typ == "booking_confirmation":
                checks += [{"name": "status_confirmed", "passed": live["status"] == "confirmed"},
                           {"name": "item_matches", "passed": live["item_id"] == src["item_id"]},
                           {"name": "date_matches", "passed": live["date"] == src["date"]},
                           {"name": "time_matches", "passed": live["time"] == src["time"]}]
                sel = inputs.get("selection")
                if sel:
                    checks.append({"name": "matches_approved_selection",
                                   "passed": live["item_id"] == sel["offer"]["item_id"] and live["date"] == sel["offer"]["date"]})
            else:
                expected = "cancelled" if src["operation"] == "cancel" else "confirmed"
                checks.append({"name": f"status_{expected}", "passed": live["status"] == expected})
                if src["operation"] == "reschedule":
                    checks.append({"name": "new_date_applied", "passed": live["date"] == src.get("new_date")})
        return {"booking_verification": {"booking_id": src["booking_id"], "verified": all(c["passed"] for c in checks),
                                         "checks": checks, "live_record": live, "sandbox": True,
                                         "verified_via": "connector read-back"}}

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        v = outputs["booking_verification"]
        return VerificationResult.from_checks("connector_read_back", [
            Check(name=c["name"], passed=c["passed"]) for c in v["checks"]],
            [{"external_operation_id": v["booking_id"], "sandbox": True}])


def lookup_booking(ctx: ExecutionContext, booking_id: str) -> dict | None:
    """Find a booking in any registered connector (booking ids are connector-prefixed, e.g. SBX- = sandbox)."""
    for domain in DOMAIN_SCHEMA:
        found = get_connector(domain).get(ctx.db, booking_id, ctx.org_id)
        if found:
            return found
    return None


class ParseBookingReferenceHandler(CapabilityHandler):
    key = "booking.parse_reference"
    description = "Identifies an existing booking (and requested new date/time) from the user's message."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        sd = get_schema("booking_reference")
        src = inputs["source"]
        rec = extract(sd, src["text"], source={"kind": "message", "message_id": src.get("message_id")},
                      reference_date=to_date(src.get("received_at")) or ctx.reference_date, mode="message")
        rec = _apply_answers(ctx, sd.schema_id, rec)
        if ctx.params.get("operation") == "reschedule" and not rec["data"].get("new_date"):
            rec["missing_required"].append("new_date")
        qs = questions_for(sd, rec)
        if "new_date" in rec["missing_required"]:
            qs.append({"field": "new_date", "reason": "missing_required", "question": "What new date would you like?"})
        if qs:
            raise NeedsInput("The booking reference is incomplete.", questions=qs)
        live = lookup_booking(ctx, rec["data"]["booking_id"])
        if live is None:
            raise BusinessRuleError(f"Booking {rec['data']['booking_id']} was not found for your organization")
        return {"booking_reference": {"booking_id": live["booking_id"], "new_date": rec["data"].get("new_date"),
                                      "new_time": rec["data"].get("new_time"), "provider_domain": live["provider_domain"],
                                      "current": live}}

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        ref = outputs["booking_reference"]
        return VerificationResult.from_checks("reference_exists", [
            Check(name="booking_found", passed=ref["current"] is not None)])


class ChangeBookingHandler(CapabilityHandler):
    key = "booking.change"
    description = "Cancels or reschedules an existing booking through its connector."

    def execute(self, ctx: ExecutionContext, inputs: dict) -> dict:
        ref = inputs["reference"]
        operation = ctx.manifest.handler_config["operation"]
        _record_op(ctx, operation, ref)
        conn = get_connector(ref["provider_domain"])
        if operation == "cancel":
            res = conn.cancel(ctx.db, ref["booking_id"], ctx.org_id)
        else:
            res = conn.reschedule(ctx.db, ref["booking_id"], ref["new_date"], ref.get("new_time"), ctx.org_id)
        return {"booking_change": {"booking_id": res["booking_id"], "operation": operation, "status": res["status"],
                                   "provider_domain": res["provider_domain"], "new_date": ref.get("new_date"),
                                   "record": res, "sandbox": True}}

    def verify(self, ctx: ExecutionContext, inputs: dict, outputs: dict) -> VerificationResult:
        ch = outputs["booking_change"]
        live = get_connector(ch["provider_domain"]).get(ctx.db, ch["booking_id"], ctx.org_id)
        expected = "cancelled" if ch["operation"] == "cancel" else "confirmed"
        checks = [Check(name="booking_exists", passed=live is not None),
                  Check(name=f"status_{expected}", passed=bool(live) and live["status"] == expected)]
        if ch["operation"] == "reschedule":
            checks.append(Check(name="new_date_applied", passed=bool(live) and live["date"] == ch["new_date"]))
        return VerificationResult.from_checks("connector_read_back", checks,
                                              [{"external_operation_id": ch["booking_id"], "sandbox": True}])
