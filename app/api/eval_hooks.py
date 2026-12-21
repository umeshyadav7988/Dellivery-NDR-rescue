"""Test hooks for the automated grader. The two POST contracts are fixed by the brief: do not change them."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import AppContext, get_ctx, require_eval_hooks
from app.api.schemas import EvalStart, ExpireWait, TextIn

router = APIRouter(prefix="/api/eval", tags=["eval hooks"], dependencies=[Depends(require_eval_hooks)])


@router.post("/conversations")
async def eval_start(body: EvalStart, ctx: AppContext = Depends(get_ctx)):
    conv, texts = await ctx.svc.start_for_awb(body.awb.strip(), body.tms_api_key.strip(), source="eval", is_eval=True)
    await ctx.scheduler.maybe_run(full=False)
    return {"conversation_id": conv["id"], "messages": [{"text": t} for t in texts]}


@router.post("/conversations/{conv_id}/messages")
async def eval_message(conv_id: str, body: TextIn, ctx: AppContext = Depends(get_ctx)):
    ctx.svc.get(conv_id)
    texts = await ctx.svc.customer_message(conv_id, body.text)
    await ctx.scheduler.maybe_run(full=False)
    return {"messages": [{"text": t} for t in texts]}


# Extra, read-only / test-only helpers for debugging runs.

@router.get("/conversations/{conv_id}")
async def eval_get(conv_id: str, ctx: AppContext = Depends(get_ctx)):
    svc = ctx.svc
    c = svc.get(conv_id)
    return {"conversation": svc.public_conv(c, full=True), "messages": svc.messages(conv_id),
            "timeline": svc.timeline(c["awb"], c["tenant"])}


@router.post("/conversations/{conv_id}/expire-wait")
async def eval_expire(conv_id: str, body: ExpireWait, ctx: AppContext = Depends(get_ctx)):
    """Pretend the customer has been silent for ``seconds`` longer, then run the scheduler once."""
    svc = ctx.svc
    c = svc.get(conv_id)
    history = svc.messages(conv_id)
    last = history[-1]["id"] if history else 0
    if c.get("last_agent_at"):
        ctx.db.update("conversations", {"id": conv_id}, {"last_agent_at": c["last_agent_at"] - body.seconds})
    await svc.tick()
    new = [m for m in svc.messages(conv_id, last) if m["direction"] == "out"]
    c = svc.get(conv_id)
    return {"messages": [{"text": m["text"]} for m in new], "status": c["status"], "needs_ops": bool(c["needs_ops"])}
