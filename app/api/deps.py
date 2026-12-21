"""Objects shared by every route, and the auth / feature-flag dependencies."""
from __future__ import annotations

import base64
import secrets
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, Request

from app.config import Settings
from app.conversation.brands import BrandRegistry
from app.nlu.llm import LlmNlu
from app.services import Service
from app.services.ingest import Poller
from app.services.scheduler import Scheduler
from app.storage.db import Database

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@dataclass
class AppContext:
    settings: Settings
    db: Database
    svc: Service
    brands: BrandRegistry
    poller: Poller | None
    scheduler: Scheduler
    llm: LlmNlu | None


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def ops_user(request: Request) -> str:
    """HTTP Basic auth for the ops console (any username, password = OPS_PASSWORD). Open if unset."""
    password = get_ctx(request).settings.ops_password
    if not password:
        return "ops"
    h = request.headers.get("authorization", "")
    if h.lower().startswith("basic "):
        try:
            user, _, pw = base64.b64decode(h[6:]).decode().partition(":")
        except Exception:
            user, pw = "", ""
        if secrets.compare_digest(pw, password):
            return user or "ops"
    raise HTTPException(401, "auth required", headers={"WWW-Authenticate": 'Basic realm="NDR desk"'})


def require_eval_hooks(request: Request) -> None:
    if not get_ctx(request).settings.eval_hooks_enabled:
        raise HTTPException(404, "eval hooks disabled (set EVAL_HOOKS_ENABLED=true)")
