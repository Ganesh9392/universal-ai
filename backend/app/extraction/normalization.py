"""Value normalization for extraction field types.

Each normalizer returns ``(value, note)`` or raises ``ValueError`` with a human-readable reason. Normalizers
never invent values: placeholder text ("unknown", "TBD", "N/A") is treated as absent.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

PLACEHOLDERS = {"", "unknown", "tbd", "n/a", "na", "not provided", "not known", "none provided", "-", "--", "?",
                "not available", "pending", "not specified"}

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
UNCERTAIN_MARKERS = re.compile(r"\b(approx\.?|approximately|about|around|roughly|~|maybe|possibly|probably|"
                               r"suspected|query|\?|rule out|r/o|likely|estimated|est\.)", re.I)


class Absent(Exception):
    """The text is a placeholder; the field must stay missing."""


def is_placeholder(raw: str) -> bool:
    return raw.strip().strip(".").lower() in PLACEHOLDERS


def norm_string(raw: str, _f: dict, _ref: date | None) -> tuple[Any, str | None]:
    v = raw.strip().strip(",;").strip()
    if is_placeholder(v):
        raise Absent()
    return v, None


def norm_text_list(raw: str, _f: dict, _ref: date | None) -> tuple[Any, str | None]:
    parts = [p.strip(" .-•*") for p in re.split(r"[;\n]|,(?![^()]*\))", raw)]
    parts = [p for p in parts if p and not is_placeholder(p)]
    if not parts:
        raise Absent()
    return parts, None


def norm_integer(raw: str, _f: dict, _ref: date | None) -> tuple[Any, str | None]:
    if is_placeholder(raw):
        raise Absent()
    m = re.search(r"-?\d[\d,]*", raw)
    if not m:
        raise ValueError(f"'{raw.strip()}' is not a whole number")
    return int(m.group(0).replace(",", "")), None


def norm_number(raw: str, f: dict, _ref: date | None) -> tuple[Any, str | None]:
    if is_placeholder(raw):
        raise Absent()
    m = re.search(r"-?\d[\d,]*(\.\d+)?", raw)
    if not m:
        raise ValueError(f"'{raw.strip()}' is not a number")
    value = float(m.group(0).replace(",", ""))
    note = None
    if f.get("unit") == "kg":
        tail = raw[m.end():].strip().lower()
        if re.match(r"^(t|tons?|tonnes?|mt)\b", tail):
            value, note = value * 1000, "converted from tonnes to kg"
        elif re.match(r"^(g|grams?)\b", tail):
            value, note = value / 1000, "converted from grams to kg"
        elif re.match(r"^(lbs?|pounds?)\b", tail):
            value, note = round(value * 0.45359237, 3), "converted from pounds to kg"
    if value < 0:
        raise ValueError("negative values are not allowed")
    return value, note


_TRUE = {"yes", "y", "true", "required", "needed", "hazardous", "dangerous", "dg", "1"}
_FALSE = {"no", "n", "false", "not required", "not needed", "non-hazardous", "non hazardous", "nonhazardous",
          "none", "0", "general cargo"}


def norm_boolean(raw: str, _f: dict, _ref: date | None) -> tuple[Any, str | None]:
    v = raw.strip().strip(".").lower()
    if is_placeholder(v):
        raise Absent()
    first = re.split(r"[,(;]", v)[0].strip()
    if first in _FALSE or v.startswith(("no ", "not ", "non")):
        return False, None
    if first in _TRUE or v.startswith("yes"):
        return True, None
    raise ValueError(f"'{raw.strip()}' is not a clear yes/no")


def norm_phone(raw: str, _f: dict, _ref: date | None) -> tuple[Any, str | None]:
    if is_placeholder(raw):
        raise Absent()
    digits = re.sub(r"[\s\-().]", "", raw.strip())
    if not re.fullmatch(r"\+?\d{10,13}", digits):
        raise ValueError(f"'{raw.strip()}' is not a valid phone number (10-13 digits)")
    return digits, None


def norm_email(raw: str, _f: dict, _ref: date | None) -> tuple[Any, str | None]:
    v = raw.strip().strip(".,;<>")
    if is_placeholder(v):
        raise Absent()
    if not re.fullmatch(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", v):
        raise ValueError(f"'{v}' is not a valid email address")
    return v.lower(), None


def norm_pincode(raw: str, _f: dict, _ref: date | None) -> tuple[Any, str | None]:
    v = re.sub(r"\s", "", raw.strip().strip(".,;"))
    if is_placeholder(v):
        raise Absent()
    if not re.fullmatch(r"[1-9]\d{5}", v):
        raise ValueError(f"'{raw.strip()}' is not a valid 6-digit PIN code")
    return v, None


def norm_blood_pressure(raw: str, _f: dict, _ref: date | None) -> tuple[Any, str | None]:
    if is_placeholder(raw):
        raise Absent()
    m = re.search(r"(\d{2,3})\s*/\s*(\d{2,3})", raw)
    if not m:
        raise ValueError(f"'{raw.strip()}' is not a blood pressure reading (e.g. 130/85)")
    sys_, dia = int(m.group(1)), int(m.group(2))
    if not (50 <= sys_ <= 260 and 30 <= dia <= 160 and sys_ > dia):
        raise ValueError(f"'{m.group(0)}' is outside a plausible blood pressure range")
    return f"{sys_}/{dia} mmHg", None


def norm_enum(raw: str, f: dict, _ref: date | None) -> tuple[Any, str | None]:
    v = raw.strip().strip(".").lower()
    if is_placeholder(v):
        raise Absent()
    synonyms = {k.lower(): val for k, val in (f.get("synonyms") or {}).items()}
    options = [o.lower() for o in f["enum"]]
    if v in options:
        return f["enum"][options.index(v)], None
    if v in synonyms:
        return synonyms[v], None
    hits = {val for k, val in synonyms.items() if re.search(rf"\b{re.escape(k)}\b", v)}
    hits |= {f["enum"][i] for i, o in enumerate(options) if re.search(rf"\b{re.escape(o)}s?\b", v)}
    if len(hits) == 1:
        return hits.pop(), None
    if len(hits) > 1:
        raise ValueError(f"'{raw.strip()}' matches several options: {sorted(hits)}")
    raise ValueError(f"'{raw.strip()}' is not one of {f['enum']}")


def parse_date(raw: str, ref: date | None) -> tuple[str, str | None]:
    v = raw.strip().strip(".,;").lower()
    if is_placeholder(v):
        raise Absent()
    relative = {"today": 0, "tomorrow": 1, "day after tomorrow": 2, "tonight": 0}
    for word, offset in sorted(relative.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{word}\b", v):
            if ref is None:
                raise ValueError(f"'{raw.strip()}' is relative and no reference date is available")
            return (ref + timedelta(days=offset)).isoformat(), f"resolved '{word}' relative to {ref.isoformat()}"
    m = re.search(r"\bin (\d{1,2}) days?\b", v)
    if m:
        if ref is None:
            raise ValueError(f"'{raw.strip()}' is relative and no reference date is available")
        return (ref + timedelta(days=int(m.group(1)))).isoformat(), f"resolved relative to {ref.isoformat()}"
    m = re.search(r"\bnext (" + "|".join(_WEEKDAYS) + r")\b", v) or re.search(r"\bon (" + "|".join(_WEEKDAYS) + r")\b", v)
    if m:
        if ref is None:
            raise ValueError(f"'{raw.strip()}' is relative and no reference date is available")
        target = _WEEKDAYS.index(m.group(1))
        delta = (target - ref.weekday()) % 7 or 7
        return (ref + timedelta(days=delta)).isoformat(), f"resolved '{m.group(0)}' relative to {ref.isoformat()}"
    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", v)
    if m:
        return _mk(int(m.group(1)), int(m.group(2)), int(m.group(3)), raw), None
    m = re.search(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})\b", v)
    if m:  # day-first (Indian / European convention) — documented assumption
        y = int(m.group(3))
        y = y + 2000 if y < 100 else y
        return _mk(y, int(m.group(2)), int(m.group(1)), raw), "interpreted as day/month/year"
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3,9})\.?,?\s+(\d{4})\b", v)
    if m and m.group(2)[:3] in _MONTHS:
        return _mk(int(m.group(3)), _MONTHS[m.group(2)[:3]], int(m.group(1)), raw), None
    m = re.search(r"\b([a-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", v)
    if m and m.group(1)[:3] in _MONTHS:
        return _mk(int(m.group(3)), _MONTHS[m.group(1)[:3]], int(m.group(2)), raw), None
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3,9})\b", v)
    if m and m.group(2)[:3] in _MONTHS:
        if ref is None:
            raise ValueError(f"'{raw.strip()}' has no year and no reference date is available")
        d = _mk(ref.year, _MONTHS[m.group(2)[:3]], int(m.group(1)), raw)
        if date.fromisoformat(d) < ref:
            d = _mk(ref.year + 1, _MONTHS[m.group(2)[:3]], int(m.group(1)), raw)
        return d, f"year inferred as next occurrence after {ref.isoformat()}"
    raise ValueError(f"'{raw.strip()}' is not a recognisable date")


def _mk(y: int, mo: int, d: int, raw: str) -> str:
    try:
        return date(y, mo, d).isoformat()
    except ValueError as exc:
        raise ValueError(f"'{raw.strip()}' is not a valid calendar date") from exc


def norm_date(raw: str, _f: dict, ref: date | None) -> tuple[Any, str | None]:
    return parse_date(raw, ref)


def norm_time(raw: str, _f: dict, _ref: date | None) -> tuple[Any, str | None]:
    v = raw.strip().lower()
    if is_placeholder(v):
        raise Absent()
    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", v)
    if not m or (m.group(2) is None and m.group(3) is None):
        raise ValueError(f"'{raw.strip()}' is not a time (e.g. 10:30 or 3 pm)")
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if m.group(3) == "pm" and h < 12:
        h += 12
    if m.group(3) == "am" and h == 12:
        h = 0
    if not (0 <= h < 24 and 0 <= mi < 60):
        raise ValueError(f"'{raw.strip()}' is not a valid time")
    return f"{h:02d}:{mi:02d}", None


NORMALIZERS = {
    "string": norm_string, "text": norm_string, "string_list": norm_text_list, "integer": norm_integer,
    "number": norm_number, "boolean": norm_boolean, "phone": norm_phone, "email": norm_email,
    "pincode": norm_pincode, "date": norm_date, "time": norm_time, "enum": norm_enum,
    "blood_pressure": norm_blood_pressure,
}


def normalize(field: dict, raw: str, ref: date | None) -> tuple[Any, str | None]:
    return NORMALIZERS[field["type"]](raw, field, ref)


def to_date(value: str | datetime | date | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.fromisoformat(str(value)).date()
    except ValueError:
        return None
