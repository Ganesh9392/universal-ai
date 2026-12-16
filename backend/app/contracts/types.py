"""Semantic data types: the type system of the workflow compiler.

Capabilities declare which semantic types they consume and produce. The compiler chains capabilities by
type (backward chaining from the contract's expected outcomes) and type-checks every edge. At runtime every
value flowing along an edge is validated against the JSON Schema registered here.

A type with ``implemented_by_platform=False`` is part of the vocabulary (so the interpreter can recognise the
request) but no registered capability produces it yet: requesting it yields a Capability Gap Report.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator

from app.core.exceptions import InvalidInputError


@dataclass(frozen=True)
class SemanticType:
    name: str
    description: str
    schema: dict[str, Any]
    sensitive: bool = False
    base_input: bool = False  # provided by the platform from the task itself, not produced by a capability
    examples_of_producers: list[str] = field(default_factory=list)


def _obj(required: list[str], props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "required": required, "properties": props}


_RECORD = _obj(
    ["record_id", "data", "provenance", "missing_required"],
    {
        "record_id": {"type": "string"},
        "source": {"type": ["object", "null"]},
        "data": {"type": "object"},
        "provenance": {"type": "object"},
        "missing_required": {"type": "array", "items": {"type": "string"}},
        "ambiguous": {"type": "array"},
        "method": {"type": "string"},
    },
)

_PASSAGE = _obj(
    ["chunk_id", "document_id", "text", "score"],
    {
        "chunk_id": {"type": "string"},
        "document_id": {"type": "string"},
        "title": {"type": "string"},
        "section": {"type": ["string", "null"]},
        "page": {"type": ["integer", "null"]},
        "text": {"type": "string"},
        "score": {"type": "number"},
    },
)

TYPES: dict[str, SemanticType] = {}


def _register(t: SemanticType) -> None:
    TYPES[t.name] = t


_register(SemanticType("user_request", "The user's natural-language request for this task.",
                       _obj(["text"], {"text": {"type": "string"}, "received_at": {"type": "string"}}), base_input=True))
_register(SemanticType("uploaded_files", "Files the user attached to the task.",
                       _obj(["files"], {"files": {"type": "array", "items": _obj(["artifact_id", "filename"], {
                           "artifact_id": {"type": "string"}, "filename": {"type": "string"}})}}), base_input=True))
_register(SemanticType("document_texts", "Text and structure extracted from uploaded documents.",
                       _obj(["documents"], {"documents": {"type": "array", "items": _obj(
                           ["artifact_id", "filename", "text"], {"artifact_id": {"type": "string"},
                                                                 "filename": {"type": "string"},
                                                                 "text": {"type": "string"}})}}), sensitive=True))
_register(SemanticType("extracted_records", "Schema-constrained records extracted from text, with provenance.",
                       _obj(["schema_id", "records"], {"schema_id": {"type": "string"},
                                                       "records": {"type": "array", "items": _RECORD}}), sensitive=True))
_register(SemanticType("validated_records", "Extracted records after schema validation and completeness checks.",
                       _obj(["schema_id", "records", "complete"], {"schema_id": {"type": "string"},
                                                                   "records": {"type": "array", "items": _RECORD},
                                                                   "complete": {"type": "boolean"}}), sensitive=True))
_register(SemanticType("retrieved_passages", "Authorized passages retrieved from a knowledge collection.",
                       _obj(["collection", "query", "passages"], {"collection": {"type": "string"},
                                                                  "query": {"type": "string"},
                                                                  "passages": {"type": "array", "items": _PASSAGE}}),
                       sensitive=True))
_register(SemanticType("policy_passages", "Passages retrieved from the organisation's policy collection.",
                       _obj(["collection", "query", "passages"], {"collection": {"type": "string"},
                                                                  "query": {"type": "string"},
                                                                  "passages": {"type": "array", "items": _PASSAGE}})))
_register(SemanticType("grounded_answer", "An answer whose claims cite retrieved evidence, or an explicit abstention.",
                       _obj(["answer", "abstained", "claims", "citations"], {
                           "answer": {"type": "string"}, "abstained": {"type": "boolean"},
                           "claims": {"type": "array"}, "citations": {"type": "array"}}), sensitive=True))
_register(SemanticType("version_comparison", "Differences between versions of the same document, with citations.",
                       _obj(["document_group", "versions", "changes"], {"document_group": {"type": "string"},
                                                                         "versions": {"type": "array"},
                                                                         "changes": {"type": "array"}})))
_register(SemanticType("policy_assessment", "Result of checking a record against organisational policy.",
                       _obj(["compliant", "findings"], {"compliant": {"type": "boolean"},
                                                        "findings": {"type": "array"}})))
_register(SemanticType("booking_request", "Validated parameters for a booking with a specific provider domain.",
                       _obj(["provider_domain", "params"], {"provider_domain": {"type": "string"},
                                                            "params": {"type": "object"}})))
_register(SemanticType("booking_offers", "Available offers/slots returned by a booking connector.",
                       _obj(["provider_domain", "offers", "sandbox"], {"provider_domain": {"type": "string"},
                                                                       "offers": {"type": "array"},
                                                                       "sandbox": {"type": "boolean"}})))
_register(SemanticType("booking_selection", "The single offer chosen for booking and the parameters to use.",
                       _obj(["provider_domain", "offer", "params"], {"provider_domain": {"type": "string"},
                                                                     "offer": {"type": "object"},
                                                                     "params": {"type": "object"}})))
_register(SemanticType("booking_confirmation", "A booking created in the source system (connector response).",
                       _obj(["booking_id", "status", "provider_domain", "sandbox"], {
                           "booking_id": {"type": "string"}, "status": {"type": "string"},
                           "provider_domain": {"type": "string"}, "sandbox": {"type": "boolean"}})))
_register(SemanticType("booking_reference", "Identifies an existing booking, plus requested changes.",
                       _obj(["booking_id"], {"booking_id": {"type": "string"}, "new_date": {"type": ["string", "null"]},
                                             "new_time": {"type": ["string", "null"]}})))
_register(SemanticType("booking_change", "Result of cancelling or rescheduling a booking.",
                       _obj(["booking_id", "operation", "status"], {"booking_id": {"type": "string"},
                                                                    "operation": {"type": "string"},
                                                                    "status": {"type": "string"}})))
_register(SemanticType("booking_verification", "Independent read-back of a booking from the source system.",
                       _obj(["booking_id", "verified", "checks"], {"booking_id": {"type": "string"},
                                                                   "verified": {"type": "boolean"},
                                                                   "checks": {"type": "array"}})))
_register(SemanticType("report_file", "A generated report stored as an artifact.",
                       _obj(["artifact_id", "filename", "format"], {"artifact_id": {"type": "string"},
                                                                    "filename": {"type": "string"},
                                                                    "format": {"type": "string"}})))

# Vocabulary the platform recognises but cannot yet produce (no registered capability). Requests for these
# produce a Capability Gap Report instead of an improvised execution path.
for _name, _desc in [
    ("translated_text", "Text translated into another language."),
    ("outbound_message", "An email/SMS/message sent to an external party."),
    ("payment_receipt", "A payment charged to a payment method."),
    ("sql_result", "Rows returned from a governed SQL query."),
    ("data_analysis", "Statistical analysis over a tabular dataset."),
]:
    _register(SemanticType(_name, _desc, {"type": "object"}))


_validators: dict[str, Draft202012Validator] = {}


def get_type(name: str) -> SemanticType:
    if name not in TYPES:
        raise InvalidInputError(f"Unknown semantic type '{name}'")
    return TYPES[name]


def validate_value(type_name: str, value: Any) -> list[str]:
    """Return a list of schema violations (empty when valid)."""
    t = get_type(type_name)
    v = _validators.get(type_name)
    if v is None:
        v = _validators[type_name] = Draft202012Validator(t.schema)
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in v.iter_errors(value)][:20]
