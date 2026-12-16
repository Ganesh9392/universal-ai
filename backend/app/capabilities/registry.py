"""Capability registry: versioned manifests in the database, handlers from a code allowlist.

A manifest can only reference a handler key that exists in ``HANDLERS``. Registering a capability through
the API therefore configures existing, reviewed code; it can never inject new executable code.

Lifecycle: draft -> testing -> validated -> published -> deprecated/disabled. Only published versions are
visible to discovery and executable by the runtime.
"""
from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.capabilities.base import CapabilityHandler
from app.capabilities.handlers.booking import (ChangeBookingHandler, CreateBookingHandler,
                                               ParseBookingReferenceHandler, PrepareBookingRequestHandler,
                                               SearchOffersHandler, SelectOfferHandler, VerifyBookingHandler)
from app.capabilities.handlers.documents import DocumentParseHandler
from app.capabilities.handlers.extraction import ExtractionValidationHandler, StructuredExtractionHandler
from app.capabilities.handlers.knowledge import (AnswerHandler, CompareVersionsHandler, PolicyCheckHandler,
                                                 RetrieveHandler)
from app.capabilities.handlers.reporting import ReportHandler
from app.contracts.capability import LIFECYCLE_TRANSITIONS, CapabilityManifest, LifecycleStatus
from app.contracts.evidence import Check
from app.contracts.types import TYPES
from app.core.exceptions import ConflictError, InvalidInputError, NotFoundError
from app.core.util import new_id, utcnow
from app.persistence.models import CapabilityDefinition, CapabilityVersion

MANIFEST_DIR = Path(__file__).parent / "manifests"

HANDLERS: dict[str, CapabilityHandler] = {h.key: h for h in [
    DocumentParseHandler(), StructuredExtractionHandler(), ExtractionValidationHandler(), RetrieveHandler(),
    AnswerHandler(), CompareVersionsHandler(), PolicyCheckHandler(), PrepareBookingRequestHandler(),
    SearchOffersHandler(), SelectOfferHandler(), CreateBookingHandler(), VerifyBookingHandler(),
    ParseBookingReferenceHandler(), ChangeBookingHandler(), ReportHandler()]}

KNOWN_VERIFICATION = {"document_integrity", "provenance_grounding", "pydantic_schema_validation",
                      "retrieval_authorization", "citation_grounding", "version_provenance", "policy_citation",
                      "booking_request_completeness", "offer_consistency", "selection_consistency",
                      "connector_read_back", "reference_exists", "artifact_integrity"}


def get_handler(key: str) -> CapabilityHandler:
    if key not in HANDLERS:
        raise NotFoundError(f"No handler '{key}' is registered in code")
    return HANDLERS[key]


def parse_manifest(raw: dict) -> CapabilityManifest:
    try:
        m = CapabilityManifest.model_validate(raw)
    except Exception as exc:
        raise InvalidInputError("Invalid capability manifest", details={"errors": str(exc)[:2000]}) from exc
    if m.handler not in HANDLERS:
        raise InvalidInputError(f"Manifest references unknown handler '{m.handler}'",
                                details={"available_handlers": sorted(HANDLERS)})
    return m


def run_tests(m: CapabilityManifest) -> tuple[bool, list[Check]]:
    """Static validation of a manifest + handler self-tests (no side effects)."""
    checks = [Check(name="manifest_schema", passed=True),
              Check(name="handler_exists", passed=m.handler in HANDLERS, detail=m.handler),
              Check(name="verification_strategy_known", passed=m.verification in KNOWN_VERIFICATION,
                    detail=m.verification),
              Check(name="produced_types_registered", passed=all(t in TYPES for t in m.produces)),
              Check(name="side_effects_have_approval",
                    passed=not (m.side_effects.external and m.side_effects.writes_data) or m.approval != "none"),
              Check(name="non_idempotent_writes_not_retried",
                    passed=m.idempotent or not m.side_effects.writes_data or m.execution.retry.strategy == "none")]
    if m.handler in HANDLERS:
        checks += HANDLERS[m.handler].self_test(m)
    return all(c.passed for c in checks), checks


def sync_builtin_manifests(db: Session) -> list[str]:
    """Load manifests shipped with the code. New versions are tested and published; admin status changes
    (e.g. disabling) on existing versions are preserved."""
    changed = []
    for path in sorted(MANIFEST_DIR.glob("*.json")):
        m = parse_manifest(json.loads(path.read_text(encoding="utf-8")))
        if db.get(CapabilityDefinition, m.id) is None:
            db.add(CapabilityDefinition(id=m.id, name=m.name, category=m.category))
            db.flush()
        row = db.scalar(select(CapabilityVersion).where(CapabilityVersion.capability_id == m.id,
                                                        CapabilityVersion.version == m.version))
        dumped = m.model_dump(mode="json")
        if row is None:
            ok, checks = run_tests(m)
            db.add(CapabilityVersion(id=new_id("capv"), capability_id=m.id, version=m.version, manifest=dumped,
                                     status=(LifecycleStatus.PUBLISHED if ok else LifecycleStatus.DRAFT).value,
                                     test_status="passed" if ok else "failed",
                                     test_report={"checks": [c.model_dump() for c in checks]},
                                     published_at=utcnow() if ok else None, created_by="system"))
            changed.append(m.key)
        elif row.manifest != dumped:
            row.manifest = dumped  # same version, updated metadata from code
            changed.append(m.key)
    db.flush()
    return changed


def register(db: Session, raw: dict, user_id: str) -> CapabilityVersion:
    m = parse_manifest(raw)
    if db.scalar(select(CapabilityVersion).where(CapabilityVersion.capability_id == m.id,
                                                 CapabilityVersion.version == m.version)):
        raise ConflictError(f"{m.key} already exists; bump the version")
    if db.get(CapabilityDefinition, m.id) is None:
        db.add(CapabilityDefinition(id=m.id, name=m.name, category=m.category))
        db.flush()
    row = CapabilityVersion(id=new_id("capv"), capability_id=m.id, version=m.version,
                            manifest=m.model_dump(mode="json"), status=LifecycleStatus.DRAFT.value,
                            test_status="not_run", created_by=user_id)
    db.add(row)
    db.flush()
    return row


def get_version(db: Session, capability_id: str, version: str | None = None) -> CapabilityVersion:
    q = select(CapabilityVersion).where(CapabilityVersion.capability_id == capability_id)
    if version:
        q = q.where(CapabilityVersion.version == version)
    rows = db.scalars(q).all()
    if not rows:
        raise NotFoundError(f"Capability {capability_id}{'@' + version if version else ''} not found")
    return max(rows, key=lambda r: tuple(int(x) for x in r.version.split(".")))


def test_version(db: Session, row: CapabilityVersion) -> CapabilityVersion:
    ok, checks = run_tests(parse_manifest(row.manifest))
    if row.status == LifecycleStatus.DRAFT.value:
        row.status = LifecycleStatus.TESTING.value
    row.test_status = "passed" if ok else "failed"
    row.test_report = {"checks": [c.model_dump() for c in checks], "at": utcnow().isoformat()}
    if ok and row.status == LifecycleStatus.TESTING.value:
        row.status = LifecycleStatus.VALIDATED.value
    return row


def transition(db: Session, row: CapabilityVersion, target: LifecycleStatus) -> CapabilityVersion:
    cur = LifecycleStatus(row.status)
    if target not in LIFECYCLE_TRANSITIONS[cur]:
        raise ConflictError(f"Cannot move capability from {cur.value} to {target.value}")
    if target == LifecycleStatus.PUBLISHED and row.test_status != "passed":
        raise ConflictError("Only versions whose tests passed can be published")
    row.status = target.value
    if target == LifecycleStatus.PUBLISHED:
        row.published_at = utcnow()
    return row


def published_manifests(db: Session) -> list[CapabilityManifest]:
    rows = db.scalars(select(CapabilityVersion).where(CapabilityVersion.status == LifecycleStatus.PUBLISHED.value)).all()
    latest: dict[str, CapabilityVersion] = {}
    for r in rows:
        cur = latest.get(r.capability_id)
        if cur is None or tuple(map(int, r.version.split("."))) > tuple(map(int, cur.version.split("."))):
            latest[r.capability_id] = r
    return [CapabilityManifest.model_validate(r.manifest) for r in latest.values()]


def published_manifest(db: Session, capability_id: str, version: str) -> CapabilityManifest | None:
    row = db.scalar(select(CapabilityVersion).where(CapabilityVersion.capability_id == capability_id,
                                                    CapabilityVersion.version == version))
    if row is None or row.status != LifecycleStatus.PUBLISHED.value:
        return None
    return CapabilityManifest.model_validate(row.manifest)


def any_manifest(db: Session, capability_id: str, version: str) -> CapabilityManifest | None:
    row = db.scalar(select(CapabilityVersion).where(CapabilityVersion.capability_id == capability_id,
                                                    CapabilityVersion.version == version))
    return CapabilityManifest.model_validate(row.manifest) if row else None
