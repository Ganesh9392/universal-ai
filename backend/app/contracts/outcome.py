"""Outcome Contract: the structured, versioned definition of what a task must achieve.

The contract — not a free-form prompt — is what the compiler plans against, what the policy engine checks,
and what the verifier measures the final result against.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.contracts.types import TYPES


class TaskCategory(str, Enum):
    ACTION = "action"
    EXTRACTION = "extraction"
    KNOWLEDGE = "knowledge"
    MIXED = "mixed"
    UNSUPPORTED = "unsupported"


class DataSensitivity(str, Enum):
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"  # e.g. clinical records

    @property
    def rank(self) -> int:
        return ["public", "internal", "confidential", "restricted"].index(self.value)


class ExpectedOutcome(BaseModel):
    outcome_type: str
    description: str
    required: bool = True

    @field_validator("outcome_type")
    @classmethod
    def _known(cls, v: str) -> str:
        if v not in TYPES:
            # Unknown outcome types are allowed (they become capability gaps) but must be identifier-like.
            if not v.replace("_", "").isalnum():
                raise ValueError("outcome_type must be an identifier")
        return v


class InputRequirement(BaseModel):
    name: str
    description: str
    source: Literal["user", "attachment", "derived"] = "user"
    mandatory: bool = True


class InputValue(BaseModel):
    value: Any
    status: Literal["confirmed", "assumed", "derived"]
    source: str  # e.g. "user_message:msg_x", "attachment:art_y", "default"
    note: str | None = None


class SideEffectPolicy(BaseModel):
    allow_external_writes: bool = False
    allow_payments: bool = False
    allow_deletes: bool = False
    allow_external_communication: bool = False


class RecoveryPolicy(BaseModel):
    max_retries: int = Field(default=3, ge=0, le=10)
    compensate_on_failure: bool = True


class ResourceBudget(BaseModel):
    max_nodes: int = Field(default=25, ge=1, le=200)
    max_model_calls: int = Field(default=20, ge=0, le=500)
    max_runtime_seconds: int = Field(default=600, ge=10, le=86_400)


class OutcomeContract(BaseModel):
    model_config = ConfigDict(use_enum_values=False)

    contract_id: str
    task_id: str
    contract_version: int = 1
    objective: str
    task_category: TaskCategory
    domain: str | None = Field(default=None, description="Configured domain profile, e.g. florist, clinic, hss")
    expected_outcomes: list[ExpectedOutcome]
    required_inputs: list[InputRequirement] = []
    available_inputs: dict[str, InputValue] = {}
    input_schemas: dict[str, Any] = {}
    output_schemas: dict[str, Any] = {}
    preconditions: list[str] = []
    allowed_capabilities: list[str] = Field(default_factory=list, description="Empty = any published capability")
    prohibited_capabilities: list[str] = []
    required_permissions: list[str] = []
    data_sensitivity: DataSensitivity = DataSensitivity.INTERNAL
    side_effect_policy: SideEffectPolicy = SideEffectPolicy()
    approval_requirements: list[str] = []
    evidence_requirements: list[str] = []
    success_criteria: list[str] = []
    failure_conditions: list[str] = []
    recovery_policy: RecoveryPolicy = RecoveryPolicy()
    resource_budget: ResourceBudget = ResourceBudget()
    deadline: datetime | None = None
    assumptions: list[str] = Field(default_factory=list, description="Things inferred, not confirmed by the user")
    open_questions: list[dict[str, Any]] = []
    parameters: dict[str, Any] = Field(default_factory=dict, description="Task-specific metadata")
    interpretation: dict[str, Any] = Field(default_factory=dict, description="How the request was interpreted")
    created_at: datetime
    updated_at: datetime

    def outcome_types(self, required_only: bool = False) -> list[str]:
        return [o.outcome_type for o in self.expected_outcomes if o.required or not required_only]
