"""TMS client (M2): retries + backoff, 429/Retry-After, rate limiting, pagination, idempotent writes."""
from __future__ import annotations

import json

import httpx
import pytest

from app.testing.mock_tms import MockTms
from app.tms import RateLimiter, TmsClient, TmsClientError, TmsUnavailable, create_tenant

from .conftest import Clock, make_settings

KEY = "tms_unit"


class FakeTime:
    """Monotonic clock + sleep that advances it, so rate-limit waits are instant but measurable."""

    def __init__(self):
        self.t = 1000.0
        self.slept: list[float] = []

    def clock(self):
        return self.t

    async def sleep(self, s):
        self.slept.append(s)
        self.t += s


def client_for(handler, *, rpm=1000, rpm_bg=1000, ft: FakeTime | None = None, **settings_over):
    ft = ft or FakeTime()
    s = make_settings(**{"tms_backoff_base_s": 0.4, "tms_backoff_cap_s": 8.0, **settings_over})
    lim = RateLimiter(rpm, rpm_bg, clock=ft.clock, sleep=ft.sleep)
    c = TmsClient(KEY, base_url="http://tms.test", transport=httpx.MockTransport(handler), settings=s,
                  limiter=lim, sleep=ft.sleep, clock=ft.clock)
    return c, ft


def scripted(*responses):
    """Handler returning the given responses in order (callables are invoked with the request)."""
    calls = []

    def handler(req: httpx.Request):
        calls.append(req)
        r = responses[min(len(calls) - 1, len(responses) - 1)]
        if isinstance(r, Exception):
            raise r
        return r(req) if callable(r) else r

    handler.calls = calls
    return handler


def err(status, code, msg="x", headers=None):
    return httpx.Response(status, json={"error": {"code": code, "message": msg}}, headers=headers or {})


OK = httpx.Response(200, json={"awb": "A1", "status": "REATTEMPT_SCHEDULED"})


# ------------------------------------------------------------------------------------------ retries

async def test_retries_5xx_with_backoff_then_succeeds():
    h = scripted(err(500, "INTERNAL"), err(500, "INTERNAL"), OK)
    c, ft = client_for(h)
    res = await c.request("GET", "/v1/shipments/A1")
    assert res.data["awb"] == "A1" and res.attempts == 3
    assert len(h.calls) == 3
    # equal-jitter exponential backoff: attempt1 in [0.2,0.4], attempt2 in [0.4,0.8]
    assert 0.2 <= ft.slept[0] <= 0.4 and 0.4 <= ft.slept[1] <= 0.8
    assert c.stats.http_5xx == 2 and c.stats.retries == 2


async def test_network_timeout_is_retried():
    h = scripted(httpx.ReadTimeout("boom"), OK)
    c, _ = client_for(h)
    res = await c.request("GET", "/v1/shipments/A1")
    assert res.attempts == 2 and c.stats.network_errors == 1


async def test_gives_up_after_max_attempts():
    h = scripted(err(500, "INTERNAL"))
    c, _ = client_for(h, tms_max_attempts=4)
    with pytest.raises(TmsUnavailable):
        await c.request("GET", "/v1/shipments/A1")
    assert len(h.calls) == 4


async def test_4xx_is_not_retried():
    h = scripted(err(422, "BAD_DATE", "date must be between ..."))
    c, _ = client_for(h)
    with pytest.raises(TmsClientError) as ei:
        await c.request("POST", "/v1/shipments/A1/reattempt", json={}, idempotency_key="k1")
    assert ei.value.code == "BAD_DATE" and ei.value.status == 422
    assert len(h.calls) == 1


async def test_401_is_client_error():
    c, _ = client_for(scripted(err(401, "UNAUTHORIZED")))
    with pytest.raises(TmsClientError) as ei:
        await c.request("GET", "/v1/ndr")
    assert ei.value.status == 401


async def test_429_honours_retry_after_and_does_not_burn_attempts():
    h = scripted(err(429, "RATE_LIMITED", headers={"Retry-After": "7"}), err(429, "RATE_LIMITED", headers={"Retry-After": "3"}), OK)
    c, ft = client_for(h, tms_max_attempts=1)
    res = await c.request("GET", "/v1/shipments/A1")
    assert res.data["awb"] == "A1"
    assert c.stats.http_429 == 2
    assert sum(ft.slept) >= 10  # waited out both Retry-After windows


async def test_429_past_deadline_raises_unavailable():
    c, _ = client_for(scripted(err(429, "RATE_LIMITED", headers={"Retry-After": "120"})))
    with pytest.raises(TmsUnavailable):
        await c.request("GET", "/v1/shipments/A1", deadline_s=30)


async def test_deadline_stops_retrying():
    h = scripted(err(500, "INTERNAL"))
    c, ft = client_for(h, tms_backoff_base_s=10, tms_backoff_cap_s=10, tms_max_attempts=20)
    with pytest.raises(TmsUnavailable):
        await c.request("GET", "/v1/shipments/A1", deadline_s=12)
    assert len(h.calls) <= 3


# ------------------------------------------------------------------------------------------ idempotency

async def test_write_sends_same_idempotency_key_on_every_retry():
    h = scripted(err(500, "INTERNAL"), httpx.ReadTimeout("lost"), OK)
    c, _ = client_for(h)
    await c.reattempt("A1", date="2026-12-22", slot="morning", note="n", idempotency_key="ndr-N1-reattempt-v1")
    keys = {r.headers.get("idempotency-key") for r in h.calls}
    assert keys == {"ndr-N1-reattempt-v1"}
    assert json.loads(h.calls[0].content) == {"date": "2026-12-22", "slot": "morning", "note": "n"}


async def test_lost_response_is_replayed_not_reapplied():
    """The TMS applies the write but the response is lost; the retry with the same key is a replay."""
    clock = Clock()
    mock = MockTms(rate_limit=None, now=clock)
    mock.add_tenant(KEY)
    n = mock.make_ndr(KEY, "CUSTOMER_NOT_REACHABLE")
    mock.force_lost_next = 1
    c, _ = client_for(mock.handler)
    res = await c.reattempt(n["awb"], date="2026-12-22", slot="evening", note="n", idempotency_key="k-lost")
    assert res.replayed is True and res.attempts == 2
    assert len(mock.events(KEY, n["awb"], "REATTEMPT_SCHEDULED")) == 1
    assert c.stats.replays == 1


async def test_rejected_write_is_not_cached_under_key():
    clock = Clock()
    mock = MockTms(rate_limit=None, now=clock)
    mock.add_tenant(KEY)
    n = mock.make_ndr(KEY, "CUSTOMER_NOT_REACHABLE")
    c, _ = client_for(mock.handler)
    with pytest.raises(TmsClientError):
        await c.reattempt(n["awb"], date="2027-01-30", slot="evening", note="", idempotency_key="k1")
    res = await c.reattempt(n["awb"], date="2026-12-22", slot="evening", note="", idempotency_key="k2")
    assert not res.replayed and res.data["next_attempt"] == {"date": "2026-12-22", "slot": "evening"}


# ------------------------------------------------------------------------------------------ rate limiting

async def test_limiter_spreads_requests_over_window():
    ft = FakeTime()
    lim = RateLimiter(3, 3, clock=ft.clock, sleep=ft.sleep)
    for _ in range(7):
        await lim.acquire()
    # 7 requests at 3/min need two full extra windows
    assert ft.t - 1000.0 >= 120
    assert lim.usage() <= 3


async def test_background_share_leaves_room_for_live_chats():
    ft = FakeTime()
    lim = RateLimiter(5, 2, clock=ft.clock, sleep=ft.sleep)
    await lim.acquire(background=True)
    await lim.acquire(background=True)
    t_before = ft.t
    await lim.acquire()                      # foreground still has room: no wait
    await lim.acquire()
    assert ft.t == t_before
    await lim.acquire(background=True)       # background must wait for the window
    assert ft.t > t_before


async def test_limiter_deadline_raises():
    ft = FakeTime()
    lim = RateLimiter(1, 1, clock=ft.clock, sleep=ft.sleep)
    await lim.acquire()
    with pytest.raises(TmsUnavailable):
        await lim.acquire(deadline=ft.clock() + 5)


async def test_client_never_exceeds_server_rate_limit():
    """Against a 30/min server, 70 calls through a 27/min limiter never see a 429."""
    ft = FakeTime()
    mock = MockTms(rate_limit=30, now=ft.clock)
    mock.add_tenant(KEY)
    n = mock.make_ndr(KEY, "CUSTOMER_NOT_REACHABLE")
    c, _ = client_for(mock.handler, rpm=27, rpm_bg=15, ft=ft)
    for _ in range(70):
        await c.get_shipment(n["awb"], background=True)
    assert c.stats.http_429 == 0
    assert not [r for r in mock.requests if r[2] == 429]


async def test_client_recovers_from_server_429():
    """A limiter that is too generous gets 429s; the client backs off by Retry-After and still finishes."""
    ft = FakeTime()
    mock = MockTms(rate_limit=30, now=ft.clock)
    mock.add_tenant(KEY)
    n = mock.make_ndr(KEY, "CUSTOMER_NOT_REACHABLE")
    c, _ = client_for(mock.handler, rpm=1000, rpm_bg=1000, ft=ft)
    for _ in range(40):
        await c.get_shipment(n["awb"], background=True)   # no deadline: waits out Retry-After
    assert c.stats.http_429 >= 1 and c.stats.ok == 40


# ------------------------------------------------------------------------------------------ pagination / reads

async def test_iter_ndrs_follows_next_page():
    mock = MockTms(rate_limit=None)
    mock.add_tenant(KEY)
    for _ in range(123):
        mock.make_ndr(KEY, "ADDRESS_ISSUE")
    c, _ = client_for(mock.handler)
    pages, seen = [], []
    async for page, items, total in c.iter_ndrs("open"):
        pages.append(page)
        seen += items
        assert total == 123
    assert pages == [1, 2, 3] and len(seen) == 123 and len({n["awb"] for n in seen}) == 123


async def test_get_ndr_by_awb_and_pincode():
    mock = MockTms(rate_limit=None)
    mock.add_tenant(KEY)
    n = mock.make_ndr(KEY, "COD_NOT_READY")
    c, _ = client_for(mock.handler)
    assert (await c.get_ndr(n["awb"]))["ndr_id"] == n["ndr_id"]
    assert await c.get_ndr("NOPE") is None
    assert (await c.check_pincode("560038"))["serviceable"] is True
    assert (await c.check_pincode("999999"))["serviceable"] is False


async def test_create_tenant_helper():
    mock = MockTms(rate_limit=None)
    out = await create_tenant("x", base_url="http://tms.test", transport=httpx.MockTransport(mock.handler))
    assert out["api_key"] in mock.keys
