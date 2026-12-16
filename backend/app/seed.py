"""Idempotent seed: organizations, roles, demo users, model profiles, capabilities, knowledge collections
(synthetic documents) and the SANDBOX booking catalog.

Demo users share the password from SEED_PASSWORD (development only).
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.capabilities.registry import sync_builtin_manifests
from app.core.config import REPO_DIR, get_settings
from app.core.security import hash_password
from app.identity.principal import PERMISSIONS, ROLES
from app.knowledge.service import ingest_document
from app.persistence.models import (KnowledgeCollection, KnowledgeDocument, ModelProfile, Organization, Permission,
                                    Role, RolePermission, SandboxItem, SandboxSlot, User, UserRole)

EXAMPLES = REPO_DIR / "examples"

ORGS = [("org_acme", "acme", "Acme Health & Logistics (demo)"), ("org_globex", "globex", "Globex Industries (demo)")]
USERS = [
    ("usr_admin", "org_acme", "admin", "Ada Admin", ["admin"], {}),
    ("usr_ops", "org_acme", "ops", "Omar Operator", ["operator"], {}),
    ("usr_clin", "org_acme", "clinician", "Dr. Chitra Clinician", ["clinician"],
     {"patient_access": ["HSS-P1001", "HSS-P1002"]}),
    ("usr_arch", "org_acme", "archivist", "Arun Archivist", ["archivist"], {}),
    ("usr_view", "org_acme", "viewer", "Vera Viewer", ["viewer"], {}),
    ("usr_globex", "org_globex", "globex", "Gita Globex", ["operator", "archivist"], {}),
]
COLLECTIONS = [
    ("hss_charts", "org_acme", "HSS - Tristate Chronic Care Charts", "hss", "knowledge.hss.read", True, "knowledge_hss"),
    ("ess_archive", "org_acme", "ESS - World Archives", "ess", "knowledge.ess.read", False, "knowledge_ess"),
    ("logistics_policies", "org_acme", "Acme Logistics Policies", "logistics", "knowledge.policy.read", False,
     "logistics_policy"),
    ("globex_archive", "org_globex", "Globex Archive", "ess", "knowledge.ess.read", False, "knowledge_globex"),
]


def parse_front_matter(text: str) -> tuple[dict, str]:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, m.group(2)


def seed_identity(db: Session) -> None:
    for pid, desc in PERMISSIONS.items():
        if db.get(Permission, pid) is None:
            db.add(Permission(id=pid, description=desc))
    for rid, (desc, perms) in ROLES.items():
        if db.get(Role, rid) is None:
            db.add(Role(id=rid, description=desc))
    db.flush()
    existing = {(rp.role_id, rp.permission_id) for rp in db.scalars(select(RolePermission))}
    for rid, (_, perms) in ROLES.items():
        for p in perms:
            if (rid, p) not in existing:
                db.add(RolePermission(role_id=rid, permission_id=p))
    for oid, slug, name in ORGS:
        if db.get(Organization, oid) is None:
            db.add(Organization(id=oid, slug=slug, name=name))
    db.flush()
    pw = hash_password(get_settings().seed_password)
    for uid, org, username, display, roles, attrs in USERS:
        if db.get(User, uid) is None:
            db.add(User(id=uid, org_id=org, username=username, display_name=display, password_hash=pw, attributes=attrs))
            db.flush()
            for r in roles:
                db.add(UserRole(user_id=uid, role_id=r))


def seed_models(db: Session) -> None:
    profiles = [
        ("mp_vllm", "self-hosted-vllm", "openai_compat", get_settings().openai_compat_model or "configured-model",
         ["intent", "planning", "extraction", "answer", "summarization"], "restricted", 5, None,
         {"note": "Self-hosted OpenAI-compatible endpoint (e.g. vLLM). Approved for restricted data because it runs "
                  "inside your infrastructure. Needs OPENAI_COMPAT_BASE_URL."}),
        ("mp_hosted", "hosted-llm", "openai_compat", get_settings().hosted_llm_model,
         ["intent", "planning", "extraction", "answer", "summarization"], "confidential", 8, "HOSTED_LLM_API_KEY",
         {"hosted": True, "base_url_setting": "HOSTED_LLM_BASE_URL", "model_setting": "HOSTED_LLM_MODEL",
          "timeout_seconds": 60,
          "note": "Hosted OpenAI-compatible API (default: Groq). Third-party service: approved up to confidential "
                  "data; NOT for restricted clinical data. Needs HOSTED_LLM_API_KEY."}),
        ("mp_claude", "claude-primary", "anthropic", "claude-opus-5-5",
         ["intent", "planning", "extraction", "answer", "summarization"], "confidential", 10, "ANTHROPIC_API_KEY",
         {"effort": "medium", "server_side_fallbacks": True,
          "note": "External provider: approved up to confidential data; NOT for restricted clinical data."}),
        ("mp_rules", "rules-engine", "deterministic", "rules-v1",
         ["intent", "planning", "extraction", "answer", "summarization", "rerank"], "restricted", 1000, None,
         {"note": "Deterministic rule-based fallback. Not an LLM; outputs are labelled method=rules."}),
    ]
    for pid, name, provider, model, purposes, sens, prio, secret, settings in profiles:
        if db.get(ModelProfile, pid) is None:
            db.add(ModelProfile(id=pid, name=name, provider=provider, model=model, purposes=purposes,
                                max_sensitivity=sens, priority=prio, secret_ref=secret, settings=settings))


def seed_knowledge(db: Session) -> None:
    for cid, org, name, domain, perm, scoped, folder in COLLECTIONS:
        if db.get(KnowledgeCollection, cid) is None:
            db.add(KnowledgeCollection(id=cid, org_id=org, name=name, domain=domain, required_permission=perm,
                                       patient_scoped=scoped, synthetic=True,
                                       description=f"SYNTHETIC demo collection loaded from examples/{folder}"))
            db.flush()
        for path in sorted((EXAMPLES / folder).glob("*.md")):
            uri = f"examples/{folder}/{path.name}"
            if db.scalar(select(KnowledgeDocument.id).where(KnowledgeDocument.source_uri == uri,
                                                            KnowledgeDocument.collection_id == cid)):
                continue
            meta, body = parse_front_matter(path.read_text(encoding="utf-8"))
            ingest_document(db, org_id=org, collection_id=cid, title=meta.get("title", path.stem), text=body,
                            source_uri=uri, doc_group=meta.get("doc_group"), version_label=meta.get("version"),
                            version_status=meta.get("status", "unknown"),
                            doc_date=date.fromisoformat(meta["date"]) if meta.get("date") else None,
                            patient_id=meta.get("patient_id"), meta={"synthetic": True})


def seed_sandbox(db: Session, today: date | None = None) -> None:
    if db.scalar(select(SandboxItem.id).limit(1)):
        return
    today = today or date.today()
    items = [
        ("flo_bp_roses", "florist", "Bloom & Petal - Roses", {"product": "roses", "colors": ["red", "white", "pink"],
                                                              "max_stems": 100, "price_unit": "stem"}, 60, "Bengaluru"),
        ("flo_bp_lilies", "florist", "Bloom & Petal - Lilies", {"product": "lilies", "colors": ["white", "pink"],
                                                                "max_stems": 50, "price_unit": "stem"}, 90, "Bengaluru"),
        ("flo_cf_roses", "florist", "Chennai Florals - Roses", {"product": "roses", "colors": ["red", "yellow"],
                                                                "max_stems": 60, "price_unit": "stem"}, 55, "Chennai"),
        ("doc_rao", "clinic", "Dr. Ananya Rao - Heartline Clinic", {"specialty": "cardiology"}, 1200, "Bengaluru"),
        ("doc_shetty", "clinic", "Dr. Vikram Shetty - CityCare Hospital", {"specialty": "cardiology"}, 1500, "Bengaluru"),
        ("doc_nair", "clinic", "Dr. Meera Nair - SkinFirst", {"specialty": "dermatology"}, 900, "Chennai"),
        ("doc_pillai", "clinic", "Dr. Arjun Pillai - Family Health", {"specialty": "general_medicine"}, 600, "Mumbai"),
        ("frt_deccan", "freight", "Deccan Roadways (20 ft truck)", {"vehicle_type": "truck_20ft", "max_weight_kg": 7000,
                                                                     "hazardous_allowed": False, "lanes": [
                ["Bengaluru", "Chennai"], ["Chennai", "Bengaluru"], ["Bengaluru", "Hyderabad"]]}, 18500, "Bengaluru"),
        ("frt_safehaul", "freight", "SafeHaul Hazmat (32 ft truck)", {"vehicle_type": "truck_32ft", "max_weight_kg": 15000,
                                                                       "hazardous_allowed": True, "lanes": [
                ["Bengaluru", "Chennai"], ["Mumbai", "Pune"]]}, 32000, "Bengaluru"),
        ("frt_metro", "freight", "Metro LCV", {"vehicle_type": "lcv", "max_weight_kg": 1500, "hazardous_allowed": False,
                                               "lanes": [["Bengaluru", "Mysuru"]]}, 6500, "Bengaluru"),
    ]
    for iid, domain, name, attrs, price, city in items:
        db.add(SandboxItem(id=iid, domain=domain, name=name, attributes=attrs, price=price, city=city))
    db.flush()
    n = 0
    for day in range(0, 45):
        d = today + timedelta(days=day)
        for iid, domain, *_ in items:
            if domain == "florist":
                cap = 0 if (iid == "flo_bp_roses" and day == 3) else 5
                slots = [(None, cap)]
            elif domain == "clinic":
                if d.weekday() == 6 or (iid == "doc_shetty" and d.weekday() not in (0, 2, 4)):
                    continue
                slots = [("10:00", 1), ("11:30", 1), ("15:00", 1)] if iid != "doc_shetty" else [("09:00", 1), ("17:00", 1)]
            else:
                slots = [(None, 2)]
            for t, cap in slots:
                n += 1
                db.add(SandboxSlot(id=f"slot_{n:05d}", item_id=iid, slot_date=d, slot_time=t, capacity=cap, booked=0))


def seed_all(db: Session, today: date | None = None) -> dict:
    seed_identity(db)
    seed_models(db)
    db.flush()
    changed = sync_builtin_manifests(db)
    seed_knowledge(db)
    seed_sandbox(db, today)
    db.flush()
    return {"capabilities_changed": changed}


def examples_path() -> Path:
    return EXAMPLES
