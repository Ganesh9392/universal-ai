"""Typed exception hierarchy.

Failure classification matters: the runtime only retries TransientError. Authorization, validation,
business-rule and approval failures are permanent and are never retried.
"""
from __future__ import annotations

from typing import Any


class PlatformError(Exception):
    code = "platform_error"
    http_status = 500
    retryable = False

    def __init__(self, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class NotFoundError(PlatformError):
    code = "not_found"
    http_status = 404


class AuthenticationError(PlatformError):
    code = "unauthenticated"
    http_status = 401


class AuthorizationError(PlatformError):
    code = "forbidden"
    http_status = 403


class InvalidInputError(PlatformError):
    code = "invalid_input"
    http_status = 422


class ConflictError(PlatformError):
    code = "conflict"
    http_status = 409


class IllegalStateTransition(ConflictError):
    code = "illegal_state_transition"


class CompilationError(PlatformError):
    code = "compilation_failed"
    http_status = 422


class PolicyViolation(PlatformError):
    code = "policy_violation"
    http_status = 403


class ConfigurationError(PlatformError):
    code = "configuration_error"
    http_status = 503


class ModelProviderError(PlatformError):
    code = "model_provider_error"
    http_status = 502
    retryable = True


class TransientError(PlatformError):
    """Network blips, timeouts, 5xx from a connector. Safe to retry only if the operation is idempotent."""

    code = "transient_error"
    http_status = 503
    retryable = True


class BusinessRuleError(PlatformError):
    """A connector or rule rejected the operation (e.g. no availability). Not retryable."""

    code = "business_rule"
    http_status = 422


class NeedsInput(PlatformError):
    """Raised by a capability handler when mandatory information is missing.

    The runtime pauses the node, surfaces the questions to the user, and re-executes the node with the answers.
    """

    code = "needs_input"
    http_status = 409

    def __init__(self, message: str, *, questions: list[dict[str, Any]], partial_output: Any = None):
        super().__init__(message, details={"questions": questions})
        self.questions = questions
        self.partial_output = partial_output
