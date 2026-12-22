"""SQLite backend: local runs, Docker and the test suite. Zero setup: a single file (or memory)."""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from app.storage.base import COLUMNS, ID_TABLES, INDEXES, UNIQUE, Store, decode_row, encode_row
from app.storage.query import Op, check_field, parse_order

# Column types: everything not listed is TEXT.
_INTEGER = {"is_eval", "attempt_no", "reminders_sent", "unclear_count", "offtopic_count", "takeover", "needs_ops",
            "opted_out", "attempts", "input_tokens", "output_tokens", "ok"}
_REAL = {"attempted_at", "cod_amount", "created_at", "first_contact_at", "first_reply_at", "last_agent_at",
         "last_customer_at", "resolved_at", "updated_at", "at", "next_retry_at", "cost_usd", "seen_at", "until"}


def schema_sql() -> str:
    """DDL generated from the shared data model in ``app.storage.base``."""
    out = []
    for table, cols in COLUMNS.items():
        defs = []
        for c in cols:
            if c == "id" and table in ID_TABLES:
                defs.append("id INTEGER PRIMARY KEY AUTOINCREMENT")
                continue
            typ = "INTEGER" if c in _INTEGER else "REAL" if c in _REAL else "TEXT"
            defs.append(f"{c} {typ}")
        for key in UNIQUE.get(table, []):
            if key != ("id",) or table not in ID_TABLES:
                defs.append(f"UNIQUE ({', '.join(key)})")
        out.append(f"CREATE TABLE IF NOT EXISTS {table} (\n    " + ",\n    ".join(defs) + "\n);")
        for i, key in enumerate(INDEXES.get(table, [])):
            out.append(f"CREATE INDEX IF NOT EXISTS ix_{table}_{i} ON {table} ({', '.join(key)});")
    return "\n".join(out)


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def compile_where(where: dict | None) -> tuple[str, list[Any]]:
    """Filter dict -> (" WHERE ...", params). See ``app.storage.query`` for the vocabulary."""
    if not where:
        return "", []
    sql, params = _conds(where)
    return " WHERE " + sql, params


def _conds(where: dict) -> tuple[str, list[Any]]:
    parts: list[str] = []
    params: list[Any] = []
    for key, v in where.items():
        if key == "$or":
            subs = []
            for sub in v:
                s, p = _conds(sub)
                subs.append(f"({s})")
                params += p
            parts.append("(" + (" OR ".join(subs) or "0") + ")")
            continue
        col = check_field(key)
        if not isinstance(v, Op):
            if v is None:
                parts.append(f"{col} IS NULL")
            else:
                parts.append(f"{col} = ?")
                params.append(int(v) if isinstance(v, bool) else v)
        elif v.op == "ne":
            # same meaning as MongoDB's $ne: rows where the field is null also differ
            if v.value is None:
                parts.append(f"{col} IS NOT NULL")
            else:
                parts.append(f"({col} IS NULL OR {col} != ?)")
                params.append(v.value)
        elif v.op in ("lt", "lte", "gt", "gte"):
            sym = {"lt": "<", "lte": "<=", "gt": ">", "gte": ">="}[v.op]
            parts.append(f"{col} {sym} ?")
            params.append(v.value)
        elif v.op == "in":
            if not v.value:
                parts.append("0")
            else:
                parts.append(f"{col} IN ({', '.join('?' for _ in v.value)})")
                params += v.value
        elif v.op == "contains":
            parts.append(f"UPPER({col}) LIKE ? ESCAPE '\\'")
            params.append(f"%{_escape_like(str(v.value).upper())}%")
        else:  # pragma: no cover
            raise ValueError(f"unknown operator {v.op}")
    return " AND ".join(parts) or "1", params


def compile_order(order) -> str:
    items = parse_order(order)
    return (" ORDER BY " + ", ".join(f"{c} {'DESC' if d else 'ASC'}" for c, d in items)) if items else ""


class SqliteStore(Store):
    backend = "sqlite"
    shared = False

    def __init__(self, path: str = ":memory:"):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(schema_sql())

    def _exec(self, sql: str, params=()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, tuple(params))

    def _rows(self, sql: str, params=()) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [decode_row(dict(r)) for r in rows]

    @staticmethod
    def _check_table(table: str) -> str:
        if table not in COLUMNS:
            raise ValueError(f"unknown table {table!r}")
        return table

    # -- rows ------------------------------------------------------------------------------------
    def insert(self, table: str, row: dict):
        row = encode_row(row, json_as_text=True)
        cols = ", ".join(check_field(c) for c in row)
        cur = self._exec(f"INSERT INTO {self._check_table(table)} ({cols}) VALUES ({', '.join('?' for _ in row)})",
                         row.values())
        return cur.lastrowid if table in ID_TABLES else None

    def insert_ignore(self, table: str, row: dict) -> bool:
        row = encode_row(row, json_as_text=True)
        cols = ", ".join(check_field(c) for c in row)
        cur = self._exec(f"INSERT OR IGNORE INTO {self._check_table(table)} ({cols}) "
                         f"VALUES ({', '.join('?' for _ in row)})", row.values())
        return cur.rowcount > 0

    def update(self, table: str, where: dict, values: dict) -> int:
        values = encode_row(values, json_as_text=True)
        sets = ", ".join(f"{check_field(k)} = ?" for k in values)
        w, params = compile_where(where)
        cur = self._exec(f"UPDATE {self._check_table(table)} SET {sets}{w}", (*values.values(), *params))
        return cur.rowcount

    def delete(self, table: str, where: dict) -> int:
        w, params = compile_where(where)
        return self._exec(f"DELETE FROM {self._check_table(table)}{w}", params).rowcount

    def find(self, table: str, where: dict | None = None, *, order=None, limit: int | None = None, offset: int = 0,
             fields: list[str] | None = None) -> list[dict]:
        cols = ", ".join(check_field(f) for f in fields) if fields else "*"
        w, params = compile_where(where)
        sql = f"SELECT {cols} FROM {self._check_table(table)}{w}{compile_order(order)}"
        if limit is not None or offset:
            sql += " LIMIT ? OFFSET ?"
            params += [-1 if limit is None else int(limit), int(offset)]
        return self._rows(sql, params)

    def count(self, table: str, where: dict | None = None) -> int:
        w, params = compile_where(where)
        return self._rows(f"SELECT COUNT(*) AS n FROM {self._check_table(table)}{w}", params)[0]["n"]

    def group(self, table: str, by: str, *, where: dict | None = None, sums: tuple[str, ...] = ()) -> list[dict]:
        w, params = compile_where(where)
        extra = "".join(f", COALESCE(SUM({check_field(f)}), 0) AS {f}" for f in sums)
        col = check_field(by)
        return self._rows(f"SELECT {col}, COUNT(*) AS n{extra} FROM {self._check_table(table)}{w} GROUP BY {col}", params)

    # -- kv --------------------------------------------------------------------------------------
    def kv_get(self, k: str, default: str | None = None) -> str | None:
        r = self._rows("SELECT v FROM kv WHERE k = ?", (k,))
        return r[0]["v"] if r else default

    def kv_set(self, k: str, v: str) -> None:
        self._exec("INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (k, v))

    # -- leases ----------------------------------------------------------------------------------
    def try_lock(self, name: str, owner: str, ttl_s: float) -> bool:
        now = time.time()
        with self._lock:
            self._exec("INSERT INTO locks (name, owner, until) VALUES (?, ?, ?) "
                       "ON CONFLICT(name) DO UPDATE SET owner = excluded.owner, until = excluded.until "
                       "WHERE locks.until < ? OR locks.owner = excluded.owner",
                       (name, owner, now + ttl_s, now))
            r = self._rows("SELECT owner FROM locks WHERE name = ?", (name,))
        return bool(r and r[0]["owner"] == owner)

    def unlock(self, name: str, owner: str) -> None:
        self._exec("DELETE FROM locks WHERE name = ? AND owner = ?", (name, owner))

    # -- lifecycle -------------------------------------------------------------------------------
    def reset(self) -> None:
        with self._lock:
            for table in COLUMNS:
                self._conn.execute(f"DELETE FROM {table}")
            self._conn.execute("DELETE FROM sqlite_sequence")

    def close(self) -> None:
        with self._lock:
            self._conn.close()
