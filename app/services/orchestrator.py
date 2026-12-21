"""Orchestrator: NDR in -> conversation -> outcome -> TMS write-back -> timeline -> ops console."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from app.config import Settings
from app.conversation import dates
from app.conversation import templates as tpl
from app.conversation.agent import Agent, Decision, Reply, valid_pincode_format
from app.conversation.brands import BrandRegistry
from app.conversation.lang import opening_language
from app.nlu import Understanding
from app.safety.guard import promise_violations
from app.services.bus import Bus
from app.services.errors import Busy, Conflict, NotFound  # noqa: F401  (Busy re-exported for callers)
from app.services.locks import ConvLock
from app.services.queries import RESCUE_OUTCOMES, ConsoleQueries  # noqa: F401
from app.storage import Database
from app.tms import TmsClient, TmsError, WriteLedger, key_ref

log = logging.getLogger("service")

# action type used by the agent -> ledger action name
LEDGER_ACTION = {"reattempt": "reattempt", "address": "address", "prepaid": "prepaid", "rto": "rto", "opt_out": "opt_out"}


class Service(ConsoleQueries):
    """Runs every conversation: starts it, handles each turn, writes outcomes back, runs timers."""

    def __init__(self, settings: Settings, db: Database, brands: BrandRegistry, nlu: Understanding, *,
                 now: Callable[[], float] = time.time, tms_factory: Callable[[str], TmsClient] | None = None):
        self.s = settings
        self.db = db
        self.brands = brands
        self.nlu = nlu
        self.now = now
        self.ist_clock = lambda: datetime.fromtimestamp(self.now(), tz=timezone.utc)
        self.agent = Agent(clock=self.ist_clock, max_unclear=settings.max_unclear_turns)
        self._tms_factory = tms_factory or (lambda key: TmsClient(key, settings=settings))
        self._clients: dict[str, TmsClient] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._pincode_cache: dict[str, tuple[float, dict]] = {}
        self.bus = Bus()
        self.ledger = WriteLedger(db, self.tms, now=now, inline_deadline_s=settings.tms_inline_deadline_s,
                                  on_event=self._ledger_event)

    # ------------------------------------------------------------------ infra

    def tms(self, api_key: str) -> TmsClient:
        ref = key_ref(api_key)
        c = self._clients.get(ref)
        if c is None:
            c = self._clients[ref] = self._tms_factory(api_key)
        return c

    async def aclose(self) -> None:
        for c in self._clients.values():
            await c.aclose()

    def lock(self, conv_id: str) -> "ConvLock":
        lk = self._locks.get(conv_id)
        if lk is None:
            lk = self._locks[conv_id] = asyncio.Lock()
        return ConvLock(self.db, conv_id, lk, ttl_s=self.s.tms_inline_deadline_s + 90)

    def event(self, conv: dict, kind: str, detail: dict | None = None, actor: str = "system") -> None:
        self.db.insert("events", {"tenant": conv.get("tenant"), "awb": conv["awb"], "conversation_id": conv.get("id"),
                                  "at": self.now(), "kind": kind, "actor": actor, "detail_json": detail or {}})
        self.bus.publish({"type": "event", "kind": kind, "conversation_id": conv.get("id"), "awb": conv["awb"]})

    def _ledger_event(self, conv_ref: dict, kind: str, detail: dict) -> None:
        self.event(conv_ref, kind, detail, actor="tms" if kind != "TMS_WRITE_ATTEMPT" else "agent")

    def get(self, conv_id: str) -> dict:
        c = self.db.one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
        if not c:
            raise NotFound(conv_id)
        return c

    def by_token(self, token: str) -> dict:
        c = self.db.one("SELECT * FROM conversations WHERE token = ?", (token,))
        if not c:
            raise NotFound(token)
        return c

    def _save(self, conv: dict, **values) -> dict:
        values["updated_at"] = self.now()
        self.db.update("conversations", {"id": conv["id"]}, values)
        conv.update(values)
        self.bus.publish({"type": "conversation", "conversation_id": conv["id"], "status": conv.get("status")})
        return conv

    def _phone_hash(self, tenant: str, phone: str | None) -> str | None:
        if not phone:
            return None
        return hashlib.sha256(f"{tenant}:{phone}".encode()).hexdigest()[:24]

    def _is_quiet(self) -> bool:
        h = dates.ist_now(self.ist_clock).hour
        a, b = self.s.quiet_hours_start, self.s.quiet_hours_end
        return (h >= a or h < b) if a > b else (a <= h < b)

    # ------------------------------------------------------------------ messaging

    def _render(self, conv: dict, reply: Reply) -> str:
        brand = self.brands.get(conv.get("brand"))
        kw = {**self.agent.base_kw(conv, brand), **reply.kw}
        return tpl.render(reply.key, conv.get("language") or "en", **kw)

    def _send(self, conv: dict, replies: list[Reply], sender: str = "bot") -> list[str]:
        texts = []
        for r in replies:
            text = self._render(conv, r)
            bad = promise_violations(text)
            if bad:  # cannot happen with reviewed templates; refuse loudly if someone edits one badly
                log.error("blocked outbound bot message (template %s) for promise terms %s", r.key, bad)
                self.event(conv, "MESSAGE_BLOCKED", {"template": r.key, "terms": bad})
                continue
            self._store_out(conv, text, sender, r.key)
            texts.append(text)
        return texts

    def _store_out(self, conv: dict, text: str, sender: str, template: str | None) -> None:
        now = self.now()
        mid = self.db.insert("messages", {"conversation_id": conv["id"], "direction": "out", "sender": sender,
                                          "text": text, "template": template, "lang": conv.get("language"), "at": now})
        vals = {"last_agent_at": now}
        if not conv.get("first_contact_at"):
            vals["first_contact_at"] = now
        self._save(conv, **vals)
        self.event(conv, "MESSAGE_SENT", {"message_id": mid, "template": template, "sender": sender}, actor=sender)
        self.bus.publish({"type": "message", "conversation_id": conv["id"], "id": mid})

    # ------------------------------------------------------------------ start

    async def start_for_awb(self, awb: str, tms_key: str, *, source: str = "eval", is_eval: bool = True) -> tuple[dict, list[str]]:
        client = self.tms(tms_key)
        ndr = await client.get_ndr(awb)
        if not ndr:
            raise NotFound(f"no NDR for AWB {awb}")
        return await self.start_from_ndr(ndr, tms_key, source=source, is_eval=is_eval)

    async def start_from_ndr(self, ndr: dict, tms_key: str, *, source: str, is_eval: bool = False) -> tuple[dict, list[str]]:
        tenant = key_ref(tms_key)
        ndr_id = ndr.get("ndr_id") or f"AWB-{ndr['awb']}"
        brand_cfg = self.brands.get(ndr.get("brand"))
        customer = ndr.get("customer") or {}
        phone_hash = self._phone_hash(tenant, customer.get("phone"))

        existing = self.db.one("SELECT * FROM conversations WHERE tenant=? AND ndr_id=? AND status != 'superseded' "
                               "ORDER BY created_at DESC LIMIT 1", (tenant, ndr_id))
        if existing:
            if existing["status"] in ("opted_out", "suppressed") or existing.get("opted_out"):
                return existing, []  # STOP means never again
            if source != "eval":
                return existing, []  # poller / webhook duplicates
            self._save(existing, status="superseded", state="done")
            self.event(existing, "CONVERSATION_SUPERSEDED", {"by": "new eval start"})

        suppressed = False
        if phone_hash and not is_eval:
            # Cross-shipment STOP: same customer, same brand. (Not applied to eval hooks: the sandbox reuses
            # one phone number for every NDR it creates, see docs/discovery.md.)
            suppressed = bool(self.db.one("SELECT 1 FROM optouts WHERE tenant=? AND phone_hash=? AND brand=?",
                                          (tenant, phone_hash, ndr.get("brand") or "")))
        now = self.now()
        attempted = _parse_ts(ndr.get("attempted_at"))
        addr = ndr.get("address") or {}
        conv = {
            "id": "c_" + uuid.uuid4().hex[:16],
            "token": secrets.token_urlsafe(16),
            "tenant": tenant, "tms_key": tms_key, "source": source, "is_eval": int(is_eval),
            "awb": ndr["awb"], "ndr_id": ndr_id, "brand": ndr.get("brand"), "reason_code": ndr.get("reason_code"),
            "courier_remark": ndr.get("courier_remark"), "attempt_no": ndr.get("attempt_no"),
            "attempted_at": attempted, "cod_amount": ndr.get("cod_amount"), "payment_mode": ndr.get("payment_mode"),
            "customer_name": customer.get("name"), "phone": customer.get("phone"), "phone_hash": phone_hash,
            "city": addr.get("city"), "address_json": addr, "items_json": ndr.get("items") or [],
            "preferred_language": customer.get("preferred_language"),
            "language": opening_language(customer.get("preferred_language"), addr.get("city"), brand_cfg.languages),
            "state": "intent", "status": "active", "reminders_sent": 0, "unclear_count": 0, "offtopic_count": 0,
            "takeover": 0, "needs_ops": 0, "opted_out": 0, "created_at": now, "updated_at": now,
        }
        if suppressed:
            conv.update(status="suppressed", state="done", close_reason="customer_opted_out_earlier", opted_out=1)
        elif source in ("poller", "webhook") and self._is_quiet():
            conv["status"] = "queued"  # opener goes out when quiet hours end
        self.db.insert("conversations", conv)
        self.db.insert_ignore("ndr_seen", {"tenant": tenant, "ndr_id": ndr_id, "awb": ndr["awb"], "source": source,
                                           "seen_at": now, "conversation_id": conv["id"]})
        conv = self.get(conv["id"])
        self.event(conv, "NDR_RECEIVED", {"reason_code": conv["reason_code"], "courier_remark": conv["courier_remark"],
                                          "attempt_no": conv["attempt_no"], "source": source})
        if suppressed:
            self.event(conv, "SUPPRESSED", {"why": "customer said STOP on an earlier shipment of this brand"})
            return conv, []
        if conv["status"] == "queued":
            self.event(conv, "QUEUED_QUIET_HOURS", {})
            return conv, []
        return conv, self._open(conv)

    def _open(self, conv: dict) -> list[str]:
        brand = self.brands.get(conv.get("brand"))
        self.event(conv, "CONVERSATION_STARTED", {"language": conv["language"], "tone": brand.tone})
        return self._send(conv, [self.agent.opener(conv, brand)])

    # ------------------------------------------------------------------ customer turn

    async def customer_message(self, conv_id: str, text: str) -> list[str]:
        async with self.lock(conv_id):
            conv = self.get(conv_id)
            now = self.now()
            mid = self.db.insert("messages", {"conversation_id": conv_id, "direction": "in", "sender": "customer",
                                              "text": text, "at": now})
            vals = {"last_customer_at": now}
            if not conv.get("first_reply_at"):
                vals["first_reply_at"] = now
            self._save(conv, **vals)
            self.event(conv, "MESSAGE_RECEIVED", {"message_id": mid}, actor="customer")
            self.bus.publish({"type": "message", "conversation_id": conv_id, "id": mid})

            if conv["status"] in ("opted_out", "suppressed", "superseded") or conv.get("opted_out"):
                return []
            if conv["status"] == "queued":
                return []
            if conv.get("takeover"):
                return []  # a human is handling it; the console shows the message live
            if conv["status"] == "pending_write":
                # The customer is back while their write-back is parked: retry it now, on their turn.
                w = self.db.one("SELECT * FROM writes WHERE conversation_id=? AND status='retrying' ORDER BY id DESC LIMIT 1",
                                (conv_id,))
                if w:
                    texts = await self._retry_parked(conv, w, background=False)
                    conv = self.get(conv_id)
                    if texts or conv["status"] != "pending_write":
                        return texts

            brand = self.brands.get(conv.get("brand"))
            last_bot = self.db.one("SELECT text FROM messages WHERE conversation_id=? AND direction='out' ORDER BY id DESC LIMIT 1",
                                   (conv_id,))
            p = await self.nlu.understand(text, state=conv.get("state") or "intent", reason_code=conv.get("reason_code"),
                                          city=conv.get("city"), last_bot_message=(last_bot or {}).get("text"),
                                          customer_name=conv.get("customer_name"), conversation_id=conv_id,
                                          clock=self.ist_clock)
            if p.lang and p.lang in brand.languages and p.lang != conv.get("language"):
                self._save(conv, language=p.lang)
            self.event(conv, "UNDERSTOOD", {"intent": p.intent, "source": p.source, "confident": p.confident,
                                            "language": p.lang, "day_offset": p.day_offset,
                                            "date": p.date.isoformat() if p.date else None, "slot": p.slot,
                                            "has_address": p.has_address})

            async def check_pincode(pin: str) -> dict | None:
                return await self._check_pincode(conv, pin)

            d = await self.agent.on_message(conv, p, brand, check_pincode)
            return await self._apply(conv, d)

    async def _apply(self, conv: dict, d: Decision) -> list[str]:
        vals: dict[str, Any] = {}
        if d.state:
            vals["state"] = d.state
        if d.status:
            vals["status"] = d.status
        if d.clear_pending:
            vals["pending_json"] = None
        elif d.pending is not None:
            vals["pending_json"] = d.pending
        if d.close_reason:
            vals["close_reason"] = d.close_reason
        if d.needs_ops:
            vals["needs_ops"], vals["ops_reason"] = 1, d.needs_ops
        for k, inc in d.inc.items():
            vals[k] = (conv.get(k) or 0) + inc
        if vals:
            self._save(conv, **vals)
        if d.note:
            self.event(conv, "OUTCOME_" + d.note.split()[0].upper(), {"detail": d.note, "pending": conv.get("pending_json")},
                       actor="agent")
        if d.needs_ops:
            self.event(conv, "HANDED_TO_OPS", {"reason": d.needs_ops}, actor="agent")
        if d.close_reason:
            self.event(conv, "CLOSED", {"reason": d.close_reason}, actor="agent")
        texts = self._send(conv, d.replies)
        if d.action:
            texts += await self._run_action(conv, d.action)
        return texts

    async def _run_action(self, conv: dict, action: dict, *, by: str = "agent", notify: bool = True) -> list[str]:
        kind = action["type"]
        payload = {k: v for k, v in action.items() if k not in ("type",) and not k.startswith("unserviceable")
                   and k not in ("landmark_asked", "rejected_pincode")}
        if kind == "address":
            payload["city"] = payload.get("city") or conv.get("city") or ""
            payload["landmark"] = payload.get("landmark") or ""
        if kind == "reattempt":
            payload["note"] = "NDR rescue: confirmed by customer on chat" if by == "agent" else f"NDR desk ({by})"
        out = await self.ledger.execute(conv, LEDGER_ACTION[kind], payload)
        conv = self.get(conv["id"])
        if kind == "opt_out":
            self._record_optout(conv)
            return []
        if out.status == "succeeded":
            d = self.agent.on_write_success(conv, {"type": kind, **payload}, out.response or {})
            outcome = {**payload}
            if kind == "prepaid":
                outcome["payment_link"] = (out.response or {}).get("payment_link")
            vals = {"outcome_type": kind, "outcome_json": outcome, "resolved_at": self.now(), "needs_ops": 0,
                    "ops_reason": None}
            if kind == "prepaid":
                vals["payment_mode"] = (out.response or {}).get("payment_mode") or "PREPAID_PENDING"
            self._save(conv, **vals)
            self.event(conv, "RESOLVED", {"outcome": kind, "by": by}, actor=by)
            if not notify:
                d.replies = []
            return await self._apply(conv, d)
        if out.status == "rejected":
            d = self.agent.on_write_rejected(conv, {"type": kind, **payload}, out.code, out.message)
            if by != "agent":
                raise Conflict(f"TMS rejected: {out.code} {out.message}")
            return await self._apply(conv, d)
        # retrying in the background
        self._save(conv, status="pending_write")
        if by != "agent":
            return []
        return self._send(conv, [Reply("writeback_pending")])

    def _record_optout(self, conv: dict) -> None:
        self._save(conv, opted_out=1, status="opted_out", state="done")
        if conv.get("phone_hash"):
            self.db.insert_ignore("optouts", {"tenant": conv["tenant"], "phone_hash": conv["phone_hash"],
                                              "brand": conv.get("brand") or "", "awb": conv["awb"], "at": self.now()})
        self.event(conv, "OPTED_OUT", {}, actor="customer")

    async def _check_pincode(self, conv: dict, pin: str) -> dict | None:
        hit = self._pincode_cache.get(pin)
        if hit and self.now() - hit[0] < 86400:
            info = hit[1]
        else:
            try:
                info = await self.tms(conv["tms_key"]).check_pincode(pin)
            except TmsError as e:
                self.event(conv, "PINCODE_CHECK_FAILED", {"pincode": pin, "error": str(e)})
                return None  # unknown; the address write itself will still be validated by the TMS
            self._pincode_cache[pin] = (self.now(), info)
        self.event(conv, "PINCODE_CHECKED", {"pincode": pin, "valid": info.get("valid"), "serviceable": info.get("serviceable")})
        return info

    # ------------------------------------------------------------------ ops console actions

    async def takeover(self, conv_id: str, agent_name: str) -> dict:
        async with self.lock(conv_id):
            conv = self.get(conv_id)
            if conv.get("opted_out"):
                raise Conflict("customer opted out; no messages may be sent")
            self._save(conv, takeover=1, takeover_by=agent_name)
            self.event(conv, "TAKEOVER", {"by": agent_name}, actor="ops")
            self._send(conv, [Reply("human_joined")], sender="system")
            return conv

    async def release(self, conv_id: str, agent_name: str) -> dict:
        async with self.lock(conv_id):
            conv = self.get(conv_id)
            self._save(conv, takeover=0, takeover_by=None)
            self.event(conv, "RELEASED_TO_BOT", {"by": agent_name}, actor="ops")
            return conv

    async def ops_message(self, conv_id: str, agent_name: str, text: str) -> dict:
        async with self.lock(conv_id):
            conv = self.get(conv_id)
            if conv.get("opted_out") or conv["status"] in ("opted_out", "suppressed"):
                raise Conflict("customer opted out; no messages may be sent")
            bad = promise_violations(text)
            if bad:
                self.event(conv, "MESSAGE_BLOCKED", {"by": agent_name, "terms": bad}, actor="ops")
                raise Conflict("message blocked: it promises a refund/discount/freebie, which brands do not allow")
            if not conv.get("takeover"):
                self._save(conv, takeover=1, takeover_by=agent_name)
                self.event(conv, "TAKEOVER", {"by": agent_name, "implicit": True}, actor="ops")
            self._store_out(conv, text, f"ops:{agent_name}", None)
            return conv

    async def ops_action(self, conv_id: str, agent_name: str, action: dict, notify: bool = True) -> dict:
        kind = action.get("type")
        if kind not in ("reattempt", "address", "prepaid", "rto"):
            raise ValueError("type must be reattempt | address | prepaid | rto")
        async with self.lock(conv_id):
            conv = self.get(conv_id)
            if kind == "reattempt":
                try:
                    d = datetime.strptime(action.get("date") or "", "%Y-%m-%d").date()
                except ValueError:
                    raise ValueError("date must be YYYY-MM-DD")
                chk = dates.check(d, action.get("slot"), self.ist_clock)
                if action.get("slot") not in dates.SLOTS:
                    raise ValueError("slot must be morning | afternoon | evening")
                if not chk.ok:
                    raise ValueError(f"date not allowed: {chk.problem}")
                action = {"type": "reattempt", "date": d.isoformat(), "slot": action["slot"]}
            elif kind == "address":
                if not valid_pincode_format(action.get("pincode")):
                    raise ValueError("pincode must be 6 digits")
                info = await self._check_pincode(conv, action["pincode"])
                if info is not None and not info.get("serviceable", True):
                    raise ValueError("pincode not serviceable")
                if not action.get("line1"):
                    raise ValueError("line1 required")
                action = {"type": "address", "line1": action["line1"], "landmark": action.get("landmark") or "",
                          "pincode": action["pincode"], "city": action.get("city") or conv.get("city") or ""}
            elif kind == "rto":
                action = {"type": "rto", "reason": action.get("reason") or "confirmed by NDR desk"}
            else:
                action = {"type": "prepaid"}
            self.event(conv, "OPS_ACTION", {"by": agent_name, "action": action}, actor="ops")
            await self._run_action(conv, action, by=agent_name, notify=notify and not conv.get("opted_out"))
            return self.get(conv_id)

    async def ops_close(self, conv_id: str, agent_name: str, reason: str) -> dict:
        async with self.lock(conv_id):
            conv = self.get(conv_id)
            self._save(conv, status="closed", state="done", close_reason=reason or "closed by ops", needs_ops=0,
                       takeover=0)
            self.event(conv, "CLOSED", {"reason": reason, "by": agent_name}, actor="ops")
            return conv

    # ------------------------------------------------------------------ background work

    async def _retry_parked(self, conv: dict, w: dict, *, background: bool, deadline_s: float | None = None) -> list[str]:
        """Retry a parked write-back (same idempotency key) and tell the customer if it settled."""
        out = await self.ledger.attempt(w, conv["tms_key"], background=background, deadline_s=deadline_s)
        conv = self.get(conv["id"])
        if w["action"] == "opt_out" or conv["status"] != "pending_write":
            return []
        if out.status == "succeeded":
            payload = w.get("payload_json") or {}
            d = self.agent.on_write_success(conv, {"type": w["action"], **payload}, out.response or {})
            outcome = {**payload}
            if w["action"] == "prepaid":
                outcome["payment_link"] = (out.response or {}).get("payment_link")
            self._save(conv, outcome_type=w["action"], outcome_json=outcome, resolved_at=self.now())
            self.event(conv, "RESOLVED", {"outcome": w["action"], "by": "background_retry" if background else "retry_on_reply"})
            return await self._apply(conv, d)
        if out.status in ("failed", "rejected"):
            self._save(conv, status="escalated", needs_ops=1, ops_reason=f"tms_write_{out.status}")
            self.event(conv, "HANDED_TO_OPS", {"reason": f"TMS write {out.status}"})
            return self._send(conv, [Reply("writeback_failed")])
        return []

    async def tick(self, *, retries: bool = True, max_retries: int = 20, retry_deadline_s: float | None = None) -> dict:
        """Reminders, hand-offs, queued openers and parked write retries.

        Called by the in-process scheduler loop, by /api/cron/tick, and (throttled, with a small
        retry budget) inline on incoming requests when running serverless.
        """
        counts = {"openers": 0, "reminders": 0, "handoffs": 0, "retries": 0}
        now = self.now()
        quiet = self._is_quiet()
        if not quiet:
            for conv in self.db.query("SELECT * FROM conversations WHERE status='queued' LIMIT 50"):
                async with self.lock(conv["id"]):
                    conv = self.get(conv["id"])
                    if conv["status"] == "queued":
                        self._save(conv, status="active")
                        self._open(conv)
                        counts["openers"] += 1

        rows = self.db.query("SELECT * FROM conversations WHERE status IN ('active') AND takeover = 0 AND opted_out = 0 "
                             "AND state != 'done' AND last_agent_at IS NOT NULL")
        for conv in rows:
            waiting_on_customer = not conv.get("last_customer_at") or conv["last_customer_at"] < conv["last_agent_at"]
            if not waiting_on_customer:
                continue
            rem_after = self.s.eval_reminder_after_s if conv["is_eval"] else self.s.reminder_after_s
            hand_after = self.s.eval_handoff_after_reminder_s if conv["is_eval"] else self.s.handoff_after_reminder_s
            idle = now - conv["last_agent_at"]
            if conv["reminders_sent"] == 0 and idle >= rem_after:
                if quiet and not conv["is_eval"]:
                    continue
                async with self.lock(conv["id"]):
                    conv = self.get(conv["id"])
                    if conv["reminders_sent"] or conv["status"] != "active" or conv.get("takeover"):
                        continue
                    brand = self.brands.get(conv.get("brand"))
                    q = self.agent.render_question_text(conv, brand)
                    self._save(conv, reminders_sent=1)
                    self._send(conv, [Reply("reminder", {"question": q})])
                    self.event(conv, "REMINDER_SENT", {}, actor="agent")
                    counts["reminders"] += 1
            elif conv["reminders_sent"] >= 1 and idle >= hand_after:
                async with self.lock(conv["id"]):
                    conv = self.get(conv["id"])
                    if conv["status"] != "active":
                        continue
                    self._save(conv, status="escalated", needs_ops=1, ops_reason="no_reply")
                    self.event(conv, "HANDED_TO_OPS", {"reason": "no reply after one reminder"}, actor="agent")
                    counts["handoffs"] += 1

        if retries:
            for w in self.ledger.due_retries(limit=max_retries):
                conv = self.db.one("SELECT * FROM conversations WHERE id=?", (w["conversation_id"],))
                if not conv:
                    continue
                async with self.lock(conv["id"]):
                    w = self.db.one("SELECT * FROM writes WHERE id=?", (w["id"],))
                    if not w or w["status"] != "retrying":
                        continue  # another instance finished it meanwhile
                    await self._retry_parked(self.get(conv["id"]), w, background=True, deadline_s=retry_deadline_s)
                    counts["retries"] += 1
        return counts


def _parse_ts(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
