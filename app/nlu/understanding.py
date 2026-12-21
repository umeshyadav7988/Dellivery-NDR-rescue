"""Combines the deterministic parser with the (optional) LLM extractor."""
from __future__ import annotations

from app.config import settings as default_settings
from app.conversation import dates
from app.nlu import rules as nlu_rules
from app.nlu.llm import LlmNlu
from app.nlu.rules import Parse

# Intents the rules decide on their own, whatever the LLM says: legal / brand-safety critical.
RULES_OWN = {"opt_out", "no_promise"}


class Understanding:
    def __init__(self, settings=default_settings, llm: LlmNlu | None = None):
        self.s = settings
        self.llm = llm

    async def understand(self, text: str, *, state: str, reason_code: str | None, city: str | None,
                         last_bot_message: str | None = None, customer_name: str | None = None,
                         conversation_id: str | None = None, clock=dates.system_clock) -> Parse:
        rules = nlu_rules.parse(text, state=state, reason_code=reason_code, city=city, clock=clock)
        if rules.intent in RULES_OWN:
            return rules
        use_llm = self.llm is not None and self.llm.available and self.s.llm_mode != "off" and (
            self.s.llm_mode == "primary" or not rules.confident
        )
        if not use_llm:
            return rules
        lp = await self.llm.parse(text, state=state, reason_code=reason_code, last_bot_message=last_bot_message,
                                  customer_name=customer_name, conversation_id=conversation_id, clock=clock)
        if lp is None:
            return rules
        # Script-based detection is exact for Hindi/Tamil; trust the model only for Roman text.
        if rules.lang in ("hi", "ta") or lp.lang is None:
            lp.lang = rules.lang
        if lp.intent in RULES_OWN and rules.confident and rules.intent not in RULES_OWN:
            return rules
        return lp
