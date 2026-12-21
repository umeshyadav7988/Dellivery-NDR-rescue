"""Timers: reminders, hand-offs, queued openers, parked write retries and NDR polling.

Two ways to drive them:

* ``Scheduler.loop`` runs forever inside a long-lived server (local, Docker).
* Serverless (Vercel) has no background loop, so ``Scheduler.run`` is called by
  ``/api/cron/tick`` and, throttled, by ``Scheduler.maybe_run`` on incoming requests.
  A database lease makes sure only one instance runs a pass at a time.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid

from app.config import Settings
from app.services.ingest import Poller
from app.services.orchestrator import Service

log = logging.getLogger("scheduler")

LEASE_NAME = "scheduler"
LEASE_TTL_S = 240


class Scheduler:
    def __init__(self, svc: Service, poller: Poller | None, settings: Settings):
        self.svc = svc
        self.db = svc.db
        self.poller = poller
        self.s = settings

    async def run(self, *, retries: bool, max_retries: int = 20, retry_deadline_s: float | None = None,
                  poll: bool = False) -> dict:
        """One scheduler pass, at most one instance at a time (database lease)."""
        owner = uuid.uuid4().hex
        if not self.db.try_lock(LEASE_NAME, owner, LEASE_TTL_S):
            return {"skipped": "another instance is running the scheduler"}
        try:
            self.db.kv_set("scheduler:last_tick", str(time.time()))
            out = await self.svc.tick(retries=retries, max_retries=max_retries, retry_deadline_s=retry_deadline_s)
            if poll and self.poller and self.s.poller_enabled:
                last = float(self.db.kv_get("scheduler:last_poll", "0") or 0)
                if time.time() - last >= self.s.poll_interval_s:
                    self.db.kv_set("scheduler:last_poll", str(time.time()))
                    out["poll"] = await self.poller.run_once(max_new=10, max_pages=3)
            return out
        finally:
            self.db.unlock(LEASE_NAME, owner)

    async def maybe_run(self, *, full: bool) -> None:
        """Serverless has no background loop: piggy-back the scheduler on incoming requests, throttled.

        ``full=False`` (customer-facing requests) only does fast database work: reminders, hand-offs,
        queued openers. ``full=True`` (ops console requests) also retries parked TMS writes, with a
        small budget, and runs the poller when it is due.
        """
        if self.s.opportunistic_tick_s <= 0:
            return
        last = float(self.db.kv_get("scheduler:last_tick", "0") or 0)
        if time.time() - last < self.s.opportunistic_tick_s:
            return
        try:
            await self.run(retries=full, max_retries=2, retry_deadline_s=20, poll=full)
        except Exception:  # never fail the user's request because of housekeeping
            log.exception("opportunistic scheduler pass failed")

    async def loop(self, stop: asyncio.Event) -> None:
        """Background loop for long-lived servers."""
        last_poll = 0.0
        while not stop.is_set():
            try:
                await self.svc.tick()
                if self.poller and self.s.poller_enabled and time.time() - last_poll >= self.s.poll_interval_s:
                    last_poll = time.time()
                    await self.poller.run_once()
            except Exception:  # keep the loop alive whatever happens
                log.exception("scheduler tick failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.s.scheduler_tick_s)
            except asyncio.TimeoutError:
                pass
