"""NDR ingestion: polling (primary) and webhook (fast path).

Karan (TMS): "There's a webhook too but honestly it drops events sometimes, so poll anyway."
Both paths feed the same idempotent entry point (dedupe on tenant + ndr_id).

Polling strategy under a 30 req/min budget: the feed is ordered by creation and new NDRs
are appended at the end, so each cycle starts from the last page we finished (minus one
for safety) and follows ``next_page`` to the end. A full sweep from page 1 runs every
``FULL_SWEEP_EVERY`` cycles to catch anything missed. Poller calls use the *background*
share of the rate limit, so live chats are never starved.
"""
from __future__ import annotations

import logging
import time

from app.services.orchestrator import Service
from app.tms import TmsError, key_ref

log = logging.getLogger("ingest")
FULL_SWEEP_EVERY = 12


class Poller:
    def __init__(self, svc: Service, api_key: str):
        self.svc = svc
        self.api_key = api_key
        self.tenant = key_ref(api_key)
        self.cycles = 0
        self.last_run: dict = {}

    def _kv(self, k: str) -> str:
        return f"poller:{self.tenant}:{k}"

    async def run_once(self, *, max_new: int | None = None, full: bool | None = None,
                       max_pages: int | None = None) -> dict:
        """One polling pass over the open-NDR feed.

        The cursor and cycle count live in the database, so a serverless deployment (a new instance
        per request, potentially) resumes where the last pass stopped instead of starting over.
        ``max_pages`` bounds the work of one pass (each page is one TMS request).
        """
        s = self.svc.s
        db = self.svc.db
        max_new = max_new if max_new is not None else s.poll_max_new_per_cycle
        cycles = int(db.kv_get(self._kv("cycles"), "0") or 0)
        db.kv_set(self._kv("cycles"), str(cycles + 1))
        full = full if full is not None else (cycles % FULL_SWEEP_EVERY == 0)
        start_page = 1 if full else max(1, int(db.kv_get(self._kv("next_page"), "1") or 1))
        client = self.svc.tms(self.api_key)
        stats = {"pages": 0, "seen": 0, "new": 0, "started": 0, "skipped_brand": 0, "errors": 0, "full": full,
                 "start_page": start_page, "at": time.time()}
        next_page = start_page
        try:
            async for page, items, total in client.iter_ndrs("open", start_page=start_page, background=True,
                                                             max_pages=max_pages):
                stats["pages"] += 1
                at_end = page * 50 >= total
                # Where the next pass starts: the tail of the feed once we've reached it (new NDRs land
                # there), otherwise the page we stopped on.
                next_page = max(1, page - 1) if at_end else page + 1
                for ndr in items:
                    stats["seen"] += 1
                    if stats["started"] >= max_new:
                        break
                    if db.one("SELECT 1 FROM ndr_seen WHERE tenant=? AND ndr_id=?", (self.tenant, ndr.get("ndr_id"))):
                        continue
                    stats["new"] += 1
                    if not self.svc.brands.get(ndr.get("brand")).enabled:
                        stats["skipped_brand"] += 1
                        db.insert_ignore("ndr_seen", {"tenant": self.tenant, "ndr_id": ndr.get("ndr_id"),
                                                      "awb": ndr.get("awb"), "source": "poller:skipped",
                                                      "seen_at": time.time()})
                        continue
                    await self.svc.start_from_ndr(ndr, self.api_key, source="poller")
                    stats["started"] += 1
                if stats["started"] >= max_new:
                    next_page = page          # stopped mid-page: look at it again next time
                    break
        except TmsError as e:
            stats["errors"] += 1
            stats["error"] = str(e)
            log.warning("poll cycle stopped: %s", e)
        db.kv_set(self._kv("next_page"), str(next_page))
        db.kv_set(self._kv("last_run"), str(time.time()))
        self.last_run = stats
        return stats


async def handle_webhook(svc: Service, api_key: str, body: dict) -> dict:
    """Accepts ``{"event": "ndr.created", "data": {...ndr...}}`` or a bare NDR object."""
    ndr = body.get("data") if isinstance(body.get("data"), dict) else body
    event = body.get("event") or body.get("type") or "ndr.created"
    if event not in ("ndr.created", "ndr.updated") or not isinstance(ndr, dict) or not ndr.get("awb"):
        return {"accepted": False, "reason": "not an ndr event"}
    if not ndr.get("reason_code") or not ndr.get("customer"):
        # thin event: fetch the full NDR
        full = await svc.tms(api_key).get_ndr(ndr["awb"], background=True)
        if not full:
            return {"accepted": False, "reason": "ndr not found"}
        ndr = full
    conv, msgs = await svc.start_from_ndr(ndr, api_key, source="webhook")
    return {"accepted": True, "conversation_id": conv["id"], "messages": len(msgs)}
