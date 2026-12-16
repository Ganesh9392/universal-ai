from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_principal
from app.core.exceptions import AuthenticationError
from app.core.security import create_access_token, verify_password
from app.identity.principal import Principal, load_principal
from app.persistence.audit import audit
from app.persistence.models import Organization, User

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


@router.post("/login")
def login(body: LoginIn, db: Session = Depends(get_db, scope="function")) -> dict:
    user = db.scalar(select(User).where(User.username == body.username))
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        audit(db, org_id=user.org_id if user else None, user_id=user.id if user else None, action="auth.login",
              target_type="user", target_id=body.username[:80], outcome="denied")
        db.commit()
        raise AuthenticationError("Invalid username or password")
    p = load_principal(db, user.id)
    audit(db, org_id=p.org_id, user_id=p.user_id, action="auth.login", target_type="user", target_id=p.user_id)
    org = db.get(Organization, p.org_id)
    return {"access_token": create_access_token(p.user_id, p.org_id), "token_type": "bearer",
            "user": {**p.to_public(), "org_name": org.name if org else p.org_id}}


@router.get("/me")
def me(p: Principal = Depends(get_principal), db: Session = Depends(get_db, scope="function")) -> dict:
    org = db.get(Organization, p.org_id)
    return {**p.to_public(), "org_name": org.name if org else p.org_id,
            "patient_access": p.attributes.get("patient_access", [])}
