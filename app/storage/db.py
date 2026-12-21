"""Persistence: SQLite (local runs, tests) or Postgres (serverless deploys, e.g. Neon on Vercel).

Both backends expose the same small API (query / one / insert / insert_ignore / update / kv),
and every SQL statement in the app is written in the common subset of the two dialects.
The backend is chosen by ``open_database``: Postgres when DATABASE_URL / POSTGRES_URL is set.

Two tables exist for multi-instance deployments, where several stateless function instances
serve the same conversations:
* ``locks``     short leases (per conversation, per rate-limit key, for the scheduler)
* ``tms_calls`` the shared sliding window that keeps all instances under 30 TMS requests/min/key
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger("db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    token TEXT UNIQUE NOT NULL,
    tenant TEXT NOT NULL,
    tms_key TEXT NOT NULL,
    source TEXT NOT NULL,
    is_eval INTEGER NOT NULL DEFAULT 0,
    awb TEXT NOT NULL,
    ndr_id TEXT NOT NULL,
    brand TEXT,
    reason_code TEXT,
    courier_remark TEXT,
    attempt_no INTEGER,
    attempted_at REAL,
    cod_amount REAL,
    payment_mode TEXT,
    customer_name TEXT,
    phone TEXT,
    phone_hash TEXT,
    city TEXT,
    address_json TEXT,
    items_json TEXT,
    preferred_language TEXT,
    language TEXT,
    state TEXT NOT NULL,
    status TEXT NOT NULL,
    pending_json TEXT,
    outcome_type TEXT,
    outcome_json TEXT,
    close_reason TEXT,
    reminders_sent INTEGER NOT NULL DEFAULT 0,
    unclear_count INTEGER NOT NULL DEFAULT 0,
    offtopic_count INTEGER NOT NULL DEFAULT 0,
    takeover INTEGER NOT NULL DEFAULT 0,
    takeover_by TEXT,
    needs_ops INTEGER NOT NULL DEFAULT 0,
    ops_reason TEXT,
    opted_out INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    first_contact_at REAL,
    first_reply_at REAL,
    last_agent_at REAL,
    last_customer_at REAL,
    resolved_at REAL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_conv_awb ON conversations(tenant, awb);
CREATE INDEX IF NOT EXISTS ix_conv_status ON conversations(status);
CREATE INDEX IF NOT EXISTS ix_conv_ndr ON conversations(tenant, ndr_id);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    direction TEXT NOT NULL,          -- in | out
    sender TEXT NOT NULL,             -- customer | bot | ops | system
    text TEXT NOT NULL,
    template TEXT,
    lang TEXT,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_msg_conv ON messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant TEXT,
    awb TEXT NOT NULL,
    conversation_id TEXT,
    at REAL NOT NULL,
    kind TEXT NOT NULL,
    actor TEXT NOT NULL,
    detail_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_ev_awb ON events(awb, id);

CREATE TABLE IF NOT EXISTS writes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT,
    tenant TEXT NOT NULL,
    awb TEXT NOT NULL,
    ndr_id TEXT NOT NULL,
    action TEXT NOT NULL,             -- reattempt | address | prepaid | rto | opt_out
    idem_key TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,             -- pending | succeeded | rejected | retrying | failed
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    response_json TEXT,
    next_retry_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(tenant, idem_key)
);
CREATE INDEX IF NOT EXISTS ix_writes_status ON writes(status, next_retry_at);
CREATE INDEX IF NOT EXISTS ix_writes_ndr ON writes(tenant, ndr_id, action);

CREATE TABLE IF NOT EXISTS optouts (
    tenant TEXT NOT NULL,
    phone_hash TEXT NOT NULL,
    brand TEXT NOT NULL,
    awb TEXT,
    at REAL NOT NULL,
    PRIMARY KEY (tenant, phone_hash, brand)
);

CREATE TABLE IF NOT EXISTS ndr_seen (
    tenant TEXT NOT NULL,
    ndr_id TEXT NOT NULL,
    awb TEXT,
    source TEXT,
    seen_at REAL NOT NULL,
    conversation_id TEXT,
    PRIMARY KEY (tenant, ndr_id)
);

CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT,
    at REAL NOT NULL,
    model TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cost_usd REAL,
    masked_input TEXT,
    output_json TEXT,
    ok INTEGER NOT NULL,
    error TEXT
);

CREATE TABLE IF NOT EXISTS kv (
    k TEXT PRIMARY KEY,
    v TEXT
);

CREATE TABLE IF NOT EXISTS locks (
    name TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    until REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS tms_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_tms_calls ON tms_calls(tenant, at);
"""

ID_TABLES = {"messages", "events", "writes", "llm_calls", "tms_calls"}

JSON_FIELDS = {"address_json", "items_json", "pending_json", "outcome_json", "detail_json", "payload_json", "response_json"}


class _Base:
    """Dialect-independent helpers built on query/execute."""

    backend = "base"

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def kv_get(self, k: str, default: str | None = None) -> str | None:
        r = self.one("SELECT v FROM kv WHERE k = ?", (k,))
        return r["v"] if r else default

    def kv_set(self, k: str, v: str) -> None:
        self.execute("INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (k, v))

    # -- leases --------------------------------------------------------------------------
    def try_lock(self, name: str, owner: str, ttl_s: float) -> bool:
        """Take the lease ``name`` for ``ttl_s`` seconds unless someone else holds a live one."""
        now = time.time()
        self.execute("INSERT INTO locks (name, owner, until) VALUES (?, ?, ?) "
                     "ON CONFLICT(name) DO UPDATE SET owner = excluded.owner, until = excluded.until "
                     "WHERE locks.until < ? OR locks.owner = excluded.owner",
                     (name, owner, now + ttl_s, now))
        r = self.one("SELECT owner FROM locks WHERE name = ?", (name,))
        return bool(r and r["owner"] == owner)

    def unlock(self, name: str, owner: str) -> None:
        self.execute("DELETE FROM locks WHERE name = ? AND owner = ?", (name, owner))


class Database(_Base):
    backend = "sqlite"

    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, tuple(params))

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [_decode(dict(r)) for r in rows]

    def insert(self, table: str, row: dict) -> int:
        row = _encode(row)
        cols = ", ".join(row)
        qs = ", ".join("?" for _ in row)
        with self._lock:
            cur = self._conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", tuple(row.values()))
            return cur.lastrowid

    def insert_ignore(self, table: str, row: dict) -> bool:
        row = _encode(row)
        cols = ", ".join(row)
        qs = ", ".join("?" for _ in row)
        with self._lock:
            cur = self._conn.execute(f"INSERT OR IGNORE INTO {table} ({cols}) VALUES ({qs})", tuple(row.values()))
            return cur.rowcount > 0

    def update(self, table: str, where: dict, values: dict) -> int:
        values = _encode(values)
        sets = ", ".join(f"{k} = ?" for k in values)
        conds = " AND ".join(f"{k} = ?" for k in where)
        with self._lock:
            cur = self._conn.execute(f"UPDATE {table} SET {sets} WHERE {conds}", (*values.values(), *where.values()))
            return cur.rowcount



# ------------------------------------------------------------------------------------------ Postgres

def _pg_schema() -> list[str]:
    ddl = SCHEMA.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
    ddl = re.sub(r"\bREAL\b", "DOUBLE PRECISION", ddl)        # REAL is float4 in Postgres: too coarse for timestamps
    ddl = re.sub(r"--[^\n]*", "", ddl)
    return [st.strip() for st in ddl.split(";") if st.strip()]


def _pg_sql(sql: str) -> str:
    """Our SQL uses SQLite's ``?`` placeholders; psycopg wants ``%s`` (and a literal % doubled)."""
    return sql.replace("%", "%%").replace("?", "%s")


class PgDatabase(_Base):
    backend = "postgres"

    def __init__(self, url: str):
        import psycopg  # imported lazily: local runs and tests don't need it

        self._psycopg = psycopg
        self.url = url
        self._lock = threading.RLock()
        self._conn = None
        self._connect()
        with self._lock:
            with self._conn.transaction():
                cur = self._conn.cursor()
                cur.execute("SELECT pg_advisory_xact_lock(727274)")   # concurrent cold starts: one creates the schema
                for st in _pg_schema():
                    cur.execute(st)

    def _connect(self):
        from psycopg.rows import dict_row

        # autocommit: every statement stands alone (same as the SQLite backend);
        # prepare_threshold=None: safe behind pgbouncer / Neon's pooled endpoint.
        self._conn = self._psycopg.connect(self.url, autocommit=True, prepare_threshold=None, row_factory=dict_row,
                                           connect_timeout=10)

    def _run(self, sql: str, params: Iterable[Any], fetch: bool):
        sql = _pg_sql(sql)
        params = tuple(params)
        with self._lock:
            for attempt in (1, 2):
                try:
                    if self._conn is None or self._conn.closed:
                        self._connect()
                    cur = self._conn.execute(sql, params)
                    return cur.fetchall() if fetch else cur
                except (self._psycopg.OperationalError, self._psycopg.InterfaceError) as e:
                    # serverless databases drop idle connections; reconnect once and retry
                    log.warning("postgres connection problem (%s); reconnecting", type(e).__name__)
                    try:
                        self._conn.close()
                    except Exception:
                        pass
                    self._conn = None
                    if attempt == 2:
                        raise

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()

    def execute(self, sql: str, params: Iterable[Any] = ()):
        return self._run(sql, params, fetch=False)

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        return [_decode(dict(r)) for r in self._run(sql, params, fetch=True)]

    def insert(self, table: str, row: dict) -> int | None:
        row = _encode(row)
        cols = ", ".join(row)
        qs = ", ".join("?" for _ in row)
        ret = " RETURNING id" if table in ID_TABLES else ""
        rows = self._run(f"INSERT INTO {table} ({cols}) VALUES ({qs}){ret}", tuple(row.values()), fetch=bool(ret))
        return rows[0]["id"] if ret and rows else None

    def insert_ignore(self, table: str, row: dict) -> bool:
        row = _encode(row)
        cols = ", ".join(row)
        qs = ", ".join("?" for _ in row)
        cur = self._run(f"INSERT INTO {table} ({cols}) VALUES ({qs}) ON CONFLICT DO NOTHING", tuple(row.values()), fetch=False)
        return cur.rowcount > 0

    def update(self, table: str, where: dict, values: dict) -> int:
        values = _encode(values)
        sets = ", ".join(f"{k} = ?" for k in values)
        conds = " AND ".join(f"{k} = ?" for k in where)
        cur = self._run(f"UPDATE {table} SET {sets} WHERE {conds}", (*values.values(), *where.values()), fetch=False)
        return cur.rowcount

    def truncate_all(self) -> None:
        """Tests only: empty every table."""
        tables = [r["tablename"] for r in self.query("SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")]
        if tables:
            self.execute("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY")


def open_database(settings) -> _Base:
    if settings.database_url:
        return PgDatabase(settings.database_url)
    return Database(settings.db_path)


def _encode(row: dict) -> dict:
    out = {}
    for k, v in row.items():
        if k in JSON_FIELDS and v is not None and not isinstance(v, str):
            v = json.dumps(v, ensure_ascii=False, default=str)
        elif isinstance(v, bool):
            v = int(v)
        out[k] = v
    return out


def _decode(row: dict) -> dict:
    for k in list(row):
        if isinstance(row[k], Decimal):           # Postgres SUM() of integers
            row[k] = int(row[k]) if row[k] == row[k].to_integral_value() else float(row[k])
        if k in JSON_FIELDS and isinstance(row[k], str):
            try:
                row[k] = json.loads(row[k])
            except ValueError:
                pass
    return row
