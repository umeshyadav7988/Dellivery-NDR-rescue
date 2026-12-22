"""In-process harness: the real app (real HTTP routes, real agent) against a mock TMS.

Used by the pytest suite and by the eval runner (``python -m eval.run_eval``).
The clock is fake (starts on a Monday 11:30 IST) so reminders and date rules are deterministic.
"""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, replace
from datetime import datetime, timezone

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.storage import SqliteStore, Store
from app.testing.mock_tms import MockTms
from app.tms import RateLimiter, TmsClient, reset_shared_state

# Monday 21 Dec 2026, 11:30 IST: a normal working morning.
MONDAY_1130_IST = datetime(2026, 12, 21, 6, 0, tzinfo=timezone.utc).timestamp()


class Clock:
    def __init__(self, t: float = MONDAY_1130_IST):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


async def no_sleep(_s: float) -> None:
    await asyncio.sleep(0)


def make_db() -> Store:
    """A fresh, empty store for one test.

    Default: SQLite in memory. ``TEST_MONGODB_URI=mongomock`` runs the same tests on an in-memory
    MongoDB fake; a real ``mongodb+srv://...`` URI runs them on MongoDB itself, in the database
    ``ndr_rescue_test`` (wiped before each test; never your app database).
    """
    uri = os.getenv("TEST_MONGODB_URI", "").strip()
    if not uri:
        return SqliteStore(":memory:")
    from app.storage.mongo import MongoStore

    if uri == "mongomock":
        import mongomock

        return MongoStore(mongomock.MongoClient(), "ndr_rescue_test")
    store = MongoStore.connect(uri, "ndr_rescue_test")
    store.reset()
    return store


def make_settings(**over) -> Settings:
    s = Settings()
    base = dict(db_path=":memory:", eval_hooks_enabled=True, background_enabled=False, poller_enabled=False,
                llm_mode="off", tms_base_url="http://tms.test", tms_api_key="", tms_rpm=1000, tms_rpm_background=1000,
                mongodb_uri="", opportunistic_tick_s=0.0, cron_secret="", live_stream=True, on_vercel=False,
                tms_backoff_base_s=0.0, tms_backoff_cap_s=0.0, tms_inline_deadline_s=30.0, ops_password="",
                log_level="WARNING")
    base.update(over)
    return replace(s, **base)


@dataclass
class Harness:
    client: TestClient
    mock: MockTms
    clock: Clock
    key: str
    app: object

    @property
    def svc(self):
        return self.app.state.svc

    def start(self, awb: str) -> dict:
        r = self.client.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": self.key})
        assert r.status_code == 200, r.text
        return r.json()

    def say(self, conv_id: str, text: str) -> list[str]:
        r = self.client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": text})
        assert r.status_code == 200, r.text
        return [m["text"] for m in r.json()["messages"]]

    def ndr(self, reason: str, lang: str | None = "en", **kw) -> dict:
        return self.mock.make_ndr(self.key, reason, lang, **kw)


def build_harness(*, fail_rate=0.0, lost_write_rate=0.0, mock_rate_limit=None, settings_over=None, llm_client=None,
                  timeout_instead_of_500=False) -> Harness:
    reset_shared_state()
    clock = Clock()
    mock = MockTms(fail_rate=fail_rate, lost_write_rate=lost_write_rate, rate_limit=mock_rate_limit, now=clock,
                   timeout_instead_of_500=timeout_instead_of_500)
    key = "tms_test_key"
    mock.add_tenant(key)
    s = make_settings(**(settings_over or {}))
    transport = httpx.MockTransport(mock.handler)

    def factory(api_key: str) -> TmsClient:
        return TmsClient(api_key, base_url="http://tms.test", transport=transport, settings=s, sleep=no_sleep,
                         limiter=RateLimiter(s.tms_rpm, s.tms_rpm_background, sleep=no_sleep))

    app = create_app(s, db=make_db(), tms_factory=factory, now=clock, llm_client=llm_client)
    client = TestClient(app)
    client.__enter__()
    return Harness(client, mock, clock, key, app)
