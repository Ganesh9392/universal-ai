"""Pre-flight policy engine. Independent of any model: decisions use the principal, registry and contract only.

Checks: tenant scope, RBAC for every capability, collection permissions, schema permissions, patient-level
ABAC prerequisites, contract permissions, model routing vs data sensitivity, approvals required.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.capabilities.registry import published_manifest
from app.contracts.outcome import OutcomeContract
from app.contracts.workflow_ir import NodeType, WorkflowGraph
from app.extraction.engine import load_schemas
from app.identity.principal import Principal
from app.intelligence.model_gateway import candidate_routes
from app.persistence.models import KnowledgeCollection

APPROVAL_PERMISSION = {"confirm": "booking.approve", "payment": "payment.approve", "high_risk": "admin.users"}


def preflight(db: Session, principal: Principal, contract: OutcomeContract, graph: WorkflowGraph) -> dict[str, Any]:
    checks: list[dict] = []
    denied: list[str] = []

    def check(name: str, ok: bool, detail: str = "", deny: bool = True) -> None:
        checks.append({"name": name, "passed": ok, "detail": detail})
        if not ok and deny:
            denied.append(f"{name}: {detail}")

    check("tenant_scope", graph.data_access_scope.get("org_id") == principal.org_id,
          "workflow data scope matches the user's organization")
    for p in contract.required_permissions:
        check(f"contract_permission:{p}", principal.has(p), f"requires {p}")

    model_purposes: set[str] = set()
    for n in graph.nodes:
        if n.node_type == NodeType.APPROVAL:
            perm = APPROVAL_PERMISSION[n.approval_policy]
            check(f"approval_permission:{n.node_id}", principal.has(perm),
                  f"approving '{n.title}' requires {perm}")
            continue
        if n.node_type != NodeType.CAPABILITY:
            continue
        m = published_manifest(db, n.capability_id, n.capability_version)
        if m is None:
            check(f"capability_published:{n.node_id}", False, f"{n.capability_id}@{n.capability_version}")
            continue
        for p in m.permissions:
            check(f"capability_permission:{m.id}:{p}", principal.has(p), f"{m.id} requires {p}")
        coll_id = None
        if m.handler in ("knowledge.retrieve", "knowledge.compare_versions"):
            coll_id = m.handler_config.get("collection") or n.params.get("collection")
        uses_uploads = any(b.semantic_type == "document_texts" for b in n.input_mapping) and m.handler == "knowledge.retrieve"
        if coll_id and not uses_uploads:
            coll = db.get(KnowledgeCollection, coll_id)
            if coll is None or coll.org_id != principal.org_id:
                check(f"collection_exists:{coll_id}", False, "collection not available in this organization")
            else:
                check(f"collection_permission:{coll_id}", principal.has(coll.required_permission),
                      f"{coll.name} requires {coll.required_permission}")
                if coll.patient_scoped:
                    check(f"patient_access:{coll_id}", bool(principal.attributes.get("patient_access")),
                          "user has no patients on their care list")
        schema_id = n.params.get("schema_id") if m.handler.startswith("extraction.") else None
        if schema_id:
            sd = load_schemas().get(schema_id)
            check(f"schema_permission:{schema_id}", sd is not None and principal.has(sd.required_permission),
                  f"schema requires {sd.required_permission if sd else 'unknown schema'}")
        if m.uses_model:
            model_purposes.add("extraction" if m.handler.startswith("extraction") else "answer")

    routing = {}
    for purpose in sorted(model_purposes):
        routes, skipped = candidate_routes(db, purpose, contract.data_sensitivity.value)
        routing[purpose] = {"routes": [r.describe() for r in routes], "skipped": skipped}
        check(f"model_route:{purpose}", bool(routes),
              f"an approved model/route exists for {contract.data_sensitivity.value} data")

    approvals = [{"node_id": n.node_id, "guards": n.guards_node, "policy": n.approval_policy,
                  "permission": APPROVAL_PERMISSION[n.approval_policy]}
                 for n in graph.nodes if n.node_type == NodeType.APPROVAL]
    return {"ok": not denied, "checks": checks, "denied": denied, "required_approvals": approvals,
            "model_routing": routing, "external_side_effects": [a["guards"] for a in approvals]}
