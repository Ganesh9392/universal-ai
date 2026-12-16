"""Static validation of a Workflow IR graph. Runs on every compiled graph and every user-edited graph.

A graph is executable only if this returns no error-severity issues.
"""
from __future__ import annotations

from app.capabilities.registry import any_manifest, published_manifest
from app.contracts.outcome import OutcomeContract
from app.contracts.types import TYPES
from app.contracts.workflow_ir import NodeType, ValidationIssue, WorkflowGraph


def validate_graph(graph: WorkflowGraph, contract: OutcomeContract, db) -> list[ValidationIssue]:  # noqa: ANN001
    issues: list[ValidationIssue] = []

    def err(code: str, msg: str, node: str | None = None) -> None:
        issues.append(ValidationIssue(severity="error", code=code, message=msg, node_id=node))

    ids = [n.node_id for n in graph.nodes]
    if len(ids) != len(set(ids)):
        err("duplicate_node_id", "node ids must be unique")
    by_id = {n.node_id: n for n in graph.nodes}

    # structure: dependencies exist, acyclic
    for n in graph.nodes:
        for d in n.dependencies:
            if d not in by_id:
                err("missing_dependency", f"depends on unknown node '{d}'", n.node_id)
    if len(graph.topological_order()) != len(graph.nodes):
        err("cycle", "the workflow graph contains a cycle (unbounded loops are not allowed)")

    if contract.resource_budget.max_nodes < len(graph.nodes):
        err("budget_nodes", f"{len(graph.nodes)} nodes exceed the budget of {contract.resource_budget.max_nodes}")

    manifests = {}
    model_nodes = 0
    for n in graph.nodes:
        if n.node_type != NodeType.CAPABILITY:
            continue
        if not n.capability_id or not n.capability_version:
            err("capability_missing", "capability node without capability id/version", n.node_id)
            continue
        m = published_manifest(db, n.capability_id, n.capability_version)
        if m is None:
            exists = any_manifest(db, n.capability_id, n.capability_version)
            err("capability_not_published", f"{n.capability_id}@{n.capability_version} is "
                f"{'not published' if exists else 'not registered'}", n.node_id)
            continue
        manifests[n.node_id] = m
        model_nodes += int(m.uses_model)
        if m.id in contract.prohibited_capabilities:
            err("prohibited_capability", f"{m.id} is prohibited by the contract", n.node_id)
        if contract.allowed_capabilities and m.id not in contract.allowed_capabilities:
            err("capability_not_allowed", f"{m.id} is not in the contract allowlist", n.node_id)
        # outputs
        for t in n.output_mapping:
            if t not in m.produces:
                err("invalid_output_mapping", f"{m.id} does not produce '{t}'", n.node_id)
        # inputs
        slots = {s.name: s for s in m.consumes}
        bound = set()
        for b in n.input_mapping:
            s = slots.get(b.slot)
            if s is None:
                err("unknown_input_slot", f"{m.id} has no input '{b.slot}'", n.node_id)
                continue
            if b.semantic_type not in TYPES:
                err("unknown_type", f"unknown semantic type '{b.semantic_type}'", n.node_id)
            if b.semantic_type not in s.types:
                err("type_mismatch", f"input '{b.slot}' accepts {s.types}, got '{b.semantic_type}'", n.node_id)
            if b.source == "node":
                src = by_id.get(b.node_id or "")
                if src is None:
                    err("unknown_input_source", f"input '{b.slot}' references unknown node", n.node_id)
                elif b.semantic_type not in src.output_mapping:
                    err("type_mismatch", f"node {src.node_id} does not output '{b.semantic_type}'", n.node_id)
                elif b.node_id not in n.dependencies:
                    err("undeclared_dependency", f"input from {b.node_id} must be a dependency", n.node_id)
            elif b.semantic_type not in ("user_request", "uploaded_files"):
                err("invalid_task_input", f"'{b.semantic_type}' is not provided by the task", n.node_id)
            bound.add(b.slot)
        for s in m.consumes:
            if s.required and s.name not in bound:
                err("unbound_input", f"required input '{s.name}' of {m.id} is not bound", n.node_id)
        # side effects must be allowed and guarded by an approval node bound to this node
        se = m.side_effects
        if se.external and se.writes_data:
            if not contract.side_effect_policy.allow_external_writes:
                err("side_effect_not_allowed", f"{m.id} writes to an external system; the contract forbids it", n.node_id)
            gate = next((g for g in graph.nodes if g.node_type == NodeType.APPROVAL and g.guards_node == n.node_id), None)
            if gate is None or gate.node_id not in n.dependencies:
                err("approval_missing", f"{m.id} has side effects but no approval gate guards it", n.node_id)
            elif _approval_rank(gate.approval_policy) < _approval_rank(m.approval):
                err("approval_too_weak", f"{m.id} needs {m.approval} approval", n.node_id)
        if se.charges_payment and not contract.side_effect_policy.allow_payments:
            err("payment_not_allowed", f"{m.id} charges a payment method; the contract forbids payments", n.node_id)
        if se.deletes_data and not contract.side_effect_policy.allow_deletes:
            err("delete_not_allowed", f"{m.id} deletes data; the contract forbids deletes", n.node_id)
        if not m.verification:
            err("verification_missing", f"{m.id} has no verification strategy", n.node_id)

    if model_nodes > contract.resource_budget.max_model_calls:
        err("budget_model_calls", f"{model_nodes} model-using nodes exceed the model-call budget")

    for n in graph.nodes:
        if n.node_type == NodeType.APPROVAL and (n.guards_node not in by_id):
            err("approval_orphan", "approval node does not guard an existing node", n.node_id)

    # every required outcome produced by a capability node with verification; final verification present
    for o in contract.expected_outcomes:
        producers = [nid for nid, m in manifests.items() if o.outcome_type in by_id[nid].output_mapping]
        if o.required and not producers:
            err("outcome_not_produced", f"no node produces required outcome '{o.outcome_type}'")
    if not any(n.node_type == NodeType.VERIFICATION for n in graph.nodes):
        err("final_verification_missing", "the workflow has no final verification node")
    return issues


def _approval_rank(p: str) -> int:
    return ["none", "confirm", "payment", "high_risk"].index(p)
