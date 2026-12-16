from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_principal
from app.core.config import get_settings
from app.core.exceptions import AuthorizationError, InvalidInputError
from app.core.util import utcnow
from app.files.service import get_artifact_checked, read_bytes, store_upload, to_public
from app.identity.principal import Principal
from app.persistence.audit import audit

router = APIRouter(prefix="/files", tags=["files"])


@router.post("")
async def upload(file: UploadFile = File(...), conversation_id: str | None = Form(default=None),
                 p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    limit = get_settings().max_upload_bytes
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise InvalidInputError(f"File exceeds the {limit // (1024 * 1024)} MB limit")
    art = store_upload(db, p, file.filename or "upload", data, conversation_id)
    db.flush()
    return to_public(art)


@router.get("/{artifact_id}")
def get_file(artifact_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    return to_public(get_artifact_checked(db, p, artifact_id))


@router.get("/{artifact_id}/download")
def download(artifact_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> Response:
    art = get_artifact_checked(db, p, artifact_id)
    audit(db, org_id=p.org_id, user_id=p.user_id, action="file.download", target_type="artifact", target_id=art.id)
    return Response(content=read_bytes(art), media_type=art.content_type, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(art.filename)}",
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"})


@router.delete("/{artifact_id}")
def delete_file(artifact_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    art = get_artifact_checked(db, p, artifact_id)
    if art.owner_user_id != p.user_id:
        raise AuthorizationError("Only the owner can delete a file")
    art.deleted_at = utcnow()
    audit(db, org_id=p.org_id, user_id=p.user_id, action="file.delete", target_type="artifact", target_id=art.id)
    return {"deleted": True}
