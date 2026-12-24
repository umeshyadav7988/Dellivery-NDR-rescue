"""Landing page, health check, cron entry point and the TMS webhook."""
from __future__ import annotations

import secrets
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from app.api.deps import STATIC_DIR, AppContext, get_ctx
from app.services.ingest import handle_webhook

router = APIRouter(tags=["system"])

# A database round-trip above this (ms) usually means the functions and the database are in different
# regions. Same-region Atlas answers in a few ms; Vercel iad1 -> Atlas Mumbai measured ~200 ms.
SLOW_DB_MS = 150.0


@router.get("/", include_in_schema=False)
async def landing():
    return FileResponse(STATIC_DIR / "index.html")


def _db_round_trip_ms(db) -> float | None:
    """Best of two cheap reads, in ms; None if the database does not answer."""
    best = None
    try:
        for _ in range(2):
            t0 = time.perf_counter()
            db.kv_get("schema_version")
            ms = (time.perf_counter() - t0) * 1000
            best = ms if best is None else min(best, ms)
    except Exception:
        return None
    return round(best, 1)


@router.get("/healthz")
async def healthz(ctx: AppContext = Depends(get_ctx)):
    s, db = ctx.settings, ctx.db
    warnings = []
    db_ms = _db_round_trip_ms(db)
    if db_ms is None:
        warnings.append("The database is not answering. Check MONGODB_URI and MongoDB Atlas Network Access.")
    elif db.shared and db_ms > SLOW_DB_MS:
        warnings.append(f"Database round-trip is {db_ms:.0f} ms: the functions and the database are probably in "
                        "different regions. Set `regions` in vercel.json to the region nearest the database.")
    if s.on_vercel and not db.shared:
        warnings.append("No MONGODB_URI: using per-instance SQLite in /tmp. Conversations can be lost "
                        "between requests. Add a MongoDB Atlas database and set MONGODB_URI.")
    if s.on_vercel and not s.cron_secret:
        warnings.append("CRON_SECRET is not set: /api/cron/tick is open to anyone.")
    body = {"ok": db_ms is not None, "eval_hooks": s.eval_hooks_enabled,
            "llm": ctx.llm is not None and ctx.llm.available, "storage": db.backend, "db_ms": db_ms,
            "serverless": s.on_vercel, "live_stream": s.live_stream, "poller": s.poller_enabled,
            "tms": s.tms_base_url, "ops_login_required": bool(s.ops_password), "warnings": warnings}
    return body if body["ok"] else JSONResponse(body, status_code=503)


@router.get("/api/public/summary")
async def public_summary(ctx: AppContext = Depends(get_ctx)):
    """Headline numbers for the landing page. Aggregates only: no names, phones, addresses or AWBs."""
    m = ctx.svc.metrics(include_eval=True)
    return {
        "conversations": m["conversations"], "contacted": m["contacted"], "replied": m["replied"],
        "resolved": m["resolved"], "rescued": m["rescued"], "rescued_pct": m["rescued_pct"],
        "reply_rate_pct": m["reply_rate_pct"], "opted_out": m["opted_out"],
        "median_minutes_to_resolve": m["median_minutes_to_resolve_from_contact"],
        "inr_per_rescued": m["cost"]["inr_per_rescued"], "outcomes": m["outcomes"],
        "languages": {k: v["contacted"] for k, v in m["by_language"].items()},
    }


@router.get("/api/cron/tick")
async def cron_tick(request: Request, secret: str | None = None, ctx: AppContext = Depends(get_ctx)):
    """Reminders, hand-offs, write retries and NDR polling. Called by Vercel Cron (or any pinger)."""
    expected = ctx.settings.cron_secret
    if expected:
        given = request.headers.get("authorization", "").removeprefix("Bearer ").strip() or (secret or "")
        if not secrets.compare_digest(given, expected):
            raise HTTPException(401, "bad cron secret")
    return await ctx.scheduler.run(retries=True, poll=True)


@router.post("/api/webhooks/tms")
async def tms_webhook(request: Request, secret: str | None = None, ctx: AppContext = Depends(get_ctx)):
    s = ctx.settings
    if s.webhook_secret and not secrets.compare_digest(secret or "", s.webhook_secret):
        raise HTTPException(401, "bad secret")
    if not s.tms_api_key:
        raise HTTPException(503, "TMS_API_KEY not configured")
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "invalid json")
    return await handle_webhook(ctx.svc, s.tms_api_key, body)
