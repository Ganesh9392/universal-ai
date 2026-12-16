"""Workflow Intermediate Representation (IR), version 1.

Framework-independent: the IR is plain data. The runtime interprets it; nothing here depends on an
orchestration library.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field

IR_VERSION = "1.0"


class NodeType(str, Enum):
    CAPABILITY = "capability"
    APPROVAL = "approval"
    VERIFICATION = "verification"


class InputBinding(BaseModel):
    """Binds a capability input slot to a value: either an upstream node's output or a base task input."""

    slot: str
    semantic_type: str
    source: Literal["node", "task"]
    node_id: str | None = None


class Condition(BaseModel):
    """Structured, non-executable condition evaluated against upstream outputs. No eval()."""

    path: str = Field(description="Dotted path into an upstream node's output, e.g. 'n3.booking_offers.offers'")
    op: Literal["exists", "not_empty", "eq", "ne", "gt", "lt", "is_true", "is_false"]
    value: Any = None


class WorkflowNode(BaseModel):
    node_id: str
    node_type: NodeType
    title: str
    purpose: str
    capability_id: str | None = None
    capability_version: str | None = None
    input_mapping: list[InputBinding] = []
    output_mapping: list[str] = Field(default_factory=list, description="Semantic types this node publishes")
    params: dict[str, Any] = {}
    dependencies: list[str] = []
    condition: Condition | None = None
    timeout_seconds: float = 60
    retry_policy: dict[str, Any] = {}
    approval_policy: Literal["none", "confirm", "payment", "high_risk"] = "none"
    guards_node: str | None = Field(default=None, description="For approval nodes: the side-effect node they guard")
    compensation_handler: str | None = None
    verification_handler: str | None = None
    can_request_input: bool = False
    max_clarification_rounds: int = 5
    side_effects: dict[str, Any] = {}
    reads: list[str] = []
    external_system: str | None = None
    status: str = "pending"


class WorkflowGraph(BaseModel):
    ir_version: str = IR_VERSION
    workflow_id: str
    workflow_version: int = 1
    originating_contract_id: str
    originating_contract_version: int
    nodes: list[WorkflowNode]
    execution_budget: dict[str, Any] = {}
    deadline: str | None = None
    allowed_capabilities: list[str] = []
    data_access_scope: dict[str, Any] = {}
    required_approvals: list[dict[str, Any]] = []
    expected_final_outputs: list[str] = []
    composition_trace: list[str] = Field(default_factory=list, description="How the compiler built the graph")

    def node(self, node_id: str) -> WorkflowNode:
        for n in self.nodes:
            if n.node_id == node_id:
                return n
        raise KeyError(node_id)

    def topological_order(self) -> list[str]:
        indeg = {n.node_id: len(n.dependencies) for n in self.nodes}
        children: dict[str, list[str]] = {n.node_id: [] for n in self.nodes}
        for n in self.nodes:
            for d in n.dependencies:
                children.setdefault(d, []).append(n.node_id)
        ready = [nid for nid, d in indeg.items() if d == 0]
        order: list[str] = []
        while ready:
            nid = ready.pop(0)
            order.append(nid)
            for c in children.get(nid, []):
                indeg[c] -= 1
                if indeg[c] == 0:
                    ready.append(c)
        return order


class ValidationIssue(BaseModel):
    severity: Literal["error", "warning"]
    code: str
    message: str
    node_id: str | None = None


class CapabilityGap(BaseModel):
    missing_type: str
    needed_for: str
    reason: str
    suggested_capability: dict[str, Any]
    partial_alternatives: list[str] = []
    # True when a published capability exists but the user is not permitted to use it (a denial, not a gap)
    permission_only: bool = False


class CompilationResult(BaseModel):
    ok: bool
    graph: WorkflowGraph | None = None
    issues: list[ValidationIssue] = []
    gaps: list[CapabilityGap] = []
    selected_capabilities: list[dict[str, Any]] = []
