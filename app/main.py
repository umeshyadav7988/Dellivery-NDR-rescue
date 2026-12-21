"""Application factory: wires settings, storage, the TMS client, the services and the HTTP routers.

``app`` at the bottom is what Vercel, uvicorn and Docker import (via ``index.py``).
"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import chat, eval_hooks, ops, system
from app.api.deps import AppContext
from app.api.errors import register_error_handlers
from app.config import Settings
from app.config import settings as default_settings
from app.conversation.brands import BrandRegistry
from app.nlu import Understanding
from app.nlu.llm import LlmNlu
from app.safety.pii import PiiLogFilter
from app.services import Service
from app.services.ingest import Poller
from app.services.scheduler import Scheduler
from app.storage import Database, open_database
from app.tms import DbRateLimiter, TmsClient, TmsError

log = logging.getLogger("app")


def setup_logging(level: str) -> None:
    """Every log line goes through the PII filter (phones and addresses are masked)."""
    root = logging.getLogger()
    if not any(isinstance(f, PiiLogFilter) for h in root.handlers for f in h.filters):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        handler.addFilter(PiiLogFilter())
        root.handlers = [handler]
    root.setLevel(level)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def create_app(settings: Settings | None = None, *, db: Database | None = None, tms_factory=None, llm_client=None,
               now=None) -> FastAPI:
    s = settings or default_settings
    setup_logging(s.log_level)
    db = db or open_database(s)
    if tms_factory is None and db.backend == "postgres":
        # Several instances may run at once: share the 30 req/min/key budget through the database.
        def tms_factory(api_key: str) -> TmsClient:
            return TmsClient(api_key, settings=s, clock=time.time,
                             limiter=DbRateLimiter(db, api_key, s.tms_rpm, s.tms_rpm_background))

    brands = BrandRegistry(s.brands_file)
    llm = LlmNlu(s, db=db, client=llm_client) if (llm_client is not None or s.llm_available) else None
    svc = Service(s, db, brands, Understanding(s, llm), now=now or time.time, tms_factory=tms_factory)
    poller = Poller(svc, s.tms_api_key) if s.tms_api_key else None
    scheduler = Scheduler(svc, poller, s)
    ctx = AppContext(settings=s, db=db, svc=svc, brands=brands, poller=poller, scheduler=scheduler, llm=llm)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = asyncio.Event()
        task = asyncio.create_task(scheduler.loop(stop)) if s.background_enabled else None
        if s.webhook_register and s.public_base_url and s.tms_api_key:
            try:
                url = f"{s.public_base_url}/api/webhooks/tms" + (f"?secret={s.webhook_secret}" if s.webhook_secret else "")
                await svc.tms(s.tms_api_key).register_webhook(url)
                log.info("registered TMS webhook")
            except TmsError as e:
                log.warning("webhook registration failed: %s", e)
        yield
        stop.set()
        if task:
            await task
        await svc.aclose()

    app = FastAPI(title="Dellivery NDR Rescue", version="0.1.0", lifespan=lifespan)
    app.state.ctx = ctx
    # kept for tests and tools that reach into the app
    app.state.svc = svc
    app.state.poller = poller
    app.state.settings = s

    register_error_handlers(app)
    app.include_router(system.router)
    app.include_router(eval_hooks.router)
    app.include_router(chat.router)
    app.include_router(ops.page_router)
    app.include_router(ops.router)
    return app


class _LazyApp:
    """Module-level ASGI app for hosts that import ``app.main:app`` (Vercel, ``uvicorn app.main:app``).

    Built on the first request instead of at import time, so importing this module (tests, tools)
    has no side effects such as opening a database.
    """

    def __init__(self):
        self._app: FastAPI | None = None

    async def __call__(self, scope, receive, send):
        if self._app is None:
            self._app = create_app()
        await self._app(scope, receive, send)


app = _LazyApp()
