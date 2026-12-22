"""Ops console: the page, conversation list / detail, takeover, manual actions, metrics, live stream."""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse

from app.api.deps import STATIC_DIR, AppContext, get_ctx, ops_user
from app.api.schemas import DemoNdr, OpsAction, OpsAgent, OpsClose, OpsText

page_router = APIRouter(include_in_schema=False)
router = APIRouter(prefix="/api/ops", tags=["ops console"])


@page_router.get("/ops")
async def ops_page(_: str = Depends(ops_user)):
    return FileResponse(STATIC_DIR / "ops.html")


# ------------------------------------------------------------------ conversations

@router.get("/conversations")
async def ops_list(status: str | None = None, reason: str | None = None, brand: str | None = None,
                   language: str | None = None, outcome: str | None = None, needs_ops: bool | None = None,
                   q: str | None = None, include_eval: bool = True, limit: int = 200, offset: int = 0,
                   _: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    await ctx.scheduler.maybe_run(full=True)
    return ctx.svc.list_conversations(status=status, reason=reason, brand=brand, language=language, outcome=outcome,
                                      needs_ops=needs_ops, q=q, include_eval=include_eval,
                                      limit=min(max(limit, 1), 500), offset=max(offset, 0))


@router.get("/conversations/{conv_id}")
async def ops_get(conv_id: str, _: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    svc = ctx.svc
    c = svc.get(conv_id)
    writes = ctx.db.find("writes", {"tenant": c["tenant"], "ndr_id": c["ndr_id"]}, order="id",
                         fields=["id", "action", "idem_key", "status", "attempts", "last_error", "payload_json",
                                 "created_at", "updated_at"])
    return {"conversation": svc.public_conv(c, full=True), "messages": svc.messages(conv_id),
            "timeline": svc.timeline(c["awb"], c["tenant"]), "writes": writes}


@router.get("/conversations/{conv_id}/tms")
async def ops_tms(conv_id: str, _: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    c = ctx.svc.get(conv_id)
    return await ctx.svc.tms(c["tms_key"]).get_shipment(c["awb"])


# ------------------------------------------------------------------ human in the loop

@router.post("/conversations/{conv_id}/takeover")
async def ops_takeover(conv_id: str, body: OpsAgent, user: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    return ctx.svc.public_conv(await ctx.svc.takeover(conv_id, body.agent or user))


@router.post("/conversations/{conv_id}/release")
async def ops_release(conv_id: str, body: OpsAgent, user: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    return ctx.svc.public_conv(await ctx.svc.release(conv_id, body.agent or user))


@router.post("/conversations/{conv_id}/messages")
async def ops_send(conv_id: str, body: OpsText, user: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    return ctx.svc.public_conv(await ctx.svc.ops_message(conv_id, body.agent or user, body.text))


@router.post("/conversations/{conv_id}/actions")
async def ops_act(conv_id: str, body: OpsAction, user: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    action = body.model_dump(exclude={"agent", "notify_customer"}, exclude_none=True)
    return ctx.svc.public_conv(await ctx.svc.ops_action(conv_id, body.agent or user, action, notify=body.notify_customer))


@router.post("/conversations/{conv_id}/close")
async def ops_close(conv_id: str, body: OpsClose, user: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    return ctx.svc.public_conv(await ctx.svc.ops_close(conv_id, body.agent or user, body.reason))


# ------------------------------------------------------------------ metrics and config

@router.get("/metrics")
async def ops_metrics(include_eval: bool = True, _: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    return ctx.svc.metrics(include_eval=include_eval)


@router.get("/brands")
async def ops_brands(_: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    return {k: vars(v) for k, v in ctx.brands.all().items()}


@router.get("/llm-calls")
async def ops_llm_calls(limit: int = 50, _: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    return ctx.db.find("llm_calls", order="-id", limit=min(max(limit, 1), 500),
                       fields=["id", "conversation_id", "at", "model", "input_tokens", "output_tokens", "cost_usd",
                               "masked_input", "ok", "error"])


# ------------------------------------------------------------------ demo and housekeeping

@router.post("/demo/ndr")
async def ops_demo(body: DemoNdr, _: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    """Create a fresh NDR in the TMS sandbox and start a conversation for it (demo / UAT)."""
    key = ctx.settings.tms_api_key
    if not key:
        raise ValueError("TMS_API_KEY is not configured on this deployment")
    ndr = await ctx.svc.tms(key).create_sandbox_ndr(body.reason_code, body.language, body.customer_name)
    conv, texts = await ctx.svc.start_from_ndr(ndr, key, source="demo")
    return {"conversation_id": conv["id"], "awb": conv["awb"], "chat_url": f"/chat/{conv['token']}", "messages": texts}


@router.post("/poll")
async def ops_poll(max_new: int = 10, _: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    if not ctx.poller:
        raise ValueError("TMS_API_KEY is not configured on this deployment")
    return await ctx.poller.run_once(max_new=max_new, max_pages=5 if ctx.settings.on_vercel else None)


@router.post("/tick")
async def ops_tick(_: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    return await ctx.scheduler.run(retries=True)


@router.get("/stream")
async def ops_stream(request: Request, _: str = Depends(ops_user), ctx: AppContext = Depends(get_ctx)):
    """Server-sent events for the console. Off on serverless hosts, where the console polls instead."""
    if not ctx.settings.live_stream:
        raise HTTPException(404, "live stream disabled on this deployment; the console polls instead")
    bus = ctx.svc.bus
    q = bus.subscribe()

    async def gen():
        try:
            yield "retry: 3000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(ev)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            bus.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
