"""Artifact storage service: uploads, generated files, tenant-checked access."""
from __future__ import annotations

import hashlib
import json

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import AuthorizationError, NotFoundError
from app.core.util import new_id
from app.files.processing import extract_text, validate_upload
from app.identity.principal import Principal
from app.integrations.storage import get_store
from app.persistence.audit import audit
from app.persistence.models import Artifact


def store_upload(db: Session, principal: Principal, filename: str, data: bytes,
                 conversation_id: str | None = None) -> Artifact:
    principal.require("document.upload")
    name, ctype = validate_upload(filename, data, get_settings().max_upload_bytes)
    art_id = new_id("art")
    key = f"uploads/{art_id}"
    store = get_store()
    store.put(key, data, ctype)
    extracted = extract_text(name, data)
    text_key = None
    if extracted.text:
        text_key = f"texts/{art_id}"
        store.put(text_key, extracted.text.encode("utf-8"), "text/plain")
    art = Artifact(id=art_id, org_id=principal.org_id, owner_user_id=principal.user_id,
                   conversation_id=conversation_id, kind="upload", filename=name, content_type=ctype,
                   size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), storage_key=key,
                   processing_status=extracted.status,
                   processing_error="; ".join(extracted.warnings) or None,
                   meta={"text_key": text_key, "pages": extracted.pages, "table_count": len(extracted.tables),
                         "char_count": len(extracted.text)})
    db.add(art)
    audit(db, org_id=principal.org_id, user_id=principal.user_id, action="file.upload", target_type="artifact",
          target_id=art_id, detail={"sha256": art.sha256, "size": art.size_bytes, "status": art.processing_status})
    return art


def store_generated(db: Session, *, org_id: str, user_id: str, task_id: str, run_id: str, filename: str,
                    content_type: str, data: bytes, meta: dict | None = None) -> Artifact:
    art_id = new_id("art")
    key = f"generated/{art_id}"
    get_store().put(key, data, content_type)
    art = Artifact(id=art_id, org_id=org_id, owner_user_id=user_id, task_id=task_id, run_id=run_id,
                   kind="generated", filename=filename, content_type=content_type, size_bytes=len(data),
                   sha256=hashlib.sha256(data).hexdigest(), storage_key=key, processing_status="stored",
                   meta=meta or {})
    db.add(art)
    return art


def get_artifact_checked(db: Session, principal: Principal, artifact_id: str) -> Artifact:
    art = db.get(Artifact, artifact_id)
    if art is None or art.deleted_at is not None or art.org_id != principal.org_id:
        raise NotFoundError("Artifact not found")  # same answer for other tenants: no existence leak
    if art.owner_user_id != principal.user_id and not principal.has("audit.read"):
        raise AuthorizationError("Not allowed to access this artifact")
    return art


def read_text(art: Artifact) -> str:
    key = (art.meta or {}).get("text_key")
    return get_store().get(key).decode("utf-8") if key else ""


def read_bytes(art: Artifact) -> bytes:
    return get_store().get(art.storage_key)


def to_public(art: Artifact) -> dict:
    return {"artifact_id": art.id, "filename": art.filename, "content_type": art.content_type,
            "size_bytes": art.size_bytes, "sha256": art.sha256, "kind": art.kind,
            "processing_status": art.processing_status, "processing_error": art.processing_error,
            "created_at": art.created_at.isoformat() if art.created_at else None,
            "pages": len((art.meta or {}).get("pages") or []), "char_count": (art.meta or {}).get("char_count")}


def dumps(value) -> bytes:  # noqa: ANN001
    return json.dumps(value, indent=2, default=str).encode("utf-8")
