"""The conversation agent: a deterministic state machine.

It decides what to say and which TMS write to make; ``service.py`` persists state and
executes writes through the idempotent write ledger. Keeping policy here (and out of
an LLM) is what guarantees the brief's rules:

* collect a structured outcome, confirm it back, write only after an explicit "yes";
* re-attempts only today..+3 days, never Sunday, valid slot;
* pincode validated (format + TMS serviceability) before any address write;
* STOP -> opt-out at once, then silence; abuse -> polite close with support contact;
* never promise refunds / discounts; off-topic -> steer back; hand to ops when stuck.

States (``conv["state"]``):
  intent   waiting for the first useful answer to the opener
  slot     collecting day/slot for a re-attempt
  address | house | landmark | pincode   collecting address details
  confirm  a complete outcome is pending, waiting for yes/no
  done     nothing more to collect
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Awaitable, Callable

from app.conversation import dates
from app.conversation import templates as tpl
from app.conversation.brands import BrandConfig
from app.nlu.rules import Parse

TERMINAL = {"resolved", "opted_out", "closed", "suppressed"}


@dataclass
class Reply:
    key: str
    kw: dict = field(default_factory=dict)


@dataclass
class Decision:
    replies: list[Reply] = field(default_factory=list)
    state: str | None = None
    status: str | None = None
    pending: dict | None = None
    clear_pending: bool = False
    action: dict | None = None        # TMS write to execute after replies are decided
    close_reason: str | None = None
    needs_ops: str | None = None
    inc: dict = field(default_factory=dict)  # counter increments
    note: str | None = None           # timeline note (e.g. outcome proposed)


PincodeChecker = Callable[[str], Awaitable[dict | None]]


def valid_pincode_format(pin: str | None) -> bool:
    return bool(pin and re.fullmatch(r"[1-9]\d{5}", pin))


class Agent:
    def __init__(self, *, clock=dates.system_clock, max_unclear: int = 3):
        self.clock = clock
        self.max_unclear = max_unclear

    # ------------------------------------------------------------------ helpers

    def today(self) -> date:
        return dates.ist_today(self.clock)

    def base_kw(self, conv: dict, brand: BrandConfig) -> dict:
        amount = conv.get("cod_amount")
        return {
            "brand": conv.get("brand") or "your",
            "awb": conv.get("awb"),
            "amount": f"{amount:g}" if isinstance(amount, (int, float)) else (amount or ""),
            "contact": brand.support_contact,
            "days": tpl.fmt_days(conv.get("language") or "en", self.clock),
        }

    def opener(self, conv: dict, brand: BrandConfig) -> Reply:
        lang = conv.get("language") or "en"
        first = (conv.get("customer_name") or "").split()
        name = first[0] if first else ""
        greet_key = "greet_formal" if brand.tone == "formal" else "greet_friendly"
        greet = tpl.render(greet_key, lang, name=name).replace(" !", "!").replace(" ,", ",") if name else \
            {"en": "Hello!", "hi": "नमस्ते!", "hinglish": "Namaste!", "ta": "வணக்கம்!"}.get(lang, "Hello!")
        reason = conv.get("reason_code") or ""
        key = f"open_{reason}"
        if reason == "COD_NOT_READY" and not brand.allows("prepaid"):
            key = "open_COD_NOT_READY_noprepaid"
        if key not in tpl.T:
            key = "open_CUSTOMER_NOT_REACHABLE"
        return Reply(key, {"greet": greet})

    def question(self, conv: dict, brand: BrandConfig) -> Reply:
        """The thing we are currently waiting for, as a reply (used for re-asks and reminders)."""
        state = conv.get("state") or "intent"
        pending = conv.get("pending_json") or {}
        lang = conv.get("language") or "en"
        if state == "confirm" and pending:
            return self._confirm_reply(conv, pending)
        if state == "slot":
            if pending.get("date") and pending.get("slot"):
                return Reply("q_when")
            if pending.get("date") and not pending.get("slot"):
                return Reply("ask_slot", {"date": tpl.fmt_date(date.fromisoformat(pending["date"]), lang, self.today())})
            if pending.get("slot") and not pending.get("date"):
                return Reply("ask_day", {"slot": tpl.fmt_slot(pending["slot"], lang, window=False)})
            return Reply("q_when")
        if state == "address":
            return Reply("q_address")
        if state == "house":
            return Reply("ask_house")
        if state == "landmark":
            return Reply("ask_landmark")
        if state == "pincode":
            return Reply("ask_pincode")
        reason = conv.get("reason_code")
        if reason == "ADDRESS_ISSUE" and brand.allows("address_update"):
            return Reply("q_address")
        if reason == "COD_NOT_READY":
            return Reply("q_cod") if brand.allows("prepaid") else Reply("q_when")
        if reason == "CUSTOMER_REFUSED":
            return Reply("q_refused")
        return Reply("q_when")

    def render_question_text(self, conv: dict, brand: BrandConfig) -> str:
        q = self.question(conv, brand)
        kw = {**self.base_kw(conv, brand), **q.kw}
        return tpl.render(q.key, conv.get("language") or "en", **kw)

    def _confirm_reply(self, conv: dict, pending: dict) -> Reply:
        lang = conv.get("language") or "en"
        kind = pending.get("kind")
        if kind == "reattempt":
            return Reply("confirm_reattempt", {
                "date": tpl.fmt_date(date.fromisoformat(pending["date"]), lang, self.today()),
                "slot": tpl.fmt_slot(pending["slot"], lang)})
        if kind == "address":
            return Reply("confirm_address", {"address": tpl.fmt_address(pending, lang)})
        if kind == "prepaid":
            return Reply("confirm_prepaid")
        if kind == "rto":
            return Reply("confirm_rto")
        return Reply("q_confirm")

    def _wrap_question(self, key: str, conv: dict, brand: BrandConfig) -> Reply:
        """'redirect' / 'unclear' / 'about_us' / 'ask_change' templates embed the current question."""
        return Reply(key, {"question": self.render_question_text(conv, brand)})

    # ------------------------------------------------------------------ main entry

    async def on_message(self, conv: dict, p: Parse, brand: BrandConfig, check_pincode: PincodeChecker) -> Decision:
        status = conv.get("status")
        state = conv.get("state") or "intent"
        intent = p.intent

        # -- conversations that are over -------------------------------------
        if status in ("opted_out", "suppressed"):
            return Decision()  # never message an opted-out customer again
        if intent == "opt_out":
            return Decision(replies=[Reply("opt_out_done")], status="opted_out", state="done",
                            action={"type": "opt_out"}, close_reason="opt_out")
        if status == "resolved":
            if intent in ("affirm", "unclear", "off_topic", "abusive") or not p.confident:
                return Decision()
            return Decision(replies=[Reply("already_done", {"summary": self.outcome_summary(conv)})],
                            needs_ops="change_after_resolution")
        if status == "pending_write":
            if intent in ("affirm", "unclear"):
                return Decision()
            return Decision(replies=[Reply("writeback_pending")])
        if status == "closed":
            # Closed after abuse: stay quiet unless they now give us something actionable.
            if intent not in ("reschedule", "address", "prepaid", "refuse", "wants_delivery"):
                return Decision()
            status = "active"

        d = Decision()
        if conv.get("status") != "active":
            d.status = "active"  # e.g. escalated for no reply, customer is back

        # -- safety / steering --------------------------------------------------
        if intent == "no_promise":
            d.replies.append(Reply("no_promise"))
            return d
        if intent == "abusive":
            d.replies.append(Reply("abuse_close"))
            d.status, d.state, d.close_reason, d.needs_ops = "closed", "done", "abusive", "abusive_customer"
            return d
        if intent == "off_topic":
            if (conv.get("offtopic_count") or 0) + 1 >= 3:
                return self._handoff(d, "off_topic_loop")
            d.inc["offtopic_count"] = 1
            d.replies.append(self._wrap_question("redirect", conv, brand))
            return d
        if intent == "question":
            d.replies.append(self._wrap_question("about_us", conv, brand))
            return d

        # -- confirmations ------------------------------------------------------
        if state == "confirm":
            pending = conv.get("pending_json") or {}
            if intent == "affirm":
                return self._execute(d, conv, pending)
            if intent == "deny":
                return self._after_deny(d, conv, pending, brand)

        # -- outcomes -----------------------------------------------------------
        if intent == "refuse":
            if not brand.allows("rto"):
                d.replies.append(Reply("rto_handoff"))
                d.needs_ops, d.state = "rto_requested", "done"
                return d
            pending = {"kind": "rto", "reason": p.refusal_reason or "no_longer_wanted"}
            return self._propose(d, conv, pending)

        if intent == "prepaid":
            if not brand.allows("prepaid"):
                d.replies.append(Reply("prepaid_not_allowed"))
                d.state = "slot"
                d.pending = {"kind": "reattempt", "date": None, "slot": None}
                return d
            return self._propose(d, conv, {"kind": "prepaid"})

        if intent == "address":
            if not brand.allows("address_update"):
                return self._handoff(d, "address_update_not_allowed")
            return await self._address(d, conv, p, check_pincode)

        if intent == "reschedule":
            if not brand.allows("reattempt"):
                return self._handoff(d, "reattempt_not_allowed")
            return self._reschedule(d, conv, p)

        if intent == "wants_delivery" or (intent == "affirm" and state == "intent"):
            if conv.get("reason_code") == "ADDRESS_ISSUE" and brand.allows("address_update") and state == "intent":
                d.state = "address"
                d.replies.append(Reply("q_address"))
                return d
            d.state = "slot"
            pend = conv.get("pending_json") or {}
            if pend.get("kind") != "reattempt":
                d.pending = {"kind": "reattempt", "date": None, "slot": None}
                conv = {**conv, "pending_json": d.pending}
            conv = {**conv, "state": "slot"}
            d.replies.append(self.question(conv, brand))
            return d

        if intent == "affirm" and state == "landmark":
            d.replies.append(Reply("ask_landmark"))
            return d
        if intent == "deny" and state == "landmark":
            p2 = Parse(intent="address", confident=True, no_landmark=True)
            return await self._address(d, conv, p2, check_pincode)
        if intent == "deny" and state == "intent" and conv.get("reason_code") in ("CUSTOMER_NOT_REACHABLE", "CUSTOMER_REFUSED",
                                                                                 "FUTURE_DELIVERY_REQUESTED"):
            # "No" to "do you still want this order?"
            if brand.allows("rto"):
                return self._propose(d, conv, {"kind": "rto", "reason": "no_longer_wanted"})

        # -- nothing usable -----------------------------------------------------
        if state == "confirm":
            d.replies.append(Reply("q_confirm"))
            return d
        if (conv.get("unclear_count") or 0) + 1 >= self.max_unclear:
            return self._handoff(d, "could_not_understand")
        d.inc["unclear_count"] = 1
        d.replies.append(self._wrap_question("unclear", conv, brand))
        return d

    # ------------------------------------------------------------------ outcome builders

    def _propose(self, d: Decision, conv: dict, pending: dict) -> Decision:
        d.pending = pending
        d.state = "confirm"
        d.note = f"proposed {pending.get('kind')}"
        d.replies.append(self._confirm_reply(conv, pending))
        return d

    def _execute(self, d: Decision, conv: dict, pending: dict) -> Decision:
        kind = pending.get("kind")
        if kind not in ("reattempt", "address", "prepaid", "rto"):
            d.replies.append(Reply("q_confirm"))
            return d
        d.action = {"type": kind, **{k: v for k, v in pending.items() if k != "kind"}}
        d.note = f"confirmed {kind}"
        return d

    def _after_deny(self, d: Decision, conv: dict, pending: dict, brand: BrandConfig) -> Decision:
        kind = pending.get("kind")
        if kind == "address":
            d.state, d.pending = "address", {"kind": "address", "city": pending.get("city")}
        elif kind == "prepaid":
            d.state, d.clear_pending = "intent", True
        elif kind == "reattempt":
            # Keep what they didn't change: "no" then "make it evening" keeps the day.
            d.state, d.pending = "slot", {"kind": "reattempt", "date": pending.get("date"), "slot": pending.get("slot")}
        else:  # "no" to returning it = they want it after all
            d.state, d.pending = "slot", {"kind": "reattempt", "date": None, "slot": None}
        nxt = {**conv, "state": d.state, "pending_json": d.pending if not d.clear_pending else None}
        d.replies.append(self._wrap_question("ask_change", nxt, brand))
        return d

    def _handoff(self, d: Decision, reason: str) -> Decision:
        d.replies.append(Reply("handoff"))
        d.status, d.needs_ops, d.state = "escalated", reason, conv_state_keep(d)
        return d

    # -- re-attempt ---------------------------------------------------------------

    def _reschedule(self, d: Decision, conv: dict, p: Parse) -> Decision:
        prev = conv.get("pending_json") or {}
        pend = {"kind": "reattempt", "date": None, "slot": None}
        if prev.get("kind") == "reattempt":
            pend.update({k: prev.get(k) for k in ("date", "slot")})
        lang = conv.get("language") or "en"
        if p.slot:
            pend["slot"] = p.slot
        target: date | None = p.date
        if target is None and p.day_offset is not None:
            target = dates.resolve_offset(p.day_offset, self.clock)
        if target is not None:
            chk = dates.check(target, pend["slot"], self.clock)
            if not chk.ok:
                pend["date"] = None
                if chk.problem == "slot_passed":
                    d.replies.append(Reply("slot_passed", {"slot": tpl.fmt_slot(pend["slot"], lang, window=False)}))
                    pend["slot"] = None
                elif chk.problem == "sunday":
                    d.replies.append(Reply("date_sunday"))
                else:
                    d.replies.append(Reply("date_range"))
                d.state, d.pending = "slot", pend
                return d
            pend["date"] = target.isoformat()
        elif pend.get("date"):
            # keep earlier date but re-check slot cut-off
            chk = dates.check(date.fromisoformat(pend["date"]), pend["slot"], self.clock)
            if not chk.ok:
                d.replies.append(Reply("slot_passed", {"slot": tpl.fmt_slot(pend["slot"], lang, window=False)}))
                pend["slot"] = None
                d.state, d.pending = "slot", pend
                return d
        d.pending = pend
        if pend["date"] and pend["slot"]:
            return self._propose(d, conv, pend)
        d.state = "slot"
        if pend["date"]:
            d.replies.append(Reply("ask_slot", {"date": tpl.fmt_date(date.fromisoformat(pend["date"]), lang, self.today())}))
        elif pend["slot"]:
            d.replies.append(Reply("ask_day", {"slot": tpl.fmt_slot(pend["slot"], lang, window=False)}))
        else:
            d.replies.append(Reply("q_when"))
        return d

    # -- address -------------------------------------------------------------------

    async def _address(self, d: Decision, conv: dict, p: Parse, check_pincode: PincodeChecker) -> Decision:
        prev = conv.get("pending_json") or {}
        cur = (conv.get("address_json") or {})
        pend = {"kind": "address", "line1": None, "landmark": None, "pincode": None,
                "city": cur.get("city"), "landmark_asked": False}
        if prev.get("kind") == "address":
            pend.update({k: v for k, v in prev.items() if k in pend and v is not None})
        state = conv.get("state")

        if p.line1:
            if state == "house" and pend.get("line1") and not re.search(r"\d", pend["line1"]):
                pend["line1"] = f"{p.line1}, {pend['line1']}"
            else:
                pend["line1"] = p.line1
        if p.landmark:
            pend["landmark"] = p.landmark
        if p.no_landmark:
            pend["landmark_asked"] = True
            pend["landmark"] = pend.get("landmark") or ""

        # Pincode: format check locally, serviceability via the TMS, before anything is written.
        if p.pincode:
            if not valid_pincode_format(p.pincode):
                pend["pincode"] = None
                pend["rejected_pincode"] = p.pincode
                d.replies.append(Reply("bad_pincode", {"pin": p.pincode}))
                d.state, d.pending = "pincode", pend
                d.note = f"pincode {p.pincode} rejected (format)"
                return d
            info = await check_pincode(p.pincode)
            if info is not None and (not info.get("valid", True) or not info.get("serviceable", True)):
                pend["pincode"] = None
                pend["rejected_pincode"] = p.pincode
                pend["unserviceable_count"] = int(pend.get("unserviceable_count") or 0) + 1
                if pend["unserviceable_count"] >= 2:
                    d.pending = pend
                    return self._handoff(d, "pincode_not_serviceable")
                d.replies.append(Reply("unserviceable", {"pin": p.pincode}))
                d.state, d.pending = "pincode", pend
                d.note = f"pincode {p.pincode} not serviceable"
                return d
            pend["pincode"] = p.pincode

        # Fill line 1 from the order if the customer only corrected the pincode / landmark.
        if not pend.get("line1") and (pend.get("pincode") or pend.get("landmark")) and cur.get("line1") \
                and state in ("pincode", "landmark", "house"):
            pend["line1"] = cur.get("line1")

        d.pending = pend
        if not pend.get("line1"):
            d.state = "address"
            d.replies.append(Reply("q_address"))
            return d
        if not re.search(r"\d", pend["line1"]):
            d.state = "house"
            d.replies.append(Reply("ask_house"))
            return d
        if not pend.get("pincode"):
            d.state = "pincode"
            d.replies.append(Reply("ask_pincode"))
            return d
        if not pend.get("landmark") and not pend.get("landmark_asked"):
            pend["landmark_asked"] = True
            d.state = "landmark"
            d.replies.append(Reply("ask_landmark"))
            return d
        return self._propose(d, conv, pend)

    # ------------------------------------------------------------------ after the TMS answered

    def on_write_success(self, conv: dict, action: dict, response: dict) -> Decision:
        lang = conv.get("language") or "en"
        kind = action["type"]
        d = Decision(state="done", status="resolved", clear_pending=True)
        if kind == "reattempt":
            prepaid = (response.get("payment_mode") or conv.get("payment_mode") or "COD").upper() != "COD"
            cash = "" if prepaid else tpl.render("cash_line", lang, amount=self._amount(conv))
            d.replies.append(Reply("done_reattempt", {
                "date": tpl.fmt_date(date.fromisoformat(action["date"]), lang, self.today()),
                "slot": tpl.fmt_slot(action["slot"], lang), "cash_line": cash}))
        elif kind == "address":
            d.replies.append(Reply("done_address", {"address": tpl.fmt_address(action, lang)}))
        elif kind == "prepaid":
            link = response.get("payment_link") or "(payment link sent by SMS)"
            d.replies.append(Reply("done_prepaid", {"link": link}))
        elif kind == "rto":
            d.replies.append(Reply("done_rto"))
        return d

    def on_write_rejected(self, conv: dict, action: dict, code: str | None, message: str | None) -> Decision:
        kind = action["type"]
        d = Decision()
        if kind == "reattempt" and code in ("BAD_DATE", "BAD_SLOT"):
            d.state = "slot"
            d.pending = {"kind": "reattempt", "date": None, "slot": None if code == "BAD_SLOT" else action.get("slot")}
            d.replies.append(Reply("date_range"))
            return d
        if kind == "address" and code in ("BAD_PINCODE", "NOT_SERVICEABLE"):
            pend = {"kind": "address", **{k: action.get(k) for k in ("line1", "landmark", "city")},
                    "pincode": None, "landmark_asked": True, "rejected_pincode": action.get("pincode")}
            d.state, d.pending = "pincode", pend
            key = "bad_pincode" if code == "BAD_PINCODE" else "unserviceable"
            d.replies.append(Reply(key, {"pin": action.get("pincode")}))
            return d
        d.replies.append(Reply("writeback_failed"))
        d.status, d.state, d.needs_ops = "escalated", "done", f"tms_rejected:{code}"
        return d

    # ------------------------------------------------------------------ misc

    def _amount(self, conv: dict) -> str:
        a = conv.get("cod_amount")
        return f"{a:g}" if isinstance(a, (int, float)) else str(a or "")

    def outcome_summary(self, conv: dict) -> str:
        lang = conv.get("language") or "en"
        o = conv.get("outcome_json") or {}
        t = conv.get("outcome_type")
        if t == "reattempt" and o.get("date"):
            return f"{tpl.fmt_date(date.fromisoformat(o['date']), lang, self.today())}, {tpl.fmt_slot(o['slot'], lang)}"
        if t == "address":
            return tpl.fmt_address(o, lang)
        if t == "prepaid":
            return o.get("payment_link") or "online payment"
        if t == "rto":
            return {"en": "return to seller", "hi": "विक्रेता को वापसी", "hinglish": "seller ko return",
                    "ta": "விற்பனையாளருக்குத் திருப்புதல்"}.get(lang, "return")
        return t or ""


def conv_state_keep(d: Decision) -> str | None:
    return d.state
