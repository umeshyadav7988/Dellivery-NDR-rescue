"""Customer web chat (stands in for WhatsApp in the demo). Access is by the conversation's secret token."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse

from app.api.deps import STATIC_DIR, AppContext, get_ctx
from app.api.schemas import TextIn

router = APIRouter(tags=["customer chat"])


@router.get("/chat/{token}", include_in_schema=False)
async def chat_page(token: str, ctx: AppContext = Depends(get_ctx)):
    ctx.svc.by_token(token)
    return FileResponse(STATIC_DIR / "chat.html")


@router.get("/api/chat/{token}")
async def chat_info(token: str, ctx: AppContext = Depends(get_ctx)):
    c = ctx.svc.by_token(token)
    return {"brand": c.get("brand"), "awb": c["awb"], "language": c.get("language"), "status": c["status"],
            "takeover": bool(c.get("takeover"))}


@router.get("/api/chat/{token}/messages")
async def chat_messages(token: str, after: int = 0, ctx: AppContext = Depends(get_ctx)):
    c = ctx.svc.by_token(token)
    await ctx.scheduler.maybe_run(full=False)
    return {"messages": ctx.svc.messages(c["id"], after), "status": c["status"]}


@router.post("/api/chat/{token}/messages")
async def chat_send(token: str, body: TextIn, ctx: AppContext = Depends(get_ctx)):
    c = ctx.svc.by_token(token)
    if not body.text.strip():
        raise ValueError("empty message")
    texts = await ctx.svc.customer_message(c["id"], body.text.strip())
    return {"messages": [{"text": t} for t in texts]}
