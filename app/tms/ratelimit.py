"""Per-API-key rate limiting for the TMS sandbox (30 requests/min per key).

``RateLimiter`` keeps the window in memory (one process: local runs, Docker).
``DbRateLimiter`` keeps it in the database so every serverless instance shares one budget.
"""
from __future__ import annotations

import asyncio
import random
import time
from collections import deque
from typing import Awaitable, Callable

from app.config import settings as default_settings
from app.tms.errors import TmsUnavailable, key_ref


class RateLimiter:
    """Sliding 60-second window per API key.

    Foreground calls (a customer is waiting) may use ``rpm`` slots; background calls
    (poller, retries) only ``rpm_background`` so they never starve live chats.
    A 429 from the server blocks the key until its Retry-After has passed.
    """

    def __init__(self, rpm: int, rpm_background: int, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, window_s: float = 60.0):
        self.rpm = max(1, rpm)
        self.rpm_background = max(1, min(rpm_background, rpm))
        self.window = window_s
        self.clock = clock
        self.sleep = sleep
        self.sent: deque[float] = deque()
        self.blocked_until = 0.0
        self._lock = asyncio.Lock()

    def _prune(self, now: float) -> None:
        while self.sent and now - self.sent[0] >= self.window:
            self.sent.popleft()

    async def acquire(self, *, background: bool = False, deadline: float | None = None) -> None:
        limit = self.rpm_background if background else self.rpm
        while True:
            async with self._lock:
                now = self.clock()
                self._prune(now)
                wait = 0.0
                if now < self.blocked_until:
                    wait = self.blocked_until - now
                elif len(self.sent) >= limit:
                    # wait until enough old requests leave the window
                    idx = len(self.sent) - limit
                    wait = self.sent[idx] + self.window - now + 0.05
                else:
                    self.sent.append(now)
                    return
            if deadline is not None and self.clock() + wait > deadline:
                raise TmsUnavailable(f"rate limit wait {wait:.1f}s exceeds deadline", code="RATE_LIMIT_DEADLINE")
            await self.sleep(max(wait, 0.01))

    def penalize(self, retry_after_s: float) -> None:
        self.blocked_until = max(self.blocked_until, self.clock() + max(retry_after_s, 0.5))

    def usage(self) -> int:
        self._prune(self.clock())
        return len(self.sent)


class DbRateLimiter:
    """The same sliding window as ``RateLimiter``, kept in the database so that every instance of a
    serverless deployment shares one budget per API key (30/min is per key, not per instance).

    A short lease (``locks`` table) makes "count, then record" atomic across instances.
    Uses wall-clock time: instances don't share a monotonic clock.
    """

    def __init__(self, db, api_key: str, rpm: int, rpm_background: int, *, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, window_s: float = 60.0):
        self.db = db
        self.tenant = key_ref(api_key)
        self.rpm = max(1, rpm)
        self.rpm_background = max(1, min(rpm_background, rpm))
        self.window = window_s
        self.clock = clock
        self.sleep = sleep
        self._lock_name = f"ratelimit:{self.tenant}"
        self._block_key = f"ratelimit_blocked_until:{self.tenant}"

    async def acquire(self, *, background: bool = False, deadline: float | None = None) -> None:
        limit = self.rpm_background if background else self.rpm
        owner = f"rl-{id(self)}-{random.random()}"
        while True:
            now = self.clock()
            wait = 0.1  # lease busy: another instance is taking a slot right now
            if self.db.try_lock(self._lock_name, owner, 5.0):
                try:
                    self.db.execute("DELETE FROM tms_calls WHERE tenant = ? AND at <= ?", (self.tenant, now - self.window))
                    blocked = float(self.db.kv_get(self._block_key, "0") or 0)
                    if now < blocked:
                        wait = blocked - now
                    else:
                        sent = [r["at"] for r in self.db.query(
                            "SELECT at FROM tms_calls WHERE tenant = ? ORDER BY at", (self.tenant,))]
                        if len(sent) < limit:
                            self.db.insert("tms_calls", {"tenant": self.tenant, "at": now})
                            return
                        wait = sent[len(sent) - limit] + self.window - now + 0.05
                finally:
                    self.db.unlock(self._lock_name, owner)
            if deadline is not None and self.clock() + wait > deadline:
                raise TmsUnavailable(f"rate limit wait {wait:.1f}s exceeds deadline", code="RATE_LIMIT_DEADLINE")
            await self.sleep(max(wait, 0.01))

    def penalize(self, retry_after_s: float) -> None:
        until = self.clock() + max(retry_after_s, 0.5)
        current = float(self.db.kv_get(self._block_key, "0") or 0)
        if until > current:
            self.db.kv_set(self._block_key, str(until))

    def usage(self) -> int:
        r = self.db.one("SELECT COUNT(*) AS n FROM tms_calls WHERE tenant = ? AND at > ?",
                        (self.tenant, self.clock() - self.window))
        return r["n"] if r else 0


_LIMITERS: dict[str, RateLimiter] = {}


def limiter_for(api_key: str, s=default_settings) -> RateLimiter:
    ref = key_ref(api_key)
    lim = _LIMITERS.get(ref)
    if lim is None:
        lim = _LIMITERS[ref] = RateLimiter(s.tms_rpm, s.tms_rpm_background)
    return lim


def reset_limiters() -> None:
    _LIMITERS.clear()
