"""Audit trail and run-event emission. Audit details must carry identifiers/hashes, not raw sensitive content."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.logging import correlation_id
from app.core.util import new_id
from app.persistence.models import AuditEvent, RunEvent


def audit(db: Session, *, org_id: str | None, user_id: str | None, action: str, target_type: str,
          target_id: str | None, detail: dict[str, Any] | None = None, outcome: str = "success") -> None:
    db.add(AuditEvent(id=new_id("aud"), org_id=org_id, user_id=user_id, action=action, target_type=target_type,
                      target_id=target_id, outcome=outcome, detail=detail or {}, correlation_id=correlation_id.get()))


def emit(db: Session, *, task_id: str, type: str, run_id: str | None = None, node_id: str | None = None,
         data: dict[str, Any] | None = None) -> None:
    db.add(RunEvent(task_id=task_id, run_id=run_id, node_id=node_id, type=type, data=data or {}))
