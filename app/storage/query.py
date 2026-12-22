"""A tiny, backend-neutral way to say which rows/documents you want.

A *filter* is a dict of ``field -> condition``. All conditions must hold (AND):

    {"status": "active"}                      field equals value
    {"last_agent_at": None}                   field is null / missing
    {"status": ne("superseded")}              field differs (``ne(None)``: field is set)
    {"at": lte(now)}                          also lt / gt / gte
    {"status": in_(["pending", "retrying"])}  field is one of
    {"awb": contains("dlv12")}                case-insensitive substring
    {"$or": [{...}, {...}]}                   any of several filters

An *order* is a field name, ``"-field"`` for descending, or a list of those.

``SqliteStore`` turns these into SQL, ``MongoStore`` into MongoDB filters, so the rest of the app
never writes database-specific queries.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

FIELD_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclass(frozen=True)
class Op:
    op: str        # ne | lt | lte | gt | gte | in | contains
    value: Any


def ne(v: Any) -> Op:
    return Op("ne", v)


def lt(v: Any) -> Op:
    return Op("lt", v)


def lte(v: Any) -> Op:
    return Op("lte", v)


def gt(v: Any) -> Op:
    return Op("gt", v)


def gte(v: Any) -> Op:
    return Op("gte", v)


def in_(values) -> Op:
    return Op("in", list(values))


def contains(text: str) -> Op:
    return Op("contains", text)


def check_field(name: str) -> str:
    """Field names come from code, never from users; refuse anything that isn't a plain identifier."""
    if not FIELD_RE.match(name):
        raise ValueError(f"bad field name {name!r}")
    return name


def parse_order(order: str | list[str] | None) -> list[tuple[str, bool]]:
    """``"-updated_at"`` -> ``[("updated_at", True)]`` (True = descending)."""
    if not order:
        return []
    items = [order] if isinstance(order, str) else list(order)
    out = []
    for o in items:
        desc = o.startswith("-")
        out.append((check_field(o.lstrip("-")), desc))
    return out
