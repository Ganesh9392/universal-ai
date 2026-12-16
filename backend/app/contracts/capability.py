"""Capability manifest: the versioned, declarative description of a controlled operation."""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.contracts.types import TYPES


class LifecycleStatus(str, Enum):
    DRAFT = "draft"
    TESTING = "testing"
    VALIDATED = "validated"
    PUBLISHED = "published"
    DEPRECATED = "deprecated"
    DISABLED = "disabled"


LIFECYCLE_TRANSITIONS: dict[LifecycleStatus, set[LifecycleStatus]] = {
    LifecycleStatus.DRAFT: {LifecycleStatus.TESTING, LifecycleStatus.DISABLED},
    LifecycleStatus.TESTING: {LifecycleStatus.VALIDATED, LifecycleStatus.DRAFT, LifecycleStatus.DISABLED},
    LifecycleStatus.VALIDATED: {LifecycleStatus.PUBLISHED, LifecycleStatus.DRAFT, LifecycleStatus.DISABLED},
    LifecycleStatus.PUBLISHED: {LifecycleStatus.DEPRECATED, LifecycleStatus.DISABLED},
    LifecycleStatus.DEPRECATED: {LifecycleStatus.PUBLISHED, LifecycleStatus.DISABLED},
    LifecycleStatus.DISABLED: {LifecycleStatus.DRAFT},
}


class InputSlot(BaseModel):
    """One input of a capability. ``types`` lists acceptable semantic types in order of preference."""

    name: str
    types: list[str]
    required: bool = True

    @field_validator("types")
    @classmethod
    def _known_types(cls, v: list[str]) -> list[str]:
        unknown = [t for t in v if t not in TYPES]
        if unknown:
            raise ValueError(f"unknown semantic types: {unknown}")
        if not v:
            raise ValueError("an input slot needs at least one type")
        return v


class SideEffects(BaseModel):
    external: bool = False
    writes_data: bool = False
    charges_payment: bool = False
    deletes_data: bool = False
    sends_communication: bool = False
    reversible: bool = True


class RetryPolicy(BaseModel):
    strategy: Literal["none", "safe_retry"] = "safe_retry"
    max_attempts: int = Field(default=3, ge=1, le=10)
    initial_backoff_seconds: float = Field(default=0.2, ge=0, le=60)
    backoff_multiplier: float = Field(default=2.0, ge=1, le=10)


class ExecutionSpec(BaseModel):
    timeout_seconds: float = Field(default=60, gt=0, le=3600)
    retry: RetryPolicy = RetryPolicy()


class CapabilityManifest(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
    name: str
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    description: str
    category: Literal["general", "document", "extraction", "knowledge", "action", "data", "reporting"]
    handler: str = Field(description="Key of a code-registered handler. Manifests cannot introduce new code.")
    handler_config: dict[str, Any] = {}
    consumes: list[InputSlot]
    produces: list[str]
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    output_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    permissions: list[str] = []
    connector: str | None = None
    domains: list[str] = Field(default_factory=list, description="Domains this capability may serve; empty = any")
    match_parameters: dict[str, Any] = Field(
        default_factory=dict, description="Eligible only when the contract's parameters contain these values")
    dependencies: list[str] = []
    side_effects: SideEffects = SideEffects()
    data_sensitivity: list[Literal["public", "internal", "confidential", "restricted"]] = ["internal"]
    execution: ExecutionSpec = ExecutionSpec()
    idempotent: bool = True
    approval: Literal["none", "confirm", "payment", "high_risk"] = "none"
    compensation_capability: str | None = None
    verification: str = Field(description="Verification strategy name")
    uses_model: bool = False
    resource_limits: dict[str, Any] = {}
    documentation: str = ""
    cost_hint: float = Field(default=1.0, ge=0, description="Relative cost used to rank equivalent capabilities")

    @field_validator("produces")
    @classmethod
    def _produces_known(cls, v: list[str]) -> list[str]:
        unknown = [t for t in v if t not in TYPES]
        if unknown:
            raise ValueError(f"unknown produced types: {unknown}")
        if not v:
            raise ValueError("a capability must produce at least one semantic type")
        return v

    @model_validator(mode="after")
    def _side_effect_rules(self) -> "CapabilityManifest":
        se = self.side_effects
        if se.charges_payment and self.approval not in ("payment", "high_risk"):
            raise ValueError("payment capabilities require payment approval")
        if se.deletes_data and self.approval != "high_risk":
            raise ValueError("deleting capabilities require high_risk approval")
        if (se.external and se.writes_data) and self.approval == "none":
            raise ValueError("external write capabilities require an approval policy")
        if not self.idempotent and self.execution.retry.strategy == "safe_retry" and se.writes_data:
            raise ValueError("non-idempotent write capabilities must not use safe_retry")
        return self

    @property
    def key(self) -> str:
        return f"{self.id}@{self.version}"
