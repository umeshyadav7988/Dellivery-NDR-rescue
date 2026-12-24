"""Serverless deployment behaviour: shared leases and rate limit, several instances, cron, opportunistic ticks."""
from __future__ import annotations

import asyncio
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.main import create_app
from app.services.locks import ConvLock
from app.tms import DbRateLimiter, RateLimiter, TmsClient, TmsUnavailable

from .conftest import build_harness, make_db, make_settings, no_sleep


class FakeTime:
    def __init__(self):
        self.t = 1_000_000.0

    def clock(self):
        return self.t

    async def sleep(self, s):
        self.t += s


# ------------------------------------------------------------------------------------------ leases

def test_lease_lock_semantics():
    db = make_db()
    assert db.try_lock("x", "a", 30)
    assert not db.try_lock("x", "b", 30)        # held by a
    assert db.try_lock("x", "a", 30)            # a may renew
    db.unlock("x", "b")                         # b can't release a's lease
    assert not db.try_lock("x", "b", 30)
    db.unlock("x", "a")
    assert db.try_lock("x", "b", 30)
    assert db.try_lock("y", "c", -1)            # an already-expired lease ...
    assert db.try_lock("y", "d", 30)            # ... can be taken over


async def test_conversation_lock_serialises_across_instances():
    db = make_db()
    order = []

    async def turn(tag, local):
        async with ConvLock(db, "c1", local, ttl_s=30):
            order.append(f"{tag}-in")
            await asyncio.sleep(0.3)
            order.append(f"{tag}-out")

    # two "instances": separate in-process locks, one shared database lease
    await asyncio.gather(turn("A", asyncio.Lock()), turn("B", asyncio.Lock()))
    assert order in (["A-in", "A-out", "B-in", "B-out"], ["B-in", "B-out", "A-in", "A-out"])


# ------------------------------------------------------------------------------------------ shared rate limit

async def test_db_rate_limiter_is_shared_between_instances():
    db = make_db()
    ft = FakeTime()
    a = DbRateLimiter(db, "key1", 3, 3, clock=ft.clock, sleep=ft.sleep)
    b = DbRateLimiter(db, "key1", 3, 3, clock=ft.clock, sleep=ft.sleep)     # another instance, same key
    other = DbRateLimiter(db, "key2", 3, 3, clock=ft.clock, sleep=ft.sleep)  # another key: own budget
    for lim in (a, b, a):
        await lim.acquire()
    t0 = ft.t
    await other.acquire()
    assert ft.t == t0                        # key2 is unaffected
    await b.acquire()                        # 4th call on key1 must wait for the window
    assert ft.t - t0 >= 60
    assert a.usage() <= 3


async def test_db_rate_limiter_background_share_penalty_and_deadline():
    db = make_db()
    ft = FakeTime()
    lim = DbRateLimiter(db, "k", 4, 1, clock=ft.clock, sleep=ft.sleep)
    await lim.acquire(background=True)
    t0 = ft.t
    await lim.acquire()                      # foreground still has room
    assert ft.t == t0
    await lim.acquire(background=True)       # background share used up -> waits
    assert ft.t > t0
    lim.penalize(45)                         # a 429 from the TMS blocks every instance
    t1 = ft.t
    await lim.acquire()
    assert ft.t - t1 >= 45
    lim.penalize(500)
    with pytest.raises(TmsUnavailable):
        await lim.acquire(deadline=ft.clock() + 10)


# ------------------------------------------------------------------------------------------ two app instances

def test_two_instances_share_one_database_and_never_double_book():
    h = build_harness()
    try:
        db = h.svc.db
        transport = httpx.MockTransport(h.mock.handler)
        s = make_settings()

        def factory(api_key):
            return TmsClient(api_key, base_url="http://tms.test", transport=transport, settings=s, sleep=no_sleep,
                             limiter=RateLimiter(1000, 1000, sleep=no_sleep))

        app_b = create_app(s, db=db, tms_factory=factory, now=h.clock)
        b = TestClient(app_b)
        b.__enter__()
        try:
            n = h.ndr("CUSTOMER_NOT_REACHABLE", "en")
            cid = h.start(n["awb"])["conversation_id"]                 # instance A
            r = b.post(f"/api/eval/conversations/{cid}/messages", json={"text": "tomorrow evening"})   # instance B
            assert r.status_code == 200 and r.json()["messages"]
            # the customer double-taps "yes"; the two requests land on different instances at once
            results = {}

            def confirm(name, client):
                results[name] = client.post(f"/api/eval/conversations/{cid}/messages", json={"text": "yes"})

            ts = [threading.Thread(target=confirm, args=("a", h.client)), threading.Thread(target=confirm, args=("b", b))]
            [t.start() for t in ts]
            [t.join() for t in ts]
            assert all(r.status_code == 200 for r in results.values())
            assert len(h.mock.events(h.key, n["awb"], "REATTEMPT_SCHEDULED")) == 1
            assert h.svc.get(cid)["status"] == "resolved"
        finally:
            b.__exit__(None, None, None)
    finally:
        h.client.__exit__(None, None, None)


# ------------------------------------------------------------------------------------------ scheduler without a loop

def test_cron_endpoint_requires_secret_and_runs_scheduler():
    h = build_harness(settings_over={"cron_secret": "s" * 20})
    try:
        n = h.ndr("CUSTOMER_NOT_REACHABLE", "en")
        cid = h.start(n["awb"])["conversation_id"]
        h.clock.advance(10_000)                                    # customer silent for hours
        assert h.client.get("/api/cron/tick").status_code == 401
        assert h.client.get("/api/cron/tick", headers={"Authorization": "Bearer wrong"}).status_code == 401
        r = h.client.get("/api/cron/tick", headers={"Authorization": "Bearer " + "s" * 20})
        assert r.status_code == 200 and r.json()["reminders"] == 1
        assert h.svc.messages(cid)[-1]["template"] == "reminder"
        assert h.client.get(f"/api/cron/tick?secret={'s' * 20}").status_code == 200
    finally:
        h.client.__exit__(None, None, None)


def test_opportunistic_tick_sends_due_reminders_on_other_traffic():
    # The throttle runs on wall-clock time: keep the window wide so a slow database (real MongoDB
    # Atlas over the network) cannot let it lapse between the two requests below.
    h = build_harness(settings_over={"opportunistic_tick_s": 600.0})
    try:
        idle = h.start(h.ndr("CUSTOMER_NOT_REACHABLE", "en")["awb"])["conversation_id"]
        h.clock.advance(10_000)
        h.svc.db.kv_set("scheduler:last_tick", "0")              # throttle window has passed
        other = h.start(h.ndr("ADDRESS_ISSUE", "en")["awb"])["conversation_id"]      # any request triggers a pass
        assert h.svc.messages(idle)[-1]["template"] == "reminder"
        assert h.svc.messages(other)[-1]["template"] != "reminder"
        # throttled: an immediate second request does not run another pass
        h.clock.advance(10_000)
        h.start(h.ndr("ADDRESS_ISSUE", "en")["awb"])
        assert h.svc.messages(other)[-1]["template"] != "reminder"
    finally:
        h.client.__exit__(None, None, None)


def test_parked_write_is_retried_when_customer_writes_again(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE", "en")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "tomorrow evening")
    h.mock.force_fail_next = 10_000
    h.say(cid, "yes")
    assert h.svc.get(cid)["status"] == "pending_write"
    h.mock.force_fail_next = 0                                     # TMS recovers; no cron has run
    out = h.say(cid, "hello? is it booked?")
    assert out and h.svc.messages(cid)[-1]["template"] == "done_reattempt"
    assert len(h.mock.events(h.key, n["awb"], "REATTEMPT_SCHEDULED")) == 1


# ------------------------------------------------------------------------------------------ poller resumes

def test_poller_resumes_across_passes():
    h = build_harness(settings_over={"tms_api_key": "tms_test_key"})
    try:
        for _ in range(120):
            h.ndr("CUSTOMER_NOT_REACHABLE", "en")
        poller = h.app.state.poller
        got = []
        for _ in range(4):
            r = h.client.portal.call(lambda: poller.run_once(max_new=100, max_pages=1, full=False))
            got.append(r["started"])
        assert sum(got) == 120 and got[:3] == [50, 50, 20]
    finally:
        h.client.__exit__(None, None, None)


# ------------------------------------------------------------------------------------------ health, pages, entrypoint

def test_health_warns_about_ephemeral_storage_on_vercel():
    h = build_harness(settings_over={"on_vercel": True, "live_stream": False})
    try:
        hz = h.client.get("/healthz").json()
        assert hz["serverless"] and hz["storage"] in ("sqlite", "mongodb") and not hz["live_stream"]
        if hz["storage"] == "sqlite":
            assert any("MONGODB_URI" in w for w in hz["warnings"])
        assert any("CRON_SECRET" in w for w in hz["warnings"])
        assert h.client.get("/api/ops/stream").status_code == 404
    finally:
        h.client.__exit__(None, None, None)


def test_landing_page_is_public():
    h = build_harness(settings_over={"ops_password": "pw"})
    try:
        r = h.client.get("/")
        assert r.status_code == 200 and "NDR Rescue" in r.text
        assert h.client.get("/ops").status_code == 401
    finally:
        h.client.__exit__(None, None, None)


def test_module_level_app_is_lazy(monkeypatch):
    built = []
    h = build_harness()

    def fake_create_app():
        built.append(1)
        return h.app

    try:
        lazy = main_module._LazyApp()
        assert not built                                  # importing / constructing has no side effects
        monkeypatch.setattr(main_module, "create_app", fake_create_app)
        with TestClient(lazy) as c:
            assert c.get("/healthz").json()["ok"] is True
            c.get("/healthz")
        assert built == [1]                               # built once, on first use
    finally:
        h.client.__exit__(None, None, None)


def test_startup_failure_answers_503_and_retries(monkeypatch):
    """An unreachable database must not crash every request with a traceback: 503, then retry."""
    main = main_module

    calls = {"n": 0}

    def broken():
        calls["n"] += 1
        raise RuntimeError("database unreachable")

    monkeypatch.setattr(main, "create_app", broken)
    lazy = main._LazyApp()
    c = TestClient(lazy)                                     # plain HTTP requests, as on Vercel (no lifespan)
    for _ in range(2):
        r = c.get("/healthz")
        assert r.status_code == 503
        assert r.json()["error"] == "startup_failed" and "MONGODB_URI" in r.json()["hint"]
    assert calls["n"] == 2                                   # not cached: the next request tries again


def test_health_reports_database_round_trip(monkeypatch):
    from app.api import system

    h = build_harness()
    try:
        hz = h.client.get("/healthz").json()
        assert hz["ok"] is True and isinstance(hz["db_ms"], float) and hz["db_ms"] >= 0
        assert not any("round-trip" in w for w in hz["warnings"])

        # a shared database that answers slowly: most likely the functions run in another region
        monkeypatch.setattr(system, "SLOW_DB_MS", -1.0)
        monkeypatch.setattr(h.svc.db, "shared", True)
        hz = h.client.get("/healthz").json()
        assert hz["ok"] is True and any("round-trip" in w and "vercel.json" in w for w in hz["warnings"])
        monkeypatch.undo()

        # a database that does not answer: 503, ok false, and a hint
        def down(*_a, **_k):
            raise ConnectionError("no route to database")

        monkeypatch.setattr(h.svc.db, "kv_get", down)
        r = h.client.get("/healthz")
        assert r.status_code == 503
        assert r.json()["ok"] is False and r.json()["db_ms"] is None
        assert any("Network Access" in w for w in r.json()["warnings"])
    finally:
        monkeypatch.undo()
        h.client.__exit__(None, None, None)
