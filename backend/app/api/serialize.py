"""Row -> JSON-safe dict helpers for API responses (never includes password hashes or storage keys)."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable

from sqlalchemy import inspect

ALWAYS_HIDDEN = {"password_hash", "storage_key", "embedding"}


def _val(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def row(obj: Any, exclude: Iterable[str] = ()) -> dict[str, Any] | None:
    if obj is None:
        return None
    hidden = ALWAYS_HIDDEN | set(exclude)
    out = {}
    for attr in inspect(obj).mapper.column_attrs:
        if attr.key in hidden:
            continue
        out[attr.key] = _val(getattr(obj, attr.key))
    return out


def rows(objs: Iterable[Any], exclude: Iterable[str] = ()) -> list[dict[str, Any]]:
    return [row(o, exclude) for o in objs]
