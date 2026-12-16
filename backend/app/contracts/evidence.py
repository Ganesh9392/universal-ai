"""Verification results and evidence receipts."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel


class Check(BaseModel):
    name: str
    passed: bool
    detail: str = ""
    severity: Literal["error", "warning"] = "error"


class VerificationResult(BaseModel):
    strategy: str
    status: Literal["verified", "partially_verified", "failed", "unverifiable"]
    checks: list[Check] = []
    evidence_references: list[dict[str, Any]] = []
    summary: str = ""

    @classmethod
    def from_checks(cls, strategy: str, checks: list[Check], evidence: list[dict] | None = None,
                    summary: str = "") -> "VerificationResult":
        errors = [c for c in checks if not c.passed and c.severity == "error"]
        warnings = [c for c in checks if not c.passed and c.severity == "warning"]
        if not checks:
            status = "unverifiable"
        elif errors:
            status = "failed"
        elif warnings:
            status = "partially_verified"
        else:
            status = "verified"
        return cls(strategy=strategy, status=status, checks=checks, evidence_references=evidence or [],
                   summary=summary or f"{sum(c.passed for c in checks)}/{len(checks)} checks passed")


class EvidenceReceiptOut(BaseModel):
    receipt_id: str
    run_id: str
    node_id: str
    capability_id: str | None
    capability_version: str | None
    execution_status: str
    started_at: str | None
    completed_at: str | None
    input_reference: str | None
    output_reference: str | None
    input_hash: str | None
    output_hash: str | None
    verification_status: str | None
    evidence_references: list[dict[str, Any]] = []
    external_operation_id: str | None = None
