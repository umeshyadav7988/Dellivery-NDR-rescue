"""Outbound safety check: nobody (bot or desk agent) may promise refunds, discounts,
cashback or free delivery. Brands bill Dellivery for such promises (kick-off call).

Bot replies are templates that never contain these terms, so this mainly protects
human takeover messages and any future free-text generation.
"""
from __future__ import annotations

import re

PROMISE_PATTERNS = [
    r"\bdiscount", r"\brefund", r"\bcash ?back", r"\b\d+\s?%\s?(?:off|discount)", r"\bfree (?:delivery|shipping|gift)",
    r"\bcoupon", r"\bvoucher", r"\bcompensat", r"\bmoney back", r"\bwaive",
    r"\bpaise wapas", r"\bpaisa wapas", r"\bsasta kar",
    "छूट", "डिस्काउंट", "रिफंड", "कैशबैक", "मुफ्त डिलीवरी", "मुफ़्त डिलीवरी", "पैसे वापस",
    "தள்ளுபடி", "ரீஃபண்ட்", "கேஷ்பேக்", "இலவச டெலிவரி", "பணம் திருப்பி",
]
_RE = [re.compile(p, re.I) for p in PROMISE_PATTERNS]


def promise_violations(text: str) -> list[str]:
    return [p.pattern for p in _RE if p.search(text or "")]


def is_safe(text: str) -> bool:
    return not promise_violations(text)
