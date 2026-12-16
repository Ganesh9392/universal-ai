"""Capability discovery: which published capabilities can produce a semantic type for this contract and user.

Hard constraints (lifecycle, permissions, prohibitions, allowlists, domains, parameter matches) are applied
deterministically. Ranking among survivors uses cost and a lexical relevance score; ranking can never make an
ineligible capability eligible.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.contracts.capability import CapabilityManifest
from app.contracts.outcome import OutcomeContract
from app.identity.principal import Principal
from app.knowledge.index import tokenize


@dataclass
class Discovery:
    eligible: list[CapabilityManifest] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)


def contract_domains(contract: OutcomeContract) -> set[str]:
    ds = set(contract.parameters.get("domains") or [])
    if contract.domain:
        ds.add(contract.domain)
    if contract.parameters.get("booking_domain"):
        ds.add(contract.parameters["booking_domain"])
    return ds


def producers_of(type_name: str, contract: OutcomeContract, principal: Principal,
                 published: list[CapabilityManifest]) -> Discovery:
    out = Discovery()
    domains = contract_domains(contract)
    for m in published:
        if type_name not in m.produces:
            continue
        reason = None
        if m.id in contract.prohibited_capabilities:
            reason = "prohibited by the outcome contract"
        elif contract.allowed_capabilities and m.id not in contract.allowed_capabilities:
            reason = "not in the contract's allowed capabilities"
        elif m.domains and not (set(m.domains) & domains):
            reason = f"serves domains {m.domains}, task domain is {sorted(domains) or 'unspecified'}"
        elif any(contract.parameters.get(k) != v for k, v in m.match_parameters.items()):
            reason = f"requires parameters {m.match_parameters}"
        elif (m.side_effects.external and m.side_effects.writes_data
              and not contract.side_effect_policy.allow_external_writes):
            reason = "has external side effects the contract does not allow"
        else:
            missing = [p for p in m.permissions if not principal.has(p)]
            if missing:
                reason = f"user lacks permission(s) {missing}"
        if reason:
            out.rejected.append({"capability": m.key, "reason": reason})
        else:
            out.eligible.append(m)
    words = set(tokenize(contract.objective))
    out.eligible.sort(key=lambda m: (m.cost_hint, -len(words & set(tokenize(m.description + " " + m.name))), m.id))
    return out


def search(published: list[CapabilityManifest], query: str) -> list[dict]:
    """Free-text capability search for the capability library UI (ranking only, no authorization meaning)."""
    q = set(tokenize(query))
    scored = []
    for m in published:
        text = set(tokenize(" ".join([m.id.replace(".", " "), m.name, m.description, m.category, *m.produces])))
        s = len(q & text)
        if s or not q:
            scored.append((s, m))
    return [{"capability": m.key, "score": s, "name": m.name} for s, m in sorted(scored, key=lambda x: -x[0])]
