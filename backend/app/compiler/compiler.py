"""Workflow compiler: Outcome Contract + capability registry -> typed Workflow IR.

Composition is backward chaining over semantic types: for each expected outcome, find an eligible published
producer, then recursively satisfy its input slots. Input alternatives are chosen by preference:
  1. a type already produced in the graph or available from the task,
  2. a type the contract explicitly prefers (``parameters.preferred_inputs``),
  3. any other satisfiable type, in manifest order.
Approval gates are inserted before every side-effecting node and a final verification node is appended.
The resulting graph is then statically validated (``validator.validate_graph``); the LLM never produces an
executable graph directly.
"""
from __future__ import annotations

from app.capabilities.discovery import producers_of
from app.capabilities.registry import published_manifests
from app.compiler.validator import validate_graph
from app.contracts.capability import CapabilityManifest
from app.contracts.outcome import OutcomeContract
from app.contracts.types import TYPES
from app.contracts.workflow_ir import (CapabilityGap, CompilationResult, InputBinding, NodeType, ValidationIssue,
                                       WorkflowGraph, WorkflowNode)
from app.core.util import new_id
from app.identity.principal import Principal

MAX_DEPTH = 10


def base_types(has_attachments: bool) -> set[str]:
    return {"user_request"} | ({"uploaded_files"} if has_attachments else set())


class _Composer:
    def __init__(self, contract: OutcomeContract, principal: Principal, published: list[CapabilityManifest],
                 has_attachments: bool):
        self.contract = contract
        self.principal = principal
        self.published = published
        self.base = base_types(has_attachments)
        self.nodes: list[WorkflowNode] = []
        self.produced: dict[str, str] = {}  # semantic type -> node id
        self.manifests: dict[str, CapabilityManifest] = {}
        self.gaps: list[CapabilityGap] = []
        self.trace: list[str] = []
        self._sat_cache: dict[str, bool] = {}
        self.preferred = list(contract.parameters.get("preferred_inputs") or [])
        self.bind_optional = set(contract.parameters.get("bind_optional") or []) | set(contract.outcome_types())

    # ---------------------------------------------------------------- satisfiability (no mutation)
    def satisfiable(self, t: str, visiting: frozenset = frozenset()) -> bool:
        if t in self.base or t in self.produced:
            return True
        if t in visiting or len(visiting) > MAX_DEPTH:
            return False
        if t in self._sat_cache:
            return self._sat_cache[t]
        ok = any(self._manifest_satisfiable(m, visiting | {t})
                 for m in producers_of(t, self.contract, self.principal, self.published).eligible)
        self._sat_cache[t] = ok
        return ok

    def _manifest_satisfiable(self, m: CapabilityManifest, visiting: frozenset) -> bool:
        return all(any(self.satisfiable(a, visiting) for a in s.types) for s in m.consumes if s.required)

    def _choose(self, types: list[str]) -> str | None:
        """Pick the input type for a required slot: produced > contract-preferred > task base > satisfiable."""
        for t in types:
            if t in self.produced:
                return t
        for t in types:
            if t in self.preferred and self.satisfiable(t):
                return t
        for t in types:
            if t in self.base:
                return t
        for t in types:
            if self.satisfiable(t):
                return t
        return None

    # ---------------------------------------------------------------- building
    def require(self, t: str, needed_for: str, depth: int = 0) -> tuple[str, str | None] | None:
        """Ensure type ``t`` is available. Returns (source, node_id) or None when it cannot be produced."""
        if t in self.produced:
            return "node", self.produced[t]
        if t in self.base:
            return "task", None
        if depth > MAX_DEPTH:
            self.gaps.append(self._gap(t, needed_for, "composition depth limit reached"))
            return None
        disc = producers_of(t, self.contract, self.principal, self.published)
        for m in disc.eligible:
            if not self._manifest_satisfiable(m, frozenset({t})):
                self.trace.append(f"{m.key} produces {t} but its inputs cannot be satisfied")
                continue
            return "node", self._add(m, needed_for, depth)
        reason = "no published capability produces this type" if not disc.rejected else \
            "; ".join(f"{r['capability']}: {r['reason']}" for r in disc.rejected)
        self.gaps.append(self._gap(t, needed_for, reason, disc.rejected))
        return None

    def _add(self, m: CapabilityManifest, needed_for: str, depth: int) -> str:
        bindings, deps = [], []
        for slot in m.consumes:
            if slot.required:
                t = self._choose(slot.types)
            else:
                # optional inputs are bound only when already available or explicitly wanted by the contract
                t = next((x for x in slot.types if x in self.produced or x in self.base or
                          (x in self.bind_optional and self.satisfiable(x))), None)
            if t is None:
                continue
            res = self.require(t, m.id, depth + 1)
            if res is None:
                continue
            src, nid = res
            bindings.append(InputBinding(slot=slot.name, semantic_type=t, source=src, node_id=nid))
            if nid and nid not in deps:
                deps.append(nid)
        node_id = f"n{len(self.nodes) + 1}"
        se = m.side_effects
        node = WorkflowNode(
            node_id=node_id, node_type=NodeType.CAPABILITY, title=m.name, purpose=m.description,
            capability_id=m.id, capability_version=m.version, input_mapping=bindings, output_mapping=list(m.produces),
            params={k: v for k, v in self.contract.parameters.items()
                    if k not in ("preferred_inputs", "bind_optional", "domains")},
            dependencies=deps, timeout_seconds=m.execution.timeout_seconds,
            retry_policy=m.execution.retry.model_dump(), approval_policy=m.approval,
            compensation_handler=m.compensation_capability, verification_handler=m.verification,
            can_request_input=m.id in ("extraction.validate", "booking.prepare_request", "booking.search",
                                       "booking.parse_reference"),
            side_effects=se.model_dump(), reads=[b.semantic_type for b in bindings],
            external_system=m.connector)
        self.nodes.append(node)
        self.manifests[node_id] = m
        for t in m.produces:
            self.produced.setdefault(t, node_id)
        self.trace.append(f"{node_id}: {m.key} produces {m.produces} (needed for {needed_for})")
        return node_id

    def _gap(self, t: str, needed_for: str, reason: str, rejected: list[dict] | None = None) -> CapabilityGap:
        desc = TYPES[t].description if t in TYPES else "unrecognised outcome type"
        return CapabilityGap(
            missing_type=t, needed_for=needed_for, reason=reason,
            suggested_capability={
                "id": f"custom.produce_{t}", "produces": [t], "description": f"Produce: {desc}",
                "consumes_suggestion": ["user_request"] + (["document_texts"] if t != "document_texts" else []),
                "needs": ["handler implementation in code", "input/output schema", "permissions",
                          "side-effect classification", "verification strategy", "tests", "registration + publish"]},
            partial_alternatives=sorted(self.produced),
            permission_only=any("lacks permission" in r.get("reason", "") for r in (rejected or [])))


def compile_contract(contract: OutcomeContract, principal: Principal, db, has_attachments: bool,  # noqa: ANN001
                     workflow_id: str | None = None, version: int = 1) -> CompilationResult:
    published = published_manifests(db)
    comp = _Composer(contract, principal, published, has_attachments)
    for outcome in contract.expected_outcomes:
        comp.require(outcome.outcome_type, f"outcome:{outcome.outcome_type}")
    if comp.gaps:
        return CompilationResult(ok=False, gaps=comp.gaps, issues=[ValidationIssue(
            severity="error", code="capability_gap", message=f"Missing capability for '{g.missing_type}': {g.reason}")
            for g in comp.gaps], selected_capabilities=_selected(comp))

    # approval gates before side effects
    final_nodes: list[WorkflowNode] = []
    approvals = []
    for n in comp.nodes:
        if n.approval_policy != "none":
            gate = WorkflowNode(node_id=f"a_{n.node_id}", node_type=NodeType.APPROVAL,
                                title=f"Approval: {n.title}",
                                purpose=f"Explicit {n.approval_policy} approval of the exact parameters before "
                                        f"'{n.title}' changes an external system.",
                                dependencies=list(n.dependencies), approval_policy=n.approval_policy,
                                guards_node=n.node_id)
            n.dependencies = n.dependencies + [gate.node_id]
            final_nodes.append(gate)
            approvals.append({"node_id": gate.node_id, "guards": n.node_id, "policy": n.approval_policy,
                              "capability": n.capability_id})
        final_nodes.append(n)
    verify = WorkflowNode(node_id="verify", node_type=NodeType.VERIFICATION, title="Independent outcome verification",
                          purpose="Checks every expected outcome against its node-level verification evidence and "
                                  "assigns the final result status.",
                          dependencies=[n.node_id for n in comp.nodes], verification_handler="outcome_contract")
    final_nodes.append(verify)
    graph = WorkflowGraph(
        workflow_id=workflow_id or new_id("wf"), workflow_version=version,
        originating_contract_id=contract.contract_id, originating_contract_version=contract.contract_version,
        nodes=final_nodes, execution_budget=contract.resource_budget.model_dump(),
        deadline=contract.deadline.isoformat() if contract.deadline else None,
        allowed_capabilities=sorted({m.id for m in comp.manifests.values()}),
        data_access_scope={"org_id": principal.org_id, "collections": sorted(
            {n.params.get("collection") for n in comp.nodes if n.params.get("collection")} |
            {m.handler_config.get("collection") for m in comp.manifests.values() if m.handler_config.get("collection")}),
            "attachments": has_attachments},
        required_approvals=approvals, expected_final_outputs=contract.outcome_types(), composition_trace=comp.trace)
    issues = validate_graph(graph, contract, db)
    return CompilationResult(ok=not any(i.severity == "error" for i in issues), graph=graph, issues=issues,
                             selected_capabilities=_selected(comp))


def _selected(comp: _Composer) -> list[dict]:
    return [{"node_id": nid, "capability_id": m.id, "version": m.version, "name": m.name,
             "permissions": m.permissions, "side_effects": m.side_effects.model_dump(), "approval": m.approval,
             "connector": m.connector, "dependencies": m.dependencies, "verification": m.verification}
            for nid, m in comp.manifests.items()]
