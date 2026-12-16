"""Schema-driven structured extraction engine.

The engine is generic: everything domain-specific lives in JSON schema definitions under ``schemas/``.
Adding a schema file adds a new extraction domain without touching this module.

Extraction methods:
  * ``rules``  - deterministic label/value, conversational and configured-pattern extraction. Always available.
  * ``llm``    - schema-constrained model extraction. Every value must carry a verbatim quote that is found in
                 the source text; ungrounded values are discarded (never silently accepted).

Records carry field-level provenance, missing required fields, ambiguous candidates and invalid values
separately, so "missing", "optional and absent", "ambiguous" and "invalid" are never conflated.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field as dc_field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field, ValidationError, create_model

from app.core.exceptions import InvalidInputError
from app.core.util import new_id
from app.extraction.normalization import (UNCERTAIN_MARKERS, Absent, is_placeholder, normalize)

SCHEMA_DIR = Path(__file__).parent / "schemas"

KNOWN_CITIES = ["Bengaluru", "Bangalore", "Mumbai", "Delhi", "New Delhi", "Chennai", "Hyderabad", "Pune",
                "Kolkata", "Ahmedabad", "Jaipur", "Kochi", "Coimbatore", "Nagpur", "Indore", "Lucknow", "Surat",
                "Visakhapatnam", "Mysuru", "Mysore", "Chandigarh", "Goa", "Noida", "Gurugram"]
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
MACROS = {
    "@date": (r"(?:today|tomorrow|day after tomorrow|in \d{1,2} days?|"
              r"next (?:mon|tues|wednes|thurs|fri|satur|sun)day|on (?:mon|tues|wednes|thurs|fri|satur|sun)day|"
              r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}|"
              rf"\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH}(?:,?\s+\d{{4}})?|{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?)"),
    "@time": r"(?:\d{1,2}:\d{2}\s*(?:am|pm)?|\d{1,2}\s*(?:am|pm))",
    "@phone": r"(?:\+?\d[\d\s\-]{8,14}\d)",
    "@email": r"(?:[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})",
    "@city": "(?:" + "|".join(sorted((re.escape(c) for c in KNOWN_CITIES), key=len, reverse=True)) + ")",
}
_TYPED_NO_CONNECTOR = {"date", "number", "integer", "phone", "email", "pincode", "blood_pressure", "time"}
_LABEL_LINE = re.compile(r"^[ \t]*(?:[-*•]\s*)?(?P<label>[A-Za-z][A-Za-z0-9 /().'#&\-]{0,48}?)\s*[:=]\s*(?P<value>.*)$",
                         re.M)
_BULLET = re.compile(r"^[ \t]*(?:[-*•]|\d+[.)])\s+(?P<item>.+)$")


# ------------------------------------------------------------------ schema definitions
@dataclass
class SchemaDef:
    schema_id: str
    version: str
    title: str
    domain: str
    required_permission: str
    sensitivity: str
    fields: list[dict]
    rules: list[dict] = dc_field(default_factory=list)
    notes: str = ""

    def field(self, name: str) -> dict:
        for f in self.fields:
            if f["name"] == name:
                return f
        raise KeyError(name)

    @property
    def required_fields(self) -> list[str]:
        return [f["name"] for f in self.fields if f.get("required")]

    def json_schema(self) -> dict:
        """JSON Schema of a finished record's ``data`` (used as the capability output schema)."""
        props = {}
        for f in self.fields:
            props[f["name"]] = {"description": f.get("question") or f["name"], **_json_type(f)}
        return {"type": "object", "properties": props, "required": [f["name"] for f in self.fields]}

    def public(self) -> dict:
        return {"schema_id": self.schema_id, "version": self.version, "title": self.title, "domain": self.domain,
                "required_permission": self.required_permission, "sensitivity": self.sensitivity,
                "notes": self.notes, "fields": [{k: v for k, v in f.items() if k != "patterns"} for f in self.fields]}


def _json_type(f: dict) -> dict:
    t = f["type"]
    base: dict
    if t in ("integer",):
        base = {"type": "integer"}
    elif t == "number":
        base = {"type": "number"}
    elif t == "boolean":
        base = {"type": "boolean"}
    elif t == "enum":
        base = {"type": "string", "enum": f["enum"]}
    elif t == "string_list":
        base = {"type": "array", "items": {"type": "string"}}
    elif t == "list":
        base = {"type": "array", "items": {"type": "object", "properties": {
            i["name"]: _json_type(i) for i in f["item_fields"]}}}
    else:
        base = {"type": "string"}
    return {"anyOf": [base, {"type": "null"}]}


@lru_cache
def load_schemas() -> dict[str, SchemaDef]:
    out = {}
    for path in sorted(SCHEMA_DIR.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        sd = SchemaDef(schema_id=raw["schema_id"], version=raw["version"], title=raw["title"], domain=raw["domain"],
                       required_permission=raw["required_permission"], sensitivity=raw["sensitivity"],
                       fields=raw["fields"], rules=raw.get("rules", []), notes=raw.get("notes", ""))
        _check_schema(sd)
        out[sd.schema_id] = sd
    return out


def get_schema(schema_id: str) -> SchemaDef:
    schemas = load_schemas()
    if schema_id not in schemas:
        raise InvalidInputError(f"Unknown extraction schema '{schema_id}'", details={"available": sorted(schemas)})
    return schemas[schema_id]


def _check_schema(sd: SchemaDef) -> None:
    from app.extraction.normalization import NORMALIZERS

    names = set()
    for f in sd.fields:
        if f["name"] in names:
            raise ValueError(f"{sd.schema_id}: duplicate field {f['name']}")
        names.add(f["name"])
        if f["type"] != "list" and f["type"] not in NORMALIZERS:
            raise ValueError(f"{sd.schema_id}.{f['name']}: unknown type {f['type']}")
        if f["type"] == "enum" and not f.get("enum"):
            raise ValueError(f"{sd.schema_id}.{f['name']}: enum without options")
        for p in f.get("patterns", []):
            re.compile(_expand(p))


# ------------------------------------------------------------------ pydantic validation model
_PY_TYPES = {"integer": int, "number": float, "boolean": bool}


@lru_cache
def pydantic_model(schema_id: str) -> type[BaseModel]:
    sd = get_schema(schema_id)
    fields: dict[str, Any] = {}
    for f in sd.fields:
        t = f["type"]
        if t == "list":
            item_model = create_model(f"{schema_id}_{f['name']}_item", **{
                i["name"]: ((str if i.get("required") else Optional[str]), ... if i.get("required") else None)
                for i in f["item_fields"]})
            py: Any = Optional[list[item_model]]  # type: ignore[valid-type]
        elif t == "string_list":
            py = Optional[list[str]]
        elif t == "date":
            py = Optional[date]
        elif t in _PY_TYPES:
            py = Optional[_PY_TYPES[t]]
        else:
            py = Optional[str]
        constraints = {}
        if t == "pincode":
            constraints["pattern"] = r"^[1-9]\d{5}$"
        if t == "email":
            constraints["pattern"] = r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$"
        if t == "phone":
            constraints["pattern"] = r"^\+?\d{10,13}$"
        if t == "enum":
            constraints["pattern"] = "^(" + "|".join(re.escape(o) for o in f["enum"]) + ")$"
        if t in ("integer", "number"):
            constraints["ge"] = 0
        fields[f["name"]] = (py, Field(default=None, **constraints))
    return create_model(f"Record_{schema_id}", **fields)  # type: ignore[call-overload]


# ------------------------------------------------------------------ candidate collection
@dataclass
class Candidate:
    field: str
    raw: str
    start: int
    end: int
    method: str
    priority: int  # 0 = labeled, 1 = conversational, 2 = pattern


def _expand(pattern: str) -> str:
    out = pattern
    for name, rx in MACROS.items():
        out = out.replace(f"({name})", f"({rx})").replace(name, f"({rx})")
    if "(" not in pattern:
        out = f"({out})"
    return out


def _norm_label(label: str) -> str:
    return re.sub(r"[^a-z0-9/#&]+", " ", label.lower()).strip()


def _alias_index(sd: SchemaDef, include_label_only: bool) -> list[tuple[str, str]]:
    pairs = []
    for f in sd.fields:
        for a in f.get("aliases", []) + (f.get("label_only_aliases", []) if include_label_only else []):
            pairs.append((_norm_label(a), f["name"]))
    pairs.sort(key=lambda p: -len(p[0]))
    return pairs


def _collect(sd: SchemaDef, text: str, mode: str) -> tuple[list[Candidate], dict[str, list[dict]]]:
    """Return scalar candidates and list-field items found in ``text``."""
    cands: list[Candidate] = []
    lists: dict[str, list[dict]] = {}
    label_map = dict(_alias_index(sd, include_label_only=True))
    lines = text.splitlines(keepends=True)
    offsets, pos = [], 0
    for ln in lines:
        offsets.append(pos)
        pos += len(ln)

    # 1) labeled lines ("Label: value")
    i = 0
    while i < len(lines):
        m = _LABEL_LINE.match(lines[i].rstrip("\r\n"))
        fname = label_map.get(_norm_label(m.group("label"))) if m else None
        if m and fname:
            f = sd.field(fname)
            value = m.group("value").strip()
            vstart = offsets[i] + m.start("value")
            if f["type"] in ("list", "string_list"):
                items: list[tuple[str, int]] = []
                if value:
                    for part in re.split(r";", value):
                        if part.strip():
                            items.append((part.strip(), vstart + value.find(part.strip())))
                j = i + 1
                while j < len(lines):
                    bm = _BULLET.match(lines[j].rstrip("\r\n"))
                    if not bm:
                        break
                    items.append((bm.group("item").strip(), offsets[j] + bm.start("item")))
                    j += 1
                if f["type"] == "list":
                    lists.setdefault(fname, []).extend(
                        {"raw": t, "start": s, "end": s + len(t)} for t, s in items)
                elif items:
                    joined = "; ".join(t for t, _ in items)
                    cands.append(Candidate(fname, joined, items[0][1], items[-1][1] + len(items[-1][0]),
                                           "rules.label_value", 0))
                i = j
                continue
            if value:
                cands.append(Candidate(fname, value, vstart, vstart + len(value), "rules.label_value", 0))
        i += 1

    # 2) conversational statements ("weight is 1200 kg, pickup date 20/12/2026")
    if mode == "message":
        aliases = _alias_index(sd, include_label_only=False)
        all_alias_rx = "|".join(re.escape(a) for a, _ in aliases)
        for alias, fname in aliases:
            f = sd.field(fname)
            if f["type"] == "list":
                continue
            connector = r"\s*(?:is|are|was|should be|to|=|:|as|of)\s+"
            if f["type"] in _TYPED_NO_CONNECTOR or re.search(r"\b(to|at|on)$", alias):
                connector = r"\s*(?:(?:is|are|was|should be|to|=|:|as|of)\s+|\s)"
            # free text (addresses, complaints) may contain commas; other values end at a comma
            stop = r"[;\n]" if f["type"] == "text" else r"[,;\n]"
            rx = re.compile(
                rf"(?<![\w-]){re.escape(alias).replace(r'\ ', r'\s+')}{connector}(?P<v>.+?)"
                rf"(?=\s*(?:{stop}|\.(?:\s|$)|$|\s+and\s+(?:the\s+)?(?:{all_alias_rx})\b))", re.I)
            for m in rx.finditer(text):
                if any(c.priority == 0 and c.start <= m.start("v") < c.end for c in cands):
                    continue
                cands.append(Candidate(fname, m.group("v").strip(), m.start("v"), m.end("v"),
                                       "rules.conversational", 1))

    # 3) configured patterns
    for f in sd.fields:
        for p in f.get("patterns", []):
            for m in re.finditer(_expand(p), text, re.I):
                g = 1 if m.re.groups else 0
                cands.append(Candidate(f["name"], m.group(g), m.start(g), m.end(g), "rules.pattern", 2))
    return cands, lists


# ------------------------------------------------------------------ list items (medications)
_DOSE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|µg|g|ml|units?|iu|puffs?|tabs?|tablets?)\b", re.I)
_FREQ = re.compile(r"\b(once daily|twice daily|thrice daily|three times daily|four times daily|once a day|"
                   r"twice a day|daily|nightly|at night|at bedtime|in the morning|weekly|monthly|"
                   r"every \d+ hours|q\d+h|od|bd|bid|tds|tid|qid|hs|prn|as needed|sos|stat)\b", re.I)
_ACTIONS = [("stop", re.compile(r"\b(stop|stopped|discontinue|discontinued|hold|withheld|cease)\b", re.I)),
            ("start", re.compile(r"\b(start|started|initiate|initiated|begin|new|add|added)\b", re.I)),
            ("continue", re.compile(r"\b(continue|continued|cont\.?|ongoing|same)\b", re.I))]


def _parse_list_item(f: dict, raw: str) -> tuple[dict, list[str]]:
    sub = {i["name"]: i for i in f["item_fields"]}
    notes: list[str] = []
    if set(sub) >= {"name", "dose", "frequency", "action"}:
        dose = _DOSE.search(raw)
        freq = _FREQ.search(raw)
        actions = {a for a, rx in _ACTIONS if rx.search(raw)}
        cut = min([m.start() for m in (dose, freq) if m] + [raw.find("(") if "(" in raw else len(raw)])
        name = raw[:cut].strip(" -,:") or None
        action = actions.pop() if len(actions) == 1 else None
        if not actions and action is None:
            notes.append("action not documented; left empty (not inferred)")
        elif actions:
            notes.append("conflicting action words; left empty")
        return {"name": name, "dose": dose.group(0) if dose else None,
                "frequency": freq.group(0) if freq else None, "action": action}, notes
    return {"name": raw.strip()}, notes


# ------------------------------------------------------------------ public API
def extract(sd: SchemaDef, text: str, *, source: dict, reference_date: date | None, mode: str = "document",
            pending_fields: list[str] | None = None) -> dict:
    """Deterministic extraction of one record from ``text``."""
    cands, lists = _collect(sd, text, mode)
    data: dict[str, Any] = {f["name"]: None for f in sd.fields}
    prov: dict[str, Any] = {}
    ambiguous: list[dict] = []
    invalid: list[dict] = []

    by_field: dict[str, list[Candidate]] = {}
    for c in cands:
        by_field.setdefault(c.field, []).append(c)

    # A bare reply to a single pending question answers that question.
    if pending_fields and len(pending_fields) == 1 and pending_fields[0] not in by_field and not cands:
        fname = pending_fields[0]
        stripped = text.strip()
        if stripped:
            by_field[fname] = [Candidate(fname, stripped, text.find(stripped), text.find(stripped) + len(stripped),
                                         "rules.direct_answer", 0)]

    for fname, fc in by_field.items():
        f = sd.field(fname)
        best = min(c.priority for c in fc)
        top = [c for c in fc if c.priority == best]
        values: dict[str, tuple[Any, Candidate, str | None]] = {}
        errors: list[tuple[Candidate, str]] = []
        for c in top:
            if f.get("explicit_only") and c.method != "rules.label_value":
                continue
            try:
                v, note = normalize(f, c.raw, reference_date)
            except Absent:
                continue
            except ValueError as exc:
                errors.append((c, str(exc)))
                continue
            values.setdefault(json.dumps(v, sort_keys=True, default=str), (v, c, note))
        if len(values) == 1:
            v, c, note = next(iter(values.values()))
            data[fname] = v
            prov[fname] = _prov(source, c, text, note)
        elif len(values) > 1:
            ambiguous.append({"field": fname, "reason": "conflicting values in source",
                              "candidates": [{"value": v, "quote": c.raw} for v, c, _ in values.values()]})
        elif errors:
            c, err = errors[0]
            invalid.append({"field": fname, "raw": c.raw, "error": err})

    for fname, items in lists.items():
        f = sd.field(fname)
        parsed = []
        for it in items:
            if is_placeholder(it["raw"]):
                continue
            item, notes = _parse_list_item(f, it["raw"])
            parsed.append(item)
            if notes:
                ambiguous.append({"field": f"{fname}[{len(parsed) - 1}]", "reason": "; ".join(notes),
                                  "candidates": [], "blocking": False})
        if parsed:
            data[fname] = parsed
            first, last = items[0], items[-1]
            prov[fname] = {"source": source, "start": first["start"], "end": last["end"],
                           "quote": text[first["start"]:last["end"]][:300], "method": "rules.label_list",
                           "status": "extracted", "uncertain": False}
    return finalize_record({"record_id": new_id("rec"), "source": source, "data": data, "provenance": prov,
                            "ambiguous": ambiguous, "invalid": invalid, "method": "rules"}, sd)


def _prov(source: dict, c: Candidate, text: str, note: str | None) -> dict:
    quote = text[c.start:c.end]
    return {"source": source, "start": c.start, "end": c.end, "quote": quote[:300], "method": c.method,
            "status": "derived" if note and "resolved" in note else "extracted", "note": note,
            "uncertain": bool(UNCERTAIN_MARKERS.search(quote))}


def ground_llm_values(sd: SchemaDef, text: str, llm_output: dict, *, source: dict,
                      reference_date: date | None) -> dict:
    """Turn model output ``{field: {value, quote}}`` into a record, keeping only values grounded in the text."""
    data: dict[str, Any] = {f["name"]: None for f in sd.fields}
    prov: dict[str, Any] = {}
    ambiguous, invalid = [], []
    haystack = re.sub(r"\s+", " ", text).lower()
    for f in sd.fields:
        item = llm_output.get(f["name"]) or {}
        value, quote = item.get("value"), (item.get("quote") or "").strip()
        if value in (None, "", []):
            continue
        norm_quote = re.sub(r"\s+", " ", quote).lower()
        if not quote or norm_quote not in haystack:
            ambiguous.append({"field": f["name"], "reason": "model value not found verbatim in source; discarded",
                              "candidates": [], "blocking": False})
            continue
        start = haystack.find(norm_quote)
        if f["type"] == "list":
            if isinstance(value, list):
                data[f["name"]] = [{i["name"]: (v.get(i["name"]) if isinstance(v, dict) else None)
                                    for i in f["item_fields"]} for v in value]
        else:
            raw = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
            try:
                v, note = normalize(f, raw, reference_date)
            except Absent:
                continue
            except ValueError as exc:
                invalid.append({"field": f["name"], "raw": raw, "error": str(exc)})
                continue
            data[f["name"]] = v
        prov[f["name"]] = {"source": source, "start": start, "end": start + len(norm_quote), "quote": quote[:300],
                           "method": "llm.grounded", "status": "extracted",
                           "uncertain": bool(UNCERTAIN_MARKERS.search(quote))}
    return finalize_record({"record_id": new_id("rec"), "source": source, "data": data, "provenance": prov,
                            "ambiguous": ambiguous, "invalid": invalid, "method": "llm"}, sd)


def combine_records(sd: SchemaDef, llm_rec: dict, rules_rec: dict) -> dict:
    """Merge a grounded LLM record with the deterministic record of the same text.

    Fields the model left empty (or returned ungrounded/invalid) are filled from the rules result with its own
    provenance. Where both found a value and they disagree, the model's value is kept but marked uncertain and the
    rules alternative is listed, so conflicts are surfaced instead of silently resolved. Nothing is invented: every
    value in the result has a verbatim source quote.
    """
    rec = json.loads(json.dumps(llm_rec, default=str))
    filled, conflicts = [], []
    for f in sd.fields:
        name = f["name"]
        lv, rv = rec["data"].get(name), rules_rec["data"].get(name)
        if rv in (None, "", []):
            continue
        if lv in (None, "", []):
            rec["data"][name] = rv
            rec["provenance"][name] = {**rules_rec["provenance"].get(name, {}), "filled_from": "rules"}
            rec["ambiguous"] = [a for a in rec.get("ambiguous", []) if a["field"] != name]
            rec["invalid"] = [i for i in rec.get("invalid", []) if i["field"] != name]
            filled.append(name)
        elif f["type"] != "list" and str(lv).strip().lower() != str(rv).strip().lower():
            rec["provenance"].setdefault(name, {})["uncertain"] = True
            rec.setdefault("ambiguous", []).append({
                "field": name, "reason": "model and rules extraction disagree; model value kept, please confirm",
                "candidates": [lv, rv], "blocking": False})
            conflicts.append(name)
    rec["method"] = "llm+rules"
    rec["combination"] = {"filled_from_rules": filled, "conflicts": conflicts}
    for k in ("complete", "missing_required", "uncertain_fields"):
        rec.pop(k, None)
    return finalize_record(rec, sd)


def llm_output_schema(sd: SchemaDef) -> dict:
    props = {}
    for f in sd.fields:
        props[f["name"]] = {"type": "object", "additionalProperties": False, "required": ["value", "quote"],
                            "properties": {"value": _json_type(f) if f["type"] != "date" else
                                           {"anyOf": [{"type": "string"}, {"type": "null"}]},
                                           "quote": {"anyOf": [{"type": "string"}, {"type": "null"}]}}}
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


def merge_corrections(sd: SchemaDef, record: dict, update: dict) -> tuple[dict, list[str]]:
    """Apply values from ``update`` (a record parsed from a correction message) onto ``record``.

    Only fields explicitly present in the update change; earlier values are kept in provenance history.
    """
    rec = json.loads(json.dumps(record, default=str))
    changed: list[str] = []
    for fname, value in update["data"].items():
        if value is None:
            continue
        old = rec["data"].get(fname)
        if old != value:
            hist = (rec["provenance"].get(fname) or {}).get("history", [])
            if old is not None:
                hist = hist + [{"value": old, "provenance": {k: v for k, v in (rec["provenance"].get(fname) or {}).items()
                                                             if k != "history"}}]
            p = dict(update["provenance"].get(fname) or {})
            p.update({"status": "corrected" if old is not None else "provided", "history": hist})
            rec["data"][fname] = value
            rec["provenance"][fname] = p
            changed.append(fname)
        rec["ambiguous"] = [a for a in rec.get("ambiguous", []) if a["field"] != fname]
        rec["invalid"] = [a for a in rec.get("invalid", []) if a["field"] != fname]
    # carry over problems reported by the correction itself (e.g. invalid new value)
    known = {a["field"] for a in rec.get("invalid", [])}
    rec["invalid"] = rec.get("invalid", []) + [a for a in update.get("invalid", []) if a["field"] not in known]
    known_amb = {a["field"] for a in rec.get("ambiguous", [])}
    rec["ambiguous"] = rec.get("ambiguous", []) + [a for a in update.get("ambiguous", [])
                                                   if a["field"] not in known_amb and a.get("blocking", True)]
    return finalize_record(rec, sd), changed


def finalize_record(rec: dict, sd: SchemaDef) -> dict:
    """Run Pydantic validation and cross-field rules; compute missing/complete flags."""
    errors: list[dict] = []
    try:
        pydantic_model(sd.schema_id).model_validate(rec["data"])
    except ValidationError as exc:
        for e in exc.errors():
            errors.append({"field": ".".join(map(str, e["loc"])), "error": e["msg"]})
    for rule in sd.rules:
        if rule["type"] == "sum_equals":
            vals = [rec["data"].get(x) for x in rule["fields"]]
            target = rec["data"].get(rule["target"])
            if target is not None and all(v is not None for v in vals) and abs(sum(vals) - target) > rule["tolerance"]:
                errors.append({"field": rule["target"], "error": rule["message"]})
    rec["validation_errors"] = errors
    blocking_amb = {a["field"] for a in rec.get("ambiguous", []) if a.get("blocking", True)}
    invalid_fields = {a["field"] for a in rec.get("invalid", [])}
    rec["missing_required"] = [f for f in sd.required_fields if rec["data"].get(f) in (None, "", [])]
    rec["complete"] = not rec["missing_required"] and not errors and not (blocking_amb & set(sd.required_fields)) \
        and not (invalid_fields & set(sd.required_fields))
    rec["uncertain_fields"] = [k for k, p in rec["provenance"].items() if p.get("uncertain")]
    return rec


def questions_for(sd: SchemaDef, rec: dict, prefix: str = "") -> list[dict]:
    qs = []
    invalid = {a["field"]: a for a in rec.get("invalid", [])}
    amb = {a["field"]: a for a in rec.get("ambiguous", []) if a.get("blocking", True)}
    for fname in sd.required_fields:
        f = sd.field(fname)
        label = f.get("question") or f"What is the {fname.replace('_', ' ')}?"
        if fname in amb:
            cands = ", ".join(str(c["value"]) for c in amb[fname]["candidates"])
            qs.append({"field": fname, "reason": "ambiguous", "question": f"{prefix}{label} The source contains "
                       f"conflicting values ({cands}).", "candidates": amb[fname]["candidates"]})
        elif fname in invalid:
            qs.append({"field": fname, "reason": "invalid",
                       "question": f"{prefix}{label} ({invalid[fname]['error']})"})
        elif rec["data"].get(fname) in (None, "", []):
            qs.append({"field": fname, "reason": "missing_required", "question": f"{prefix}{label}"})
    for e in rec.get("validation_errors", []):
        if e["field"] not in {q["field"] for q in qs}:
            qs.append({"field": e["field"], "reason": "validation", "question": f"{prefix}Please check "
                       f"{e['field'].replace('_', ' ')}: {e['error']}."})
    return qs
