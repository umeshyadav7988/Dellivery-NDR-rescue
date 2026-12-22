"""MongoDB backend (MongoDB Atlas on Vercel): shared by every serverless instance.

Mapping from the data model in ``app.storage.base``:

* one collection per table; a row is a flat document
* ``id`` is stored as ``_id`` (conversations: "c_..."; messages, events, writes, ...: 1, 2, 3, ...
  from a ``counters`` collection, so ids keep increasing across instances)
* ``kv`` and ``locks`` use the key / lease name as ``_id``
* uniqueness rules become unique indexes; ``insert_ignore`` relies on them
* structured fields (``*_json``) are stored as real sub-documents, not text

Leases are a single atomic ``find_one_and_update(..., upsert=True)``: if another owner holds a live
lease, the filter does not match, the upsert collides on ``_id`` and we know we lost.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any

from app.storage.base import COLUMNS, ID_TABLES, INDEXES, UNIQUE, Store, decode_row, encode_row
from app.storage.query import Op, check_field, parse_order

log = logging.getLogger("db")

SCHEMA_VERSION = "1"
_ID_COLLECTIONS = {t for t, cols in COLUMNS.items() if "id" in cols}
# kv and locks keep their key in _id (unique by definition): no extra index on the key field.
_KEYED_BY_ID = {"kv", "locks"}


def _field(table: str, name: str) -> str:
    check_field(name)
    return "_id" if name == "id" and table in _ID_COLLECTIONS else name


def compile_filter(table: str, where: dict | None) -> dict:
    """Filter dict (see ``app.storage.query``) -> MongoDB filter."""
    if not where:
        return {}
    out: dict[str, Any] = {}
    for key, v in where.items():
        if key == "$or":
            subs = [compile_filter(table, sub) for sub in v]
            out["$or"] = subs or [{"_id": {"$in": []}}]      # empty OR matches nothing
            continue
        f = _field(table, key)
        if not isinstance(v, Op):
            out[f] = int(v) if isinstance(v, bool) else v      # None matches null or missing
        elif v.op in ("ne", "lt", "lte", "gt", "gte", "in"):
            out[f] = {f"${v.op}": v.value}
        elif v.op == "contains":
            out[f] = {"$regex": re.escape(str(v.value)), "$options": "i"}
        else:  # pragma: no cover
            raise ValueError(f"unknown operator {v.op}")
    return out


class MongoStore(Store):
    backend = "mongodb"
    shared = True

    def __init__(self, client, db_name: str, *, allow_reset: bool = False):
        self.client = client
        self.db_name = db_name
        self.db = client[db_name]
        self._allow_reset = allow_reset or db_name.endswith("_test")
        self._ensure_schema()

    @classmethod
    def connect(cls, uri: str, db_name: str) -> "MongoStore":
        from pymongo import MongoClient

        client = MongoClient(uri, appname="ndr-rescue", serverSelectionTimeoutMS=10_000, connectTimeoutMS=10_000,
                             retryWrites=True, retryReads=True)
        return cls(client, db_name)

    # -- schema ----------------------------------------------------------------------------------
    def _ensure_schema(self) -> None:
        """Create indexes once per database (cheap no-op afterwards: one read)."""
        if self.kv_get("schema_version") == SCHEMA_VERSION:
            return
        for table in COLUMNS:
            if table in _KEYED_BY_ID:
                continue
            coll = self.db[table]
            for key in UNIQUE.get(table, []):
                if key == ("id",) and table in _ID_COLLECTIONS:
                    continue                                  # _id is unique already
                coll.create_index([(_field(table, k), 1) for k in key], unique=True)
            for key in INDEXES.get(table, []):
                coll.create_index([(_field(table, k), 1) for k in key])
        self.kv_set("schema_version", SCHEMA_VERSION)
        log.info("mongodb indexes ready in database %s", self.db_name)

    # -- helpers ---------------------------------------------------------------------------------
    def _coll(self, table: str):
        if table not in COLUMNS:
            raise ValueError(f"unknown table {table!r}")
        return self.db[table]

    def _next_id(self, table: str) -> int:
        from pymongo import ReturnDocument

        doc = self.db["counters"].find_one_and_update({"_id": table}, {"$inc": {"seq": 1}}, upsert=True,
                                                      return_document=ReturnDocument.AFTER)
        return int(doc["seq"])

    def _to_doc(self, table: str, row: dict) -> dict:
        unknown = set(row) - set(COLUMNS[table])
        if unknown:
            raise ValueError(f"unknown field(s) for {table}: {sorted(unknown)}")
        doc = encode_row(row, json_as_text=False)
        if table in ID_TABLES:
            doc["id"] = self._next_id(table)
        if "id" in doc:
            doc["_id"] = doc.pop("id")
        return doc

    def _from_doc(self, table: str, doc: dict, fields: list[str] | None) -> dict:
        if table in _ID_COLLECTIONS:
            doc["id"] = doc.get("_id")
        return decode_row({k: doc.get(k) for k in (fields or COLUMNS[table])})

    # -- rows ------------------------------------------------------------------------------------
    def insert(self, table: str, row: dict):
        doc = self._to_doc(table, row)
        self._coll(table).insert_one(doc)
        return doc["_id"] if table in ID_TABLES else None

    def insert_ignore(self, table: str, row: dict) -> bool:
        from pymongo.errors import DuplicateKeyError

        try:
            self._coll(table).insert_one(self._to_doc(table, row))
            return True
        except DuplicateKeyError:
            return False

    def update(self, table: str, where: dict, values: dict) -> int:
        values = encode_row(values, json_as_text=False)
        sets = {_field(table, k): v for k, v in values.items()}
        return self._coll(table).update_many(compile_filter(table, where), {"$set": sets}).matched_count

    def delete(self, table: str, where: dict) -> int:
        return self._coll(table).delete_many(compile_filter(table, where)).deleted_count

    def find(self, table: str, where: dict | None = None, *, order=None, limit: int | None = None, offset: int = 0,
             fields: list[str] | None = None) -> list[dict]:
        projection = {_field(table, f): 1 for f in fields} if fields else None
        cur = self._coll(table).find(compile_filter(table, where), projection)
        sort = [(_field(table, c), -1 if desc else 1) for c, desc in parse_order(order)]
        if sort:
            cur = cur.sort(sort)
        if offset:
            cur = cur.skip(int(offset))
        if limit is not None:
            if limit <= 0:
                return []
            cur = cur.limit(int(limit))
        return [self._from_doc(table, d, fields) for d in cur]

    def count(self, table: str, where: dict | None = None) -> int:
        return self._coll(table).count_documents(compile_filter(table, where))

    def group(self, table: str, by: str, *, where: dict | None = None, sums: tuple[str, ...] = ()) -> list[dict]:
        spec: dict[str, Any] = {"_id": f"${_field(table, by)}", "n": {"$sum": 1}}
        for f in sums:
            spec[f] = {"$sum": f"${_field(table, f)}"}
        out = []
        for d in self._coll(table).aggregate([{"$match": compile_filter(table, where)}, {"$group": spec}]):
            row = {by: d["_id"], "n": d["n"]}
            row.update({f: d.get(f) or 0 for f in sums})
            out.append(row)
        return out

    # -- kv --------------------------------------------------------------------------------------
    def kv_get(self, k: str, default: str | None = None) -> str | None:
        d = self.db["kv"].find_one({"_id": k})
        return d["v"] if d else default

    def kv_set(self, k: str, v: str) -> None:
        self.db["kv"].update_one({"_id": k}, {"$set": {"v": v}}, upsert=True)

    # -- leases ----------------------------------------------------------------------------------
    def try_lock(self, name: str, owner: str, ttl_s: float) -> bool:
        from pymongo.errors import DuplicateKeyError

        now = time.time()
        try:
            self.db["locks"].find_one_and_update(
                {"_id": name, "$or": [{"until": {"$lt": now}}, {"owner": owner}]},
                {"$set": {"owner": owner, "until": now + ttl_s}}, upsert=True)
            return True
        except DuplicateKeyError:          # someone else holds a live lease
            return False

    def unlock(self, name: str, owner: str) -> None:
        self.db["locks"].delete_one({"_id": name, "owner": owner})

    # -- lifecycle -------------------------------------------------------------------------------
    def reset(self) -> None:
        if not self._allow_reset:
            raise RuntimeError(f"refusing to wipe MongoDB database {self.db_name!r}: only *_test databases")
        for name in (*COLUMNS, "counters"):
            self.db[name].delete_many({})

    def close(self) -> None:
        self.client.close()
