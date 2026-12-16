"""Capability handler interface and the execution context passed to handlers.

Handlers are framework-independent plain classes. The runtime owns sequencing, retries, approvals, state and
receipts; a handler only performs its operation, verifies its own output and (optionally) compensates or
reconciles external side effects.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.contracts.capability import CapabilityManifest
from app.contracts.evidence import Check, VerificationResult
from app.contracts.outcome import OutcomeContract
from app.identity.principal import Principal


@dataclass
class ExecutionContext:
    db: Session
    principal: Principal
    task_id: str
    run_id: str
    node_id: str
    contract: OutcomeContract
    params: dict[str, Any]
    manifest: CapabilityManifest
    clarifications: list[dict] = field(default_factory=list)  # [{text, message_id, at}]
    idempotency_key: str | None = None
    reference_date: date | None = None
    emit: Callable[[str, dict], None] = lambda _t, _d: None
    attachments: list[str] = field(default_factory=list)

    @property
    def org_id(self) -> str:
        return self.principal.org_id


class CapabilityHandler:
    """Base class. Subclasses set ``key`` and implement ``execute`` and ``verify``."""

    key: str = ""
    description: str = ""

    def execute(self, ctx: ExecutionContext, inputs: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def verify(self, ctx: ExecutionContext, inputs: dict[str, Any], outputs: dict[str, Any]) -> VerificationResult:
        raise NotImplementedError

    def compensate(self, ctx: ExecutionContext, outputs: dict[str, Any]) -> dict[str, Any] | None:
        """Undo an external side effect if supported. Return None when not supported."""
        return None

    def reconcile(self, ctx: ExecutionContext, inputs: dict[str, Any]) -> dict[str, Any] | None:
        """After a crash mid-execution: look the operation up in the external system by idempotency key.

        Return the outputs if the operation is found to have happened, else None (safe to execute again).
        """
        return None

    def self_test(self, manifest: CapabilityManifest) -> list[Check]:
        """Static checks run by the registry's validation step (no side effects)."""
        return [Check(name="handler_registered", passed=True, detail=self.key)]


def first_input(inputs: dict[str, Any], *slots: str) -> Any:
    for s in slots:
        if inputs.get(s) is not None:
            return inputs[s]
    return None
