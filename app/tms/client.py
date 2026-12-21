"""Client for the Dellivery TMS (sandbox) API.

What the sandbox does (probed on day 1, see docs/discovery.md):
* 30 requests/min per key, counted on every request including failures; 429 + Retry-After.
* ~10% random 500s ("Upstream timeout"); sometimes a write succeeds but the response is lost.
* Writes accept an Idempotency-Key; a replay returns the original response
  (header ``idempotent-replay: true``). 4xx responses are NOT stored under the key.
* No state guards: a second re-attempt with a *different* key is booked again
  (two REATTEMPT_SCHEDULED events = courier double-booked), and writes are accepted
  after RTO or opt-out. All of that protection lives on our side (write ledger).

This client gives: per-key rate limiting shared by every caller, retries with jittered
exponential backoff on 5xx/429/network errors, a deadline so a chat turn never hangs,
pagination, and idempotency keys on every write.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable

import httpx

from app.config import settings as default_settings
from app.tms.errors import TmsClientError, TmsError, TmsUnavailable, key_ref
from app.tms.ratelimit import RateLimiter, limiter_for

log = logging.getLogger("tms")


@dataclass
class TmsStats:
    requests: int = 0
    ok: int = 0
    retries: int = 0
    http_429: int = 0
    http_5xx: int = 0
    network_errors: int = 0
    client_errors: int = 0
    replays: int = 0
    by_path: dict[str, int] = field(default_factory=dict)


STATS: dict[str, TmsStats] = {}


@dataclass
class TmsResult:
    data: dict[str, Any]
    replayed: bool = False
    attempts: int = 1


class TmsClient:
    def __init__(self, api_key: str, *, base_url: str | None = None, transport: httpx.AsyncBaseTransport | None = None,
                 settings=default_settings, limiter: RateLimiter | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, clock: Callable[[], float] = time.monotonic,
                 rng: random.Random | None = None):
        if not api_key:
            raise ValueError("TMS api key required")
        self.api_key = api_key
        self.tenant = key_ref(api_key)
        self.s = settings
        self.base_url = (base_url or settings.tms_base_url).rstrip("/")
        self.limiter = limiter or limiter_for(api_key, settings)
        self.sleep = sleep
        self.clock = clock
        self.rng = rng or random.Random()
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            transport=transport,
            timeout=httpx.Timeout(settings.tms_timeout_s, connect=5.0),
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": "ndr-rescue/0.1"},
        )
        self.stats = STATS.setdefault(self.tenant, TmsStats())

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()

    # -- core -----------------------------------------------------------------

    def _backoff(self, attempt: int) -> float:
        cap = min(self.s.tms_backoff_cap_s, self.s.tms_backoff_base_s * (2 ** (attempt - 1)))
        return self.rng.uniform(cap / 2, cap)  # "equal jitter"

    async def request(self, method: str, path: str, *, json: dict | None = None, params: dict | None = None,
                      idempotency_key: str | None = None, background: bool = False,
                      deadline_s: float | None = None, max_attempts: int | None = None) -> TmsResult:
        max_attempts = max_attempts or self.s.tms_max_attempts
        deadline = self.clock() + deadline_s if deadline_s else None
        headers = {}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        attempt = 0
        limited = 0
        last: TmsError | None = None
        while attempt < max_attempts:
            attempt += 1
            await self.limiter.acquire(background=background, deadline=deadline)
            self.stats.requests += 1
            bucket = path.split("/")[2] if path.count("/") >= 2 else path
            self.stats.by_path[bucket] = self.stats.by_path.get(bucket, 0) + 1
            try:
                resp = await self._http.request(method, path, json=json, params=params, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                # For writes the response may have been lost after the TMS applied it;
                # retrying with the same Idempotency-Key is exactly what makes this safe.
                self.stats.network_errors += 1
                last = TmsUnavailable(f"network error: {type(e).__name__}", code="NETWORK")
                log.warning("tms %s %s network error (attempt %d): %s", method, path, attempt, type(e).__name__)
            else:
                if resp.status_code < 300:
                    self.stats.ok += 1
                    replayed = resp.headers.get("idempotent-replay", "").lower() == "true"
                    if replayed:
                        self.stats.replays += 1
                    try:
                        body = resp.json()
                    except ValueError:
                        body = {}
                    return TmsResult(body, replayed, attempt)
                code, msg = _error_of(resp)
                if resp.status_code == 429:
                    self.stats.http_429 += 1
                    ra = _retry_after(resp)
                    self.limiter.penalize(ra)
                    last = TmsUnavailable(f"rate limited ({ra}s)", status=429, code=code or "RATE_LIMITED")
                    log.info("tms 429 on %s %s, retry-after %.0fs", method, path, ra)
                    if deadline is not None and self.clock() + ra > deadline:
                        raise TmsUnavailable("rate limited past deadline", status=429, code="RATE_LIMITED")
                    limited += 1
                    if limited <= 12:
                        attempt -= 1  # a 429 says nothing about the call itself; the limiter now waits Retry-After
                        continue
                    break
                if resp.status_code >= 500:
                    self.stats.http_5xx += 1
                    last = TmsUnavailable(f"{resp.status_code} {code}: {msg}", status=resp.status_code, code=code)
                    log.info("tms %s %s -> %d (attempt %d)", method, path, resp.status_code, attempt)
                elif resp.status_code == 408:
                    last = TmsUnavailable("408 timeout", status=408, code=code)
                else:
                    self.stats.client_errors += 1
                    raise TmsClientError(msg or f"HTTP {resp.status_code}", status=resp.status_code, code=code)
            if attempt >= max_attempts:
                break
            self.stats.retries += 1
            delay = self._backoff(attempt)
            if deadline is not None and self.clock() + delay > deadline:
                break
            await self.sleep(delay)
        raise last or TmsUnavailable("TMS unavailable")

    # -- reads ----------------------------------------------------------------

    async def list_ndrs(self, status: str = "open", page: int = 1, per_page: int = 50, *, background: bool = False,
                        awb: str | None = None) -> dict:
        params: dict[str, Any] = {"page": page, "per_page": per_page}
        if status:
            params["status"] = status
        if awb:
            params["awb"] = awb
        return (await self.request("GET", "/v1/ndr", params=params, background=background,
                                   deadline_s=None if background else self.s.tms_inline_deadline_s)).data

    async def iter_ndrs(self, status: str = "open", *, start_page: int = 1, per_page: int = 50,
                        background: bool = True, max_pages: int | None = None) -> AsyncIterator[tuple[int, list[dict], int]]:
        """Yield (page, items, total) following ``next_page`` until it is null."""
        page: int | None = start_page
        seen = 0
        while page:
            body = await self.list_ndrs(status, page, per_page, background=background)
            yield page, body.get("data") or [], body.get("total") or 0
            seen += 1
            if max_pages and seen >= max_pages:
                return
            page = body.get("next_page")

    async def get_ndr(self, awb: str, *, background: bool = False) -> dict | None:
        body = await self.list_ndrs(status="", awb=awb, background=background)
        items = body.get("data") or []
        for it in items:
            if it.get("awb") == awb:
                return it
        return items[0] if items else None

    async def get_shipment(self, awb: str, *, background: bool = False) -> dict:
        return (await self.request("GET", f"/v1/shipments/{awb}", background=background,
                                   deadline_s=None if background else 30)).data

    async def check_pincode(self, pincode: str) -> dict:
        return (await self.request("GET", f"/v1/pincodes/{pincode}", deadline_s=30)).data

    # -- writes (always idempotent) -------------------------------------------

    async def reattempt(self, awb: str, *, date: str, slot: str, note: str, idempotency_key: str, **kw) -> TmsResult:
        return await self.request("POST", f"/v1/shipments/{awb}/reattempt",
                                  json={"date": date, "slot": slot, "note": note}, idempotency_key=idempotency_key, **kw)

    async def update_address(self, awb: str, *, line1: str, landmark: str, city: str, pincode: str,
                             idempotency_key: str, **kw) -> TmsResult:
        return await self.request("POST", f"/v1/shipments/{awb}/address",
                                  json={"line1": line1, "landmark": landmark, "city": city, "pincode": pincode},
                                  idempotency_key=idempotency_key, **kw)

    async def set_prepaid(self, awb: str, *, idempotency_key: str, **kw) -> TmsResult:
        return await self.request("POST", f"/v1/shipments/{awb}/payment-mode", json={"mode": "prepaid"},
                                  idempotency_key=idempotency_key, **kw)

    async def rto(self, awb: str, *, reason: str, idempotency_key: str, **kw) -> TmsResult:
        return await self.request("POST", f"/v1/shipments/{awb}/rto", json={"reason": reason},
                                  idempotency_key=idempotency_key, **kw)

    async def opt_out(self, awb: str, *, idempotency_key: str, **kw) -> TmsResult:
        return await self.request("POST", f"/v1/shipments/{awb}/opt-out", json={}, idempotency_key=idempotency_key, **kw)

    # -- sandbox / admin ------------------------------------------------------

    async def create_sandbox_ndr(self, reason_code: str, language: str | None, customer_name: str) -> dict:
        return (await self.request("POST", "/v1/sandbox/ndr",
                                   json={"reason_code": reason_code, "language": language, "customer_name": customer_name},
                                   deadline_s=60, idempotency_key=None, max_attempts=2)).data

    async def register_webhook(self, url: str) -> dict:
        return (await self.request("POST", "/v1/webhooks", json={"url": url}, background=True)).data


def _error_of(resp: httpx.Response) -> tuple[str | None, str | None]:
    try:
        err = resp.json().get("error") or {}
        return err.get("code"), err.get("message")
    except Exception:
        return None, resp.text[:200] if resp.text else None


def _retry_after(resp: httpx.Response) -> float:
    v = resp.headers.get("retry-after")
    try:
        return float(v) if v is not None else 30.0
    except ValueError:
        return 30.0


async def create_tenant(name: str, base_url: str | None = None, transport=None) -> dict:
    async with httpx.AsyncClient(base_url=(base_url or default_settings.tms_base_url), transport=transport, timeout=20) as c:
        for attempt in range(5):
            r = await c.post("/v1/sandbox/tenants", json={"name": name})
            if r.status_code < 300:
                return r.json()
            await asyncio.sleep(0.5 * (attempt + 1))
        r.raise_for_status()
        return {}
