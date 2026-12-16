from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_principal
from app.api.serialize import row, rows
from app.core.exceptions import AuthorizationError
from app.core.util import utcnow
from app.identity.principal import Principal
from app.persistence.audit import audit
from app.persistence.models import Conversation, ConversationMessage, Task
from app.tasks.service import get_conversation_checked, handle_message

router = APIRouter(tags=["conversations"])


class MessageIn(BaseModel):
    conversation_id: str | None = Field(default=None, max_length=40)
    text: str = Field(min_length=1, max_length=20000)
    attachment_ids: list[str] = Field(default_factory=list, max_length=20)


class ConversationPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    archived: bool | None = None


@router.post("/messages")
def post_message(body: MessageIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    """Send a chat message. Routing (new task / clarification / revision / correction) is decided server-side."""
    task = handle_message(db, p, body.conversation_id, body.text, body.attachment_ids)
    db.flush()
    return {"conversation_id": task.conversation_id, "task_id": task.id, "task_state": task.state}


@router.get("/conversations")
def list_conversations(archived: bool = False, q: str | None = Query(default=None, max_length=200),
                       p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> list[dict]:
    stmt = select(Conversation).where(Conversation.org_id == p.org_id, Conversation.user_id == p.user_id,
                                      Conversation.deleted_at.is_(None), Conversation.archived.is_(archived))
    if q:
        stmt = stmt.where(Conversation.title.ilike(f"%{q}%"))
    convs = db.scalars(stmt.order_by(Conversation.updated_at.desc()).limit(200)).all()
    out = []
    for c in convs:
        last = db.scalars(select(Task).where(Task.conversation_id == c.id).order_by(Task.created_at.desc())).first()
        out.append({**row(c), "last_task": {"id": last.id, "state": last.state, "category": last.category,
                                            "final_status": last.final_status} if last else None})
    return out


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    c = get_conversation_checked(db, p, conversation_id)
    msgs = db.scalars(select(ConversationMessage).where(ConversationMessage.conversation_id == c.id)
                      .order_by(ConversationMessage.created_at)).all()
    tasks = db.scalars(select(Task).where(Task.conversation_id == c.id).order_by(Task.created_at)).all()
    return {**row(c), "messages": rows(msgs), "tasks": rows(tasks, exclude={"row_version"})}


@router.patch("/conversations/{conversation_id}")
def patch_conversation(conversation_id: str, body: ConversationPatch, p: Principal = Depends(get_principal),
                       db: Session = Depends(get_db, scope="function")) -> dict:
    c = get_conversation_checked(db, p, conversation_id)
    if c.user_id != p.user_id:
        raise AuthorizationError("Only the owner can change a conversation")
    if body.title is not None:
        c.title = body.title
    if body.archived is not None:
        c.archived = body.archived
    return row(c)


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    """Soft delete: hidden from the user; runs, evidence and audit records are retained for accountability."""
    c = get_conversation_checked(db, p, conversation_id)
    if c.user_id != p.user_id:
        raise AuthorizationError("Only the owner can delete a conversation")
    c.deleted_at = utcnow()
    audit(db, org_id=p.org_id, user_id=p.user_id, action="conversation.delete", target_type="conversation",
          target_id=c.id)
    return {"deleted": True}
