"""Final outcome evaluation against the Outcome Contract, and result rendering.

The final status is computed from node-level verification evidence, never from generated text:
  VERIFIED_SUCCESS    every required outcome produced and verified
  PARTIALLY_VERIFIED  outcomes produced with warnings (e.g. uncertain values, abstention), or only some produced
  UNVERIFIED          an outcome was produced but its verification failed
  FAILED              nothing required was produced
  REJECTED            the user rejected a required approval
  REQUIRES_USER_ACTION the run is waiting for the user
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.contracts.execution import FinalStatus, NodeState
from app.contracts.outcome import OutcomeContract
from app.contracts.workflow_ir import NodeType, WorkflowGraph
from app.persistence.models import NodeRun


def evaluate_outcomes(db: Session, graph: WorkflowGraph, contract: OutcomeContract,
                      nrs: dict[str, NodeRun]) -> dict[str, Any]:
    outcomes = []
    rejected = any(nr.state == NodeState.REJECTED.value for nr in nrs.values())
    waiting = any(nr.state in (NodeState.WAITING_INPUT.value, NodeState.WAITING_APPROVAL.value) for nr in nrs.values())
    for o in contract.expected_outcomes:
        producer = next((n for n in graph.nodes if n.node_type == NodeType.CAPABILITY
                         and o.outcome_type in n.output_mapping), None)
        if producer is None:
            outcomes.append({"outcome_type": o.outcome_type, "required": o.required, "produced": False,
                             "verification": None, "reason": "no producing node"})
            continue
        nr = nrs[producer.node_id]
        produced = nr.state == NodeState.COMPLETED.value and (nr.output or {}).get(o.outcome_type) is not None
        ver = (nr.verification or {}).get("status") if produced else None
        entry = {"outcome_type": o.outcome_type, "required": o.required, "node_id": producer.node_id,
                 "capability": f"{producer.capability_id}@{producer.capability_version}", "produced": produced,
                 "verification": ver, "node_state": nr.state,
                 "reason": None if produced else (nr.error or {}).get("message") or (nr.error or {}).get("reason") or nr.state}
        if produced and o.outcome_type == "grounded_answer" and nr.output[o.outcome_type].get("abstained"):
            entry["note"] = "abstained: insufficient evidence"
        outcomes.append(entry)
    req = [o for o in outcomes if o["required"]]
    produced = [o for o in req if o["produced"]]
    all_produced = bool(req) and len(produced) == len(req)
    if waiting:
        final = FinalStatus.REQUIRES_USER_ACTION
    elif rejected and not all_produced:
        final = FinalStatus.REJECTED
    elif not produced:
        final = FinalStatus.FAILED
    elif any(o["verification"] == "failed" for o in produced):
        final = FinalStatus.UNVERIFIED
    elif all_produced and all(o["verification"] == "verified" and not o.get("note") for o in produced):
        final = FinalStatus.VERIFIED_SUCCESS
    else:
        final = FinalStatus.PARTIALLY_VERIFIED
    summary = f"{len(produced)}/{len(req)} required outcomes produced; " + ", ".join(
        f"{o['outcome_type']}={o['verification'] or 'not produced'}" for o in outcomes)
    return {"final_status": final.value, "outcomes": outcomes, "all_required_produced": all_produced,
            "summary": summary}


_STATUS_TEXT = {
    "VERIFIED_SUCCESS": "Completed and independently verified.",
    "PARTIALLY_VERIFIED": "Completed with caveats - review the notes below.",
    "UNVERIFIED": "A result was produced but could NOT be verified. Do not rely on it.",
    "FAILED": "The task failed; no required outcome was produced.",
    "REJECTED": "Stopped: an approval was rejected, so no external change was made.",
    "REQUIRES_USER_ACTION": "Waiting for your input.",
}


def render_result(ev: dict, nrs: dict[str, NodeRun], contract: OutcomeContract) -> tuple[str, dict]:
    lines = [f"**{ev['final_status']}** - {_STATUS_TEXT[ev['final_status']]}"]
    data: dict[str, Any] = {"outcomes": {}}
    for o in ev["outcomes"]:
        if not o["produced"]:
            lines.append(f"- {o['outcome_type']}: not produced ({o.get('reason')})")
            continue
        value = nrs[o["node_id"]].output[o["outcome_type"]]
        data["outcomes"][o["outcome_type"]] = value
        t = o["outcome_type"]
        if t == "booking_confirmation":
            lines.append(f"- {'SANDBOX ' if value.get('sandbox') else ''}booking **{value['booking_id']}**: "
                         f"{value.get('item_name')}, {value.get('date')}{' ' + value['time'] if value.get('time') else ''}"
                         f" ({value.get('city')}), status {value['status']}"
                         + (f", {value['currency']} {value['price_total']:,.2f}" if value.get("price_total") is not None else ""))
        elif t == "booking_verification":
            lines.append(f"- Read-back verification of {value['booking_id']}: "
                         f"{'passed' if value['verified'] else 'FAILED'} ({len(value['checks'])} checks)")
        elif t == "booking_change":
            lines.append(f"- Booking {value['booking_id']} {value['operation']}: status {value['status']}"
                         + (f", new date {value.get('new_date')}" if value.get("new_date") else ""))
        elif t == "validated_records":
            for r in value["records"]:
                filled = sum(v not in (None, [], "") for v in r["data"].values())
                lines.append(f"- Record {r['record_id']}: {filled}/{len(r['data'])} fields filled, "
                             f"{len(r['missing_required'])} mandatory missing"
                             + (f", uncertain: {', '.join(r['uncertain_fields'])}" if r.get("uncertain_fields") else ""))
        elif t == "grounded_answer":
            lines.append("")
            lines.append(value["answer"])
            for c in value["citations"]:
                loc = ", ".join(x for x in [c.get("section"), f"p.{c['page']}" if c.get("page") else None,
                                            c.get("doc_date"), c.get("version_status")] if x)
                lines.append(f"  [{c['citation_id']}] {c['title']}{' - ' + loc if loc else ''}")
            if value.get("synthetic_data"):
                lines.append("  (Sources are SYNTHETIC demonstration documents.)")
        elif t == "policy_assessment":
            lines.append(f"- Policy check: {'compliant' if value['compliant'] else 'NOT compliant'}; "
                         f"{len(value['findings'])} finding(s)")
            for f in value["findings"]:
                lines.append(f"  - [{f['severity']}] {f['finding']}")
        elif t == "version_comparison":
            auth = value.get("authoritative")
            lines.append(f"- Document group '{value['document_group']}': {len(value['versions'])} version(s); "
                         f"approved version: {auth['version_label'] if auth else 'none marked approved'}; "
                         f"{len(value['changes'])} change(s) between {' and '.join(value.get('compared') or [])}")
            for n in value.get("notes", []):
                lines.append(f"  - note: {n}")
        elif t == "report_file":
            lines.append(f"- Report file: {value['filename']} (artifact {value['artifact_id']})")
        if o.get("verification") and o["verification"] != "verified":
            lines.append(f"  verification: {o['verification']}")
        if o.get("note"):
            lines.append(f"  note: {o['note']}")
    if ev.get("compensations"):
        lines.append(f"- Compensation actions: {ev['compensations']}")
    return "\n".join(lines), data
