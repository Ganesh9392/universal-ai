"""Outcome Contract generation from an Interpretation (deterministic: the same interpretation always yields the
same contract). Assumptions are recorded separately from confirmed facts."""
from __future__ import annotations

from datetime import datetime

from app.contracts.outcome import (DataSensitivity, ExpectedOutcome, InputRequirement, InputValue, OutcomeContract,
                                   ResourceBudget, SideEffectPolicy, TaskCategory)
from app.contracts.types import TYPES
from app.core.util import new_id, utcnow
from app.extraction.engine import load_schemas
from app.intelligence.interpreter import Interpretation

COLLECTION_PERMISSION = {"hss_charts": "knowledge.hss.read", "ess_archive": "knowledge.ess.read",
                         "logistics_policies": "knowledge.policy.read"}
BOOKING_SCHEMA = {"florist": "florist_order", "clinic": "doctor_appointment", "freight": "freight_booking"}

EVIDENCE = {
    "validated_records": "Every extracted value has field-level provenance (source quote or user message); "
                         "schema validation passes; no mandatory field missing.",
    "grounded_answer": "Every claim cites a retrieved passage the user is authorized to read; claim support is "
                       "measured; insufficient evidence leads to abstention.",
    "booking_confirmation": "Booking exists in the source system (independent read-back).",
    "booking_verification": "Read-back confirms booking id, item, date/time and status.",
    "booking_change": "Read-back confirms the new status/date in the source system.",
    "policy_assessment": "Each finding cites retrieved policy text.",
    "version_comparison": "All versions and changes reference stored documents and chunks.",
    "report_file": "Report artifact exists and its hash/row count match the source data.",
}


def generate_contract(interp: Interpretation, *, task_id: str, request_text: str, message_id: str,
                      received_at: datetime, attachments: list[dict], contract_id: str | None = None,
                      version: int = 1) -> OutcomeContract:
    now = utcnow()
    p = dict(interp.parameters)
    category = TaskCategory(interp.category)
    outcomes = [ExpectedOutcome(outcome_type=t, description=TYPES[t].description if t in TYPES else
                                f"Requested outcome '{t}' (not in the platform vocabulary)")
                for t in interp.outcome_types]
    required_inputs: list[InputRequirement] = []
    available: dict[str, InputValue] = {
        "request_text": InputValue(value=request_text[:2000], status="confirmed", source=f"user_message:{message_id}"),
        "reference_date": InputValue(value=received_at.date().isoformat(), status="derived",
                                     source=f"user_message:{message_id}",
                                     note="Relative dates ('tomorrow') are resolved against the message date."),
    }
    for a in attachments:
        available[f"attachment:{a['artifact_id']}"] = InputValue(value=a["filename"], status="confirmed",
                                                                 source=f"attachment:{a['artifact_id']}")
    permissions: set[str] = {"task.create"}
    sensitivity = DataSensitivity.INTERNAL
    side = SideEffectPolicy()
    approvals, preconditions, success, failure = [], [], [], []
    assumptions = list(interp.assumptions)
    input_schemas, output_schemas = {}, {}
    schemas = load_schemas()

    schema_id = p.get("schema_id")
    if schema_id and schema_id in schemas:
        sd = schemas[schema_id]
        permissions |= {"extraction.run", sd.required_permission}
        sensitivity = max(sensitivity, DataSensitivity(sd.sensitivity), key=lambda s: s.rank)
        output_schemas["validated_records"] = sd.json_schema()
        required_inputs.append(InputRequirement(name="source_document", description="Document or text to extract from",
                                                source="attachment" if attachments else "user"))
        required_inputs += [InputRequirement(name=f, description=sd.field(f).get("question") or f, source="derived")
                            for f in sd.required_fields]
        success.append(f"All {len(sd.required_fields)} mandatory '{sd.title}' fields present and valid.")
        failure.append("Extraction would require inventing a value that is not in the source.")
        if sd.domain == "medical":
            assumptions.append("Clinical data is captured as documented; diagnoses/medication actions are never inferred.")
    coll = p.get("collection")
    if coll:
        permissions.add(COLLECTION_PERMISSION.get(coll, "task.read"))
        if coll == "hss_charts":
            sensitivity = DataSensitivity.RESTRICTED
            assumptions.append("HSS chart access is limited to patients on the user's care list.")
        elif sensitivity.rank < DataSensitivity.CONFIDENTIAL.rank:
            sensitivity = DataSensitivity.CONFIDENTIAL
        success.append("Answer grounded in cited, authorized passages - or an explicit abstention.")
    booking_domain = p.get("booking_domain")
    if booking_domain or p.get("operation"):
        side.allow_external_writes = True
        if p.get("operation"):
            permissions |= {"booking.change", "booking.approve"}
            approvals.append(f"Explicit confirmation before the booking is {p['operation']}ed in the source system.")
        else:
            permissions |= {"booking.search", "booking.create", "booking.approve"}
            approvals.append("Explicit final confirmation of the exact booking before it is created.")
            if booking_domain in BOOKING_SCHEMA:
                bsd = schemas[BOOKING_SCHEMA[booking_domain]]
                input_schemas["booking_request"] = bsd.json_schema()
                required_inputs += [InputRequirement(name=f, description=bsd.field(f).get("question") or f)
                                    for f in bsd.required_fields if not (schema_id and f in schemas[schema_id].required_fields)]
        if booking_domain == "clinic":
            sensitivity = max(sensitivity, DataSensitivity.CONFIDENTIAL, key=lambda s: s.rank)
        preconditions.append("Booking connector for the domain is registered and reachable.")
        assumptions.append("Bookings run against the SANDBOX connector (simulated source system), not a real provider.")
        success.append("Booking independently verified by reading it back from the source system.")
        failure += ["No availability for the requested item/date.", "User rejects the approval."]
        approvals.append("No payment is charged by this workflow (payments are not enabled).")
    for o in outcomes:
        if o.outcome_type in TYPES and o.outcome_type in EVIDENCE:
            output_schemas.setdefault(o.outcome_type, TYPES[o.outcome_type].schema)

    return OutcomeContract(
        contract_id=contract_id or new_id("oc"), task_id=task_id, contract_version=version,
        objective=interp.objective, task_category=category, domain=interp.domain, expected_outcomes=outcomes,
        required_inputs=required_inputs, available_inputs=available, input_schemas=input_schemas,
        output_schemas=output_schemas, preconditions=preconditions, allowed_capabilities=[],
        prohibited_capabilities=[], required_permissions=sorted(permissions), data_sensitivity=sensitivity,
        side_effect_policy=side, approval_requirements=approvals,
        evidence_requirements=[EVIDENCE[o.outcome_type] for o in outcomes if o.outcome_type in EVIDENCE],
        success_criteria=success or ["All expected outcomes produced and independently verified."],
        failure_conditions=failure, resource_budget=ResourceBudget(), assumptions=assumptions,
        open_questions=interp.open_questions, parameters=p,
        interpretation={"method": interp.method, "confidence": interp.confidence, "signals": interp.signals,
                        "category": interp.category, "model": interp.model},
        created_at=now, updated_at=now)
