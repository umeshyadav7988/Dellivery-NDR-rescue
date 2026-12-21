"""Per-conversation lock that works inside one process and across serverless instances."""
from __future__ import annotations

import asyncio
import time
import uuid

from app.services.errors import Busy


class ConvLock:
    """One turn at a time per conversation.

    An asyncio lock serialises work inside this process; a database lease does the same across
    instances of a serverless deployment. The lease outlives the longest possible turn (TMS deadline
    plus LLM time), so a crashed instance only blocks a conversation until the lease expires.
    """

    def __init__(self, db, conv_id: str, local: asyncio.Lock, ttl_s: float):
        self.db = db
        self.name = f"conv:{conv_id}"
        self.local = local
        self.ttl_s = ttl_s
        self.owner = f"{uuid.uuid4().hex}"

    async def __aenter__(self):
        await self.local.acquire()
        give_up = time.monotonic() + self.ttl_s + 10
        while not self.db.try_lock(self.name, self.owner, self.ttl_s):
            if time.monotonic() > give_up:
                self.local.release()
                raise Busy(self.name)
            await asyncio.sleep(0.2)
        return self

    async def __aexit__(self, *exc):
        try:
            self.db.unlock(self.name, self.owner)
        finally:
            self.local.release()
