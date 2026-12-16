"""Execution states and the legal transitions between them.

State changes happen only through ``assert_transition``; model output can never set a state directly.
"""
from __future__ import annotations

from enum import Enum

from app.core.exceptions import IllegalStateTransition


class ExecState(str, Enum):
    CREATED = "CREATED"
    UNDERSTANDING = "UNDERSTANDING"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    CONTRACT_READY = "CONTRACT_READY"
    PLANNING = "PLANNING"
    PLAN_READY = "PLAN_READY"
    POLICY_CHECKING = "POLICY_CHECKING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    RECOVERING = "RECOVERING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


S = ExecState
TERMINAL = {S.COMPLETED, S.PARTIALLY_COMPLETED, S.FAILED, S.CANCELLED, S.REJECTED}

TRANSITIONS: dict[ExecState, set[ExecState]] = {
    S.CREATED: {S.UNDERSTANDING, S.CANCELLED},
    S.UNDERSTANDING: {S.NEEDS_CLARIFICATION, S.CONTRACT_READY, S.FAILED, S.REJECTED, S.CANCELLED},
    S.NEEDS_CLARIFICATION: {S.UNDERSTANDING, S.CONTRACT_READY, S.RUNNING, S.CANCELLED, S.FAILED},
    S.CONTRACT_READY: {S.PLANNING, S.UNDERSTANDING, S.CANCELLED, S.REJECTED},
    S.PLANNING: {S.PLAN_READY, S.FAILED, S.REJECTED, S.CANCELLED},
    S.PLAN_READY: {S.POLICY_CHECKING, S.PLANNING, S.UNDERSTANDING, S.CANCELLED, S.REJECTED},
    S.POLICY_CHECKING: {S.RUNNING, S.REJECTED, S.FAILED, S.PLAN_READY},
    S.RUNNING: {S.AWAITING_APPROVAL, S.NEEDS_CLARIFICATION, S.PAUSED, S.RECOVERING, S.VERIFYING, S.FAILED,
                S.CANCELLED},
    S.AWAITING_APPROVAL: {S.RUNNING, S.REJECTED, S.CANCELLED, S.FAILED},
    S.PAUSED: {S.RUNNING, S.RECOVERING, S.CANCELLED},
    S.RECOVERING: {S.RUNNING, S.FAILED, S.CANCELLED, S.VERIFYING},
    S.VERIFYING: {S.COMPLETED, S.PARTIALLY_COMPLETED, S.FAILED, S.REJECTED},
    S.COMPLETED: set(),
    S.PARTIALLY_COMPLETED: set(),
    S.FAILED: set(),
    S.CANCELLED: set(),
    S.REJECTED: set(),
}


def assert_transition(current: str | ExecState, target: str | ExecState) -> ExecState:
    cur, tgt = ExecState(current), ExecState(target)
    if cur == tgt:
        return tgt
    if tgt not in TRANSITIONS[cur]:
        raise IllegalStateTransition(f"Illegal transition {cur.value} -> {tgt.value}",
                                     details={"from": cur.value, "to": tgt.value})
    return tgt


class NodeState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_INPUT = "waiting_input"
    WAITING_APPROVAL = "waiting_approval"
    COMPLETED = "completed"
    SKIPPED = "skipped"
    FAILED = "failed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    NEEDS_RECONCILIATION = "needs_reconciliation"


class FinalStatus(str, Enum):
    VERIFIED_SUCCESS = "VERIFIED_SUCCESS"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    FAILED = "FAILED"
    REQUIRES_USER_ACTION = "REQUIRES_USER_ACTION"
    REJECTED = "REJECTED"
