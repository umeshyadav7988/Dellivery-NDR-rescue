"""Claude as a structured-extraction layer (optional).

Only used for messages the deterministic parser can't handle confidently (LLM_MODE=fallback)
or for every message (LLM_MODE=primary). Claude never writes to the customer; it returns
a JSON object that our state machine validates and acts on.

Privacy: the request carries pseudonymised text only. Digits (house numbers, pincodes,
phone numbers), e-mails and the customer's name are replaced with placeholders before
the call and restored locally afterwards. The masked prompt is what we store in the
audit table, so ops can show Legal exactly what left the building.
"""
from __future__ import annotations

import json
import logging
import time

from app.config import settings as default_settings
from app.conversation import dates
from app.nlu.rules import Parse
from app.safety.pii import Pseudonymizer

log = logging.getLogger("llm")

SYSTEM_PROMPT = """You read one WhatsApp message from an Indian e-commerce customer whose cash-on-delivery parcel could not be delivered, and you extract what they want as JSON.

Customers write in English, Hindi (Devanagari), Hinglish (Hindi in Roman script) or Tamil, often mixed, often informal, sometimes angry.
Personal data has been replaced with placeholders such as <N3> (a number), <PHONE1>, <NAME1>. Copy placeholders exactly as they appear when a field needs them; never invent digits.

Intents:
- reschedule: gives a delivery day and/or time window. "kal", "कल", "நாளை", "tomorrow" = day_offset 1; "parso", "परसों", "நாளை மறுநாள்", "day after tomorrow" = 2; "aaj"/"today" = 0. Weekday names go in weekday. A calendar day number goes in day_of_month.
- wants_delivery: wants the parcel but gave no day or time.
- address: gives or corrects the address, landmark or pincode. line1 = house/flat number plus street/area, without the landmark and without the pincode. landmark = the place named after "near", "ke paas", "के पास", "அருகில்", or "landmark", without those words. pincode = the pincode as typed, even if it has the wrong number of digits.
- prepaid: wants to pay online / UPI / payment link instead of cash.
- refuse: does not want the parcel, says they never ordered it, or asks to cancel/return it.
- no_promise: asks for a discount, refund, cashback, free delivery or any price change in exchange for accepting.
- opt_out: asks us to stop messaging them (STOP, unsubscribe, don't message me).
- abusive: insults or angry "stop bothering me" with nothing actionable.
- affirm / deny: a yes or no answer to our last question.
- question: asks who we are or what this is about.
- off_topic: anything unrelated to this delivery (cricket, product recommendations, ...).
- unclear: none of the above.
If a message both insults and gives actionable details (a day, an address, a refusal), use the actionable intent.

Slots: morning (9am-12pm), afternoon (12-4pm), evening (4-8pm). "subah"/"सुबह"/"காலை" = morning, "dopahar"/"दोपहर"/"மதியம்" = afternoon, "shaam"/"शाम"/"மாலை"/night = evening.
language: the language the customer wrote in: en, hi (Devanagari Hindi), hinglish (Roman-script Hindi), ta (Tamil), or other."""

_NULLABLE_STR = {"anyOf": [{"type": "string"}, {"type": "null"}]}
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["reschedule", "wants_delivery", "address", "prepaid", "refuse", "no_promise",
                                               "opt_out", "abusive", "affirm", "deny", "question", "off_topic", "unclear"]},
        "language": {"type": "string", "enum": ["en", "hi", "hinglish", "ta", "other"]},
        "day_offset": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "weekday": {"anyOf": [{"type": "string", "enum": ["monday", "tuesday", "wednesday", "thursday", "friday",
                                                          "saturday", "sunday"]}, {"type": "null"}]},
        "day_of_month": _NULLABLE_STR,
        "slot": {"anyOf": [{"type": "string", "enum": ["morning", "afternoon", "evening"]}, {"type": "null"}]},
        "line1": _NULLABLE_STR,
        "landmark": _NULLABLE_STR,
        "pincode": _NULLABLE_STR,
        "refusal_reason": {"anyOf": [{"type": "string", "enum": ["not_ordered", "no_longer_wanted"]}, {"type": "null"}]},
        "abusive": {"type": "boolean"},
    },
    "required": ["intent", "language", "day_offset", "weekday", "day_of_month", "slot", "line1", "landmark", "pincode",
                 "refusal_reason", "abusive"],
    "additionalProperties": False,
}

# Models that accept the server-side refusal fallback (see Anthropic docs: fallbacks "default").
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


class LlmNlu:
    def __init__(self, settings=default_settings, db=None, client=None):
        self.s = settings
        self.db = db
        self._client = client

    @property
    def available(self) -> bool:
        return self._client is not None or self.s.llm_available

    def _get_client(self):
        if self._client is None:
            import anthropic  # imported lazily: the service runs fine without it configured
            self._client = anthropic.AsyncAnthropic(timeout=self.s.llm_timeout_s, max_retries=2)
        return self._client

    async def parse(self, text: str, *, state: str, reason_code: str | None, last_bot_message: str | None,
                    customer_name: str | None, conversation_id: str | None = None,
                    clock=dates.system_clock) -> Parse | None:
        if not self.available:
            return None
        names = [customer_name] + (customer_name.split() if customer_name else []) if customer_name else []
        ps = Pseudonymizer(names=[n for n in names if n])
        today = dates.ist_today(clock)
        user = (
            f"Delivery failure reason: {reason_code or 'unknown'}\n"
            f"What the agent is waiting for: {state}\n"
            f"Today is {today.strftime('%A')}.\n"
            f"Agent's last message: {ps.mask(last_bot_message or '')}\n"
            f"Customer's message: {ps.mask(text)}"
        )
        started = time.time()
        usage_in = usage_out = 0
        raw_out = None
        err = None
        try:
            resp = await self._call(user)
            usage_in = getattr(resp.usage, "input_tokens", 0) or 0
            usage_out = getattr(resp.usage, "output_tokens", 0) or 0
            if resp.stop_reason == "refusal":
                raise RuntimeError("model refused")
            raw_out = next((b.text for b in resp.content if getattr(b, "type", None) == "text"), None)
            data = json.loads(raw_out or "{}")
            parsed = self._to_parse(data, ps, text, clock)
        except Exception as e:  # any failure -> caller falls back to rules / clarification
            err = f"{type(e).__name__}: {e}"[:300]
            log.warning("llm parse failed: %s", err)
            parsed = None
        cost = (usage_in * self.s.llm_price_in_per_mtok + usage_out * self.s.llm_price_out_per_mtok) / 1e6
        if self.db is not None:
            self.db.insert("llm_calls", {
                "conversation_id": conversation_id, "at": started, "model": self.s.llm_model,
                "input_tokens": usage_in, "output_tokens": usage_out, "cost_usd": cost,
                "masked_input": user, "output_json": raw_out, "ok": parsed is not None, "error": err,
            })
        return parsed

    async def _call(self, user: str):
        client = self._get_client()
        kwargs = dict(
            model=self.s.llm_model,
            max_tokens=2048,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
        )
        if self.s.llm_model in _FALLBACK_MODELS:
            import anthropic
            try:
                return await client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            except anthropic.BadRequestError as e:
                log.info("fallbacks not accepted (%s); retrying without", getattr(e, "message", e))
        return await client.messages.create(**kwargs)

    def _to_parse(self, d: dict, ps: Pseudonymizer, original: str, clock) -> Parse:
        p = Parse(source="llm", confident=True)
        p.intent = d.get("intent") or "unclear"
        lang = d.get("language")
        p.lang = lang if lang in ("en", "hi", "hinglish", "ta") else None
        p.abusive = bool(d.get("abusive"))
        p.slot = d.get("slot")
        if d.get("day_of_month"):
            dom = ps.unmask(str(d["day_of_month"])) or ""
            if dom.strip().isdigit():
                p.date = dates.day_of_month(int(dom), clock)
        if p.date is None and d.get("weekday") in _WEEKDAYS:
            p.date = dates.next_weekday(_WEEKDAYS.index(d["weekday"]), clock)
        if p.date is None and isinstance(d.get("day_offset"), int) and 0 <= d["day_offset"] <= 14:
            p.day_offset = d["day_offset"]
        p.refusal_reason = d.get("refusal_reason")
        # Addresses: restore placeholders, then refuse anything not actually present in the message
        # (guards against the model inventing a house number or pincode).
        for f in ("line1", "landmark", "pincode"):
            v = ps.unmask(d.get(f)) if d.get(f) else None
            if v and not _grounded(v, original):
                p.notes.append(f"dropped ungrounded {f}")
                v = None
            setattr(p, f, v.strip() if v else None)
        if p.pincode:
            p.pincode = "".join(ch for ch in p.pincode if ch.isdigit()) or None
        if p.intent == "unclear":
            p.confident = False
        return p


def _grounded(value: str, original: str) -> bool:
    """Every digit run and most words of ``value`` must appear in the customer's message."""
    import re
    orig = original.lower()
    for num in re.findall(r"\d+", value):
        if num not in orig:
            return False
    words = [w for w in re.findall(r"[^\W\d_]+", value.lower()) if len(w) > 2]
    if not words:
        return True
    hits = sum(1 for w in words if w in orig)
    return hits / len(words) >= 0.6
