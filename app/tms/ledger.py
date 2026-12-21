"""Idempotent TMS write-backs (the "write ledger").

Guarantees, in order of importance:
1. One successful write per (NDR, action). A re-attempt that succeeded is never sent again,
   whatever the customer or a retry does -> no double-booked couriers.
2. Every attempt of the same logical write uses the same Idempotency-Key, so a retry after
   a lost response (TMS applied it, we never heard back) is replayed by the TMS, not re-applied.
3. Keys are deterministic (``ndr-<ndr_id>-<action>-v<n>``): even if our database were lost,
   a retry would reuse the same key.
4. A definitive 4xx (e.g. BAD_DATE) wrote nothing; only then does the generation ``n`` move on,
   so the corrected request is not answered with a stale replay.
5. If the TMS stays down past the chat turn's deadline, the write is parked as ``retrying``
   and the scheduler keeps going (same key) in the background.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable

from app.storage import Database
from app.tms.client import TmsClient, TmsClientError, TmsError

log = logging.getLogger("writes")

ACTIONS = ("reattempt", "address", "prepaid", "rto", "opt_out")
RETRY_SCHEDULE_S = [15, 30, 60, 120, 300, 600]
MAX_BACKGROUND_ATTEMPTS = 25
MAX_AGE_S = 6 * 3600


@dataclass
class WriteOutcome:
    status: str                      # succeeded | rejected | retrying | failed
    response: dict | None = None
    code: str | None = None
    message: str | None = None
    replayed: bool = False           # TMS said idempotent-replay, or our ledger already had it
    write_id: int | None = None
    idem_key: str | None = None


class WriteLedger:
    def __init__(self, db: Database, tms_for: Callable[[str], TmsClient], *, now: Callable[[], float] = time.time,
                 inline_deadline_s: float = 100.0, on_event=None):
        self.db = db
        self.tms_for = tms_for
        self.now = now
        self.inline_deadline_s = inline_deadline_s
        self.on_event = on_event or (lambda *a, **k: None)

    def succeeded(self, tenant: str, ndr_id: str, action: str) -> dict | None:
        return self.db.one("SELECT * FROM writes WHERE tenant=? AND ndr_id=? AND action=? AND status='succeeded' "
                           "ORDER BY id DESC LIMIT 1", (tenant, ndr_id, action))

    def in_flight(self, tenant: str, ndr_id: str, action: str) -> dict | None:
        return self.db.one("SELECT * FROM writes WHERE tenant=? AND ndr_id=? AND action=? AND status IN "
                           "('pending','retrying') ORDER BY id DESC LIMIT 1", (tenant, ndr_id, action))

    async def execute(self, conv: dict, action: str, payload: dict) -> WriteOutcome:
        assert action in ACTIONS, action
        tenant, ndr_id = conv["tenant"], conv["ndr_id"]
        done = self.succeeded(tenant, ndr_id, action)
        if done:
            self.on_event(conv, "TMS_WRITE_SKIPPED", {"action": action, "why": "already succeeded", "idem_key": done["idem_key"]})
            return WriteOutcome("succeeded", done.get("response_json") or {}, replayed=True, write_id=done["id"],
                                idem_key=done["idem_key"])
        row = self.in_flight(tenant, ndr_id, action)
        if row is None:
            gen = 1 + (self.db.one("SELECT COUNT(*) AS n FROM writes WHERE tenant=? AND ndr_id=? AND action=? AND "
                                   "status='rejected'", (tenant, ndr_id, action)) or {"n": 0})["n"]
            key = f"ndr-{ndr_id}-{action}-v{gen}"
            now = self.now()
            self.db.insert_ignore("writes", {
                "conversation_id": conv["id"], "tenant": tenant, "awb": conv["awb"], "ndr_id": ndr_id,
                "action": action, "idem_key": key, "payload_json": payload, "status": "pending",
                "attempts": 0, "created_at": now, "updated_at": now,
            })
            row = self.db.one("SELECT * FROM writes WHERE tenant=? AND idem_key=?", (tenant, key))
        return await self.attempt(row, conv["tms_key"], background=False)

    async def attempt(self, row: dict, tms_key: str, *, background: bool, deadline_s: float | None = None) -> WriteOutcome:
        client = self.tms_for(tms_key)
        action, awb, key = row["action"], row["awb"], row["idem_key"]
        payload = row.get("payload_json") or {}
        conv_ref = {"id": row["conversation_id"], "awb": awb, "tenant": row["tenant"]}
        self.on_event(conv_ref, "TMS_WRITE_ATTEMPT", {"action": action, "idem_key": key, "attempt": row["attempts"] + 1,
                                                       "background": background})
        kw = dict(idempotency_key=key, background=background,
                  deadline_s=deadline_s or (self.inline_deadline_s if not background else 90.0))
        attempts = row["attempts"] + 1
        try:
            if action == "reattempt":
                res = await client.reattempt(awb, date=payload["date"], slot=payload["slot"],
                                             note=payload.get("note") or "NDR rescue: customer confirmed on chat", **kw)
            elif action == "address":
                res = await client.update_address(awb, line1=payload["line1"], landmark=payload.get("landmark") or "",
                                                  city=payload.get("city") or "", pincode=payload["pincode"], **kw)
            elif action == "prepaid":
                res = await client.set_prepaid(awb, **kw)
            elif action == "rto":
                res = await client.rto(awb, reason=payload.get("reason") or "customer declined", **kw)
            elif action == "opt_out":
                res = await client.opt_out(awb, **kw)
            else:  # pragma: no cover
                raise ValueError(action)
        except TmsClientError as e:
            self.db.update("writes", {"id": row["id"]}, {"status": "rejected", "attempts": attempts,
                                                          "last_error": f"{e.status} {e.code}: {e.message}",
                                                          "updated_at": self.now()})
            self.on_event(conv_ref, "TMS_WRITE_REJECTED", {"action": action, "idem_key": key, "status": e.status,
                                                            "code": e.code, "message": e.message})
            return WriteOutcome("rejected", code=e.code, message=e.message, write_id=row["id"], idem_key=key)
        except TmsError as e:
            age = self.now() - row["created_at"]
            if background and (attempts >= MAX_BACKGROUND_ATTEMPTS or age > MAX_AGE_S):
                self.db.update("writes", {"id": row["id"]}, {"status": "failed", "attempts": attempts,
                                                              "last_error": str(e), "updated_at": self.now()})
                self.on_event(conv_ref, "TMS_WRITE_FAILED", {"action": action, "idem_key": key, "error": str(e)})
                return WriteOutcome("failed", code=e.code, message=str(e), write_id=row["id"], idem_key=key)
            delay = RETRY_SCHEDULE_S[min(attempts - 1, len(RETRY_SCHEDULE_S) - 1)]
            self.db.update("writes", {"id": row["id"]}, {"status": "retrying", "attempts": attempts,
                                                          "last_error": str(e), "next_retry_at": self.now() + delay,
                                                          "updated_at": self.now()})
            self.on_event(conv_ref, "TMS_WRITE_RETRYING", {"action": action, "idem_key": key, "error": str(e),
                                                            "retry_in_s": delay})
            return WriteOutcome("retrying", code=e.code, message=str(e), write_id=row["id"], idem_key=key)
        self.db.update("writes", {"id": row["id"]}, {"status": "succeeded", "attempts": attempts, "last_error": None,
                                                      "response_json": res.data, "updated_at": self.now()})
        self.on_event(conv_ref, "TMS_WRITE_SUCCEEDED", {"action": action, "idem_key": key, "replayed": res.replayed,
                                                         "http_attempts": res.attempts,
                                                         "tms_status": res.data.get("status")})
        return WriteOutcome("succeeded", res.data, replayed=res.replayed, write_id=row["id"], idem_key=key)

    def due_retries(self, limit: int = 20) -> list[dict]:
        return self.db.query("SELECT * FROM writes WHERE status='retrying' AND (next_retry_at IS NULL OR next_retry_at <= ?) "
                             "ORDER BY next_retry_at LIMIT ?", (self.now(), limit))
