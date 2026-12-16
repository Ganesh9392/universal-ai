"""Authenticated principal, RBAC permission resolution and tenant context.

Authorization decisions are made here from database state, never from model output.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AuthenticationError, AuthorizationError
from app.persistence.models import RolePermission, User, UserRole

PERMISSIONS: dict[str, str] = {
    "task.create": "Create tasks and send messages",
    "task.read": "Read own tasks",
    "document.upload": "Upload documents",
    "document.read": "Read uploaded documents",
    "extraction.run": "Run structured extraction",
    "extraction.logistics": "Extract logistics shipment data",
    "extraction.medical": "Extract clinical patient data (restricted)",
    "extraction.finance": "Extract invoice data",
    "knowledge.ess.read": "Search ESS world archives",
    "knowledge.hss.read": "Search HSS chronic care charts (patient-scoped)",
    "knowledge.policy.read": "Search organisational policy documents",
    "booking.search": "Search availability via booking connectors",
    "booking.create": "Create bookings via booking connectors",
    "booking.approve": "Approve booking side effects",
    "booking.change": "Cancel or reschedule bookings",
    "report.generate": "Generate report files",
    "capability.manage": "Register, test, publish and disable capabilities",
    "model.manage": "Manage model profiles",
    "audit.read": "Read audit history and all executions in the organization",
    "evaluation.run": "Run evaluation suites",
    "admin.users": "Manage users and roles",
}

ROLES: dict[str, tuple[str, list[str]]] = {
    "admin": ("Platform administrator", list(PERMISSIONS)),
    "operator": ("Operations user (logistics, florist, archives)", [
        "task.create", "task.read", "document.upload", "document.read", "extraction.run", "extraction.logistics",
        "extraction.finance", "knowledge.ess.read", "knowledge.policy.read", "booking.search", "booking.create",
        "booking.approve", "booking.change", "report.generate"]),
    "clinician": ("Clinical staff (HSS chart review, medical extraction, appointments)", [
        "task.create", "task.read", "document.upload", "document.read", "extraction.run", "extraction.medical",
        "knowledge.hss.read", "booking.search", "booking.create", "booking.approve", "booking.change",
        "report.generate"]),
    "archivist": ("Archive analyst (ESS)", [
        "task.create", "task.read", "document.upload", "document.read", "knowledge.ess.read", "report.generate"]),
    "viewer": ("Read-mostly user", ["task.create", "task.read", "knowledge.policy.read"]),
}


@dataclass
class Principal:
    user_id: str
    org_id: str
    username: str
    display_name: str
    roles: list[str]
    permissions: set[str]
    attributes: dict[str, Any] = field(default_factory=dict)

    def has(self, permission: str) -> bool:
        return permission in self.permissions

    def require(self, *permissions: str) -> None:
        missing = [p for p in permissions if p not in self.permissions]
        if missing:
            raise AuthorizationError("Missing permission", details={"missing": missing})

    @property
    def is_admin(self) -> bool:
        return "admin" in self.roles

    def can_access_patient(self, patient_id: str | None) -> bool:
        """ABAC: clinicians only see patients on their care list; admins are not granted clinical access."""
        if patient_id is None:
            return True
        return patient_id in set(self.attributes.get("patient_access", []))

    def to_public(self) -> dict[str, Any]:
        return {"user_id": self.user_id, "org_id": self.org_id, "username": self.username,
                "display_name": self.display_name, "roles": self.roles, "permissions": sorted(self.permissions)}


def load_principal(db: Session, user_id: str, org_id: str | None = None) -> Principal:
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise AuthenticationError("Unknown or inactive user")
    if org_id is not None and user.org_id != org_id:
        raise AuthenticationError("Token organization mismatch")
    roles = list(db.scalars(select(UserRole.role_id).where(UserRole.user_id == user.id)))
    perms = set(db.scalars(select(RolePermission.permission_id).where(RolePermission.role_id.in_(roles)))) if roles else set()
    return Principal(user.id, user.org_id, user.username, user.display_name, roles, perms, dict(user.attributes or {}))
