"""The storage interface every backend implements, and the data model they share.

Collections (tables), one line each; ``ARCHITECTURE.md`` has the full field list:

    conversations  one per NDR conversation (id = "c_..."; token = the customer's chat link)
    messages       every message in and out                         (numeric, increasing id)
    events         the per-shipment timeline                        (numeric, increasing id)
    writes         the write ledger: one row per TMS write-back     (unique: tenant + idem_key)
    optouts        customers who said STOP, per brand               (unique: tenant + phone_hash + brand)
    ndr_seen       NDRs already picked up by the poller / webhook   (unique: tenant + ndr_id)
    llm_calls      every Claude call, with masked input and cost
    tms_calls      shared sliding window for the TMS rate limit
    kv             small settings / cursors                         (unique: k)
    locks          short leases across instances                    (unique: name)
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

# The data model: every field of every collection. Both backends return exactly these keys
# (a field never set comes back as None), so callers never depend on the backend.
COLUMNS: dict[str, tuple[str, ...]] = {
    "conversations": (
        "id", "token", "tenant", "tms_key", "source", "is_eval", "awb", "ndr_id", "brand", "reason_code",
        "courier_remark", "attempt_no", "attempted_at", "cod_amount", "payment_mode", "customer_name", "phone",
        "phone_hash", "city", "address_json", "items_json", "preferred_language", "language", "state", "status",
        "pending_json", "outcome_type", "outcome_json", "close_reason", "reminders_sent", "unclear_count",
        "offtopic_count", "takeover", "takeover_by", "needs_ops", "ops_reason", "opted_out", "created_at",
        "first_contact_at", "first_reply_at", "last_agent_at", "last_customer_at", "resolved_at", "updated_at",
    ),
    "messages": ("id", "conversation_id", "direction", "sender", "text", "template", "lang", "at"),
    "events": ("id", "tenant", "awb", "conversation_id", "at", "kind", "actor", "detail_json"),
    "writes": ("id", "conversation_id", "tenant", "awb", "ndr_id", "action", "idem_key", "payload_json", "status",
               "attempts", "last_error", "response_json", "next_retry_at", "created_at", "updated_at"),
    "optouts": ("tenant", "phone_hash", "brand", "awb", "at"),
    "ndr_seen": ("tenant", "ndr_id", "awb", "source", "seen_at", "conversation_id"),
    "llm_calls": ("id", "conversation_id", "at", "model", "input_tokens", "output_tokens", "cost_usd", "masked_input",
                  "output_json", "ok", "error"),
    "tms_calls": ("id", "tenant", "at"),
    "kv": ("k", "v"),
    "locks": ("name", "owner", "until"),
}

# Tables whose rows get a numeric id that only ever increases (the console polls "messages after id N").
ID_TABLES = ("messages", "events", "writes", "llm_calls", "tms_calls")

# Fields that hold structured data (dict / list).
JSON_FIELDS = frozenset({"address_json", "items_json", "pending_json", "outcome_json", "detail_json", "payload_json",
                         "response_json"})

# Uniqueness rules (enforced by both backends; ``insert_ignore`` relies on them).
UNIQUE = {
    "conversations": [("id",), ("token",)],
    "messages": [("id",)],
    "events": [("id",)],
    "writes": [("id",), ("tenant", "idem_key")],
    "optouts": [("tenant", "phone_hash", "brand")],
    "ndr_seen": [("tenant", "ndr_id")],
    "llm_calls": [("id",)],
    "tms_calls": [("id",)],
    "kv": [("k",)],
    "locks": [("name",)],
}

# Lookup paths worth an index.
INDEXES = {
    "conversations": [("tenant", "awb"), ("status",), ("tenant", "ndr_id"), ("updated_at",)],
    "messages": [("conversation_id", "id")],
    "events": [("awb", "id")],
    "writes": [("status", "next_retry_at"), ("tenant", "ndr_id", "action"), ("conversation_id",)],
    "llm_calls": [("conversation_id",)],
    "tms_calls": [("tenant", "at")],
}


class Store(ABC):
    """What the app needs from a database. Filters and orders: see ``app.storage.query``."""

    backend: str = "base"
    #: True when several app instances may share this store (serverless): locks and the rate limit
    #: must then live in the store, not in process memory.
    shared: bool = False

    # -- rows ------------------------------------------------------------------------------------
    @abstractmethod
    def insert(self, table: str, row: dict) -> Any:
        """Insert a row. Returns the new numeric id for ``ID_TABLES``, else None."""

    @abstractmethod
    def insert_ignore(self, table: str, row: dict) -> bool:
        """Insert unless it breaks a uniqueness rule. True if inserted."""

    @abstractmethod
    def update(self, table: str, where: dict, values: dict) -> int:
        """Set ``values`` on every row matching ``where``. Returns how many matched."""

    @abstractmethod
    def delete(self, table: str, where: dict) -> int:
        ...

    @abstractmethod
    def find(self, table: str, where: dict | None = None, *, order=None, limit: int | None = None, offset: int = 0,
             fields: list[str] | None = None) -> list[dict]:
        ...

    def find_one(self, table: str, where: dict | None = None, *, order=None, fields: list[str] | None = None) -> dict | None:
        rows = self.find(table, where, order=order, limit=1, fields=fields)
        return rows[0] if rows else None

    @abstractmethod
    def count(self, table: str, where: dict | None = None) -> int:
        ...

    @abstractmethod
    def group(self, table: str, by: str, *, where: dict | None = None, sums: tuple[str, ...] = ()) -> list[dict]:
        """``[{by: value, "n": rows, <sum field>: total, ...}, ...]`` per distinct value of ``by``."""

    # -- small key/value store -------------------------------------------------------------------
    @abstractmethod
    def kv_get(self, k: str, default: str | None = None) -> str | None:
        ...

    @abstractmethod
    def kv_set(self, k: str, v: str) -> None:
        ...

    # -- leases ----------------------------------------------------------------------------------
    @abstractmethod
    def try_lock(self, name: str, owner: str, ttl_s: float) -> bool:
        """Take lease ``name`` for ``ttl_s`` seconds, unless another owner holds a live one.
        The current owner may renew it."""

    @abstractmethod
    def unlock(self, name: str, owner: str) -> None:
        """Release the lease, only if ``owner`` holds it."""

    # -- lifecycle -------------------------------------------------------------------------------
    @abstractmethod
    def reset(self) -> None:
        """Tests only: delete all data."""

    def close(self) -> None:
        pass


def encode_row(row: dict, *, json_as_text: bool) -> dict:
    """Booleans become 0/1 everywhere; structured fields become JSON text for SQL backends."""
    out = {}
    for k, v in row.items():
        if isinstance(v, bool):
            v = int(v)
        elif json_as_text and k in JSON_FIELDS and v is not None and not isinstance(v, str):
            v = json.dumps(v, ensure_ascii=False, default=str)
        out[k] = v
    return out


def decode_row(row: dict) -> dict:
    for k in JSON_FIELDS.intersection(row):
        if isinstance(row[k], str):
            try:
                row[k] = json.loads(row[k])
            except ValueError:
                pass
    return row
