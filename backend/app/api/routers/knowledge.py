from datetime import date

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_principal
from app.api.serialize import row, rows
from app.core.config import get_settings
from app.core.exceptions import InvalidInputError
from app.files.processing import extract_text, validate_upload
from app.identity.principal import Principal
from app.knowledge.service import authorized_collection, ingest_document, retrieve
from app.persistence.audit import audit
from app.persistence.models import KnowledgeChunk, KnowledgeCollection, KnowledgeDocument

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    k: int = Field(default=6, ge=1, le=20)


@router.get("/collections")
def collections(p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> list[dict]:
    out = []
    for c in db.scalars(select(KnowledgeCollection).where(KnowledgeCollection.org_id == p.org_id)):
        allowed = p.has(c.required_permission)
        docs = db.scalar(select(func.count()).select_from(KnowledgeDocument)
                         .where(KnowledgeDocument.collection_id == c.id)) if allowed else None
        out.append({**row(c), "accessible": allowed, "document_count": docs})
    return out


@router.get("/collections/{collection_id}/documents")
def documents(collection_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> list[dict]:
    coll = authorized_collection(db, p, collection_id)
    q = select(KnowledgeDocument).where(KnowledgeDocument.collection_id == coll.id)
    if coll.patient_scoped:
        q = q.where(KnowledgeDocument.patient_id.in_(p.attributes.get("patient_access", []) or ["__none__"]))
    return rows(db.scalars(q.order_by(KnowledgeDocument.doc_group, KnowledgeDocument.doc_date)), exclude={"meta"})


@router.post("/collections/{collection_id}/search")
def search(collection_id: str, body: SearchIn, p: Principal = Depends(get_principal),
           db: Session = Depends(get_db, scope="function")) -> dict:
    res = retrieve(db, p, collection_id=collection_id, query=body.query, k=body.k)
    audit(db, org_id=p.org_id, user_id=p.user_id, action="knowledge.search", target_type="collection",
          target_id=collection_id, detail={"results": len(res["passages"])})
    return res


@router.post("/collections/{collection_id}/documents")
async def ingest(collection_id: str, file: UploadFile = File(...), title: str = Form(..., max_length=300),
                 doc_group: str | None = Form(default=None, max_length=120),
                 version_label: str | None = Form(default=None, max_length=40),
                 version_status: str = Form(default="unknown", pattern="^(draft|approved|superseded|original|unknown)$"),
                 doc_date: date | None = Form(default=None), patient_id: str | None = Form(default=None, max_length=40),
                 p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    p.require("document.upload")
    coll = authorized_collection(db, p, collection_id)
    if coll.patient_scoped and patient_id and not p.can_access_patient(patient_id):
        raise InvalidInputError("You can only add documents for patients on your care list")
    data = await file.read(get_settings().max_upload_bytes + 1)
    name, _ = validate_upload(file.filename or "doc.txt", data, get_settings().max_upload_bytes)
    ex = extract_text(name, data)
    if not ex.text.strip():
        raise InvalidInputError(f"No extractable text ({ex.status}); OCR is not configured")
    doc = ingest_document(db, org_id=p.org_id, collection_id=coll.id, title=title, text=ex.text,
                          source_uri=f"upload://{name}", doc_group=doc_group, version_label=version_label,
                          version_status=version_status, doc_date=doc_date, patient_id=patient_id,
                          pages=ex.pages)
    chunks = db.scalar(select(func.count()).select_from(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id))
    audit(db, org_id=p.org_id, user_id=p.user_id, action="knowledge.ingest", target_type="knowledge_document",
          target_id=doc.id, detail={"collection": coll.id, "chunks": chunks})
    return {**row(doc, exclude={"meta"}), "chunks": chunks}
