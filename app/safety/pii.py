"""PII masking.

Legal's rule (kick-off call): no customer phone numbers or addresses in third-party AI
logs. Two tools here:

* ``mask_for_log`` – one-way redaction for application logs.
* ``Pseudonymizer`` – reversible masking for LLM prompts. Every digit run, phone number,
  email and the customer's name is swapped for a placeholder token before text leaves
  our process. The LLM answers in placeholders and we put the real values back locally,
  so house numbers, pincodes and phone numbers never reach the model provider.
"""
from __future__ import annotations

import logging
import re

PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
DIGITS_RE = re.compile(r"\d+")
PINCODE_RE = re.compile(r"(?<!\d)\d{6}(?!\d)")


def mask_phone(phone: str | None) -> str:
    if not phone:
        return ""
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 4:
        return "****"
    return "******" + digits[-4:]


def mask_name(name: str | None) -> str:
    if not name:
        return ""
    parts = name.split()
    return " ".join(p[0] + "." for p in parts if p)


def mask_for_log(text: str | None) -> str:
    """Redact phones, emails and every digit run of 3+ digits (house numbers, pincodes)."""
    if not text:
        return ""
    text = PHONE_RE.sub("<PHONE>", text)
    text = EMAIL_RE.sub("<EMAIL>", text)
    # Standalone digit runs (house numbers, pincodes). Digits glued to letters are IDs
    # such as AWBs (DLVE69A100000) and stay readable for debugging.
    text = re.sub(r"(?<![A-Za-z\d])\d{3,}(?![A-Za-z\d])", lambda m: "#" * len(m.group()), text)
    return text


class Pseudonymizer:
    """Reversible placeholder masking for one LLM request."""

    def __init__(self, names: list[str] | None = None):
        self._fwd: dict[str, str] = {}
        self._rev: dict[str, str] = {}
        self._n = 0
        self._names = [n for n in (names or []) if n and len(n) >= 2]

    def _token(self, kind: str, value: str) -> str:
        if value in self._fwd:
            return self._fwd[value]
        self._n += 1
        tok = f"<{kind}{self._n}>"
        self._fwd[value] = tok
        self._rev[tok] = value
        return tok

    def mask(self, text: str) -> str:
        if not text:
            return text
        text = PHONE_RE.sub(lambda m: self._token("PHONE", m.group()), text)
        text = EMAIL_RE.sub(lambda m: self._token("EMAIL", m.group()), text)
        for name in sorted(self._names, key=len, reverse=True):
            text = re.sub(re.escape(name), lambda m: self._token("NAME", m.group()), text, flags=re.I)
        # Digits inside tokens we already placed must not be re-masked.
        parts = re.split(r"(<[A-Z]+\d+>)", text)
        out = []
        for p in parts:
            if re.fullmatch(r"<[A-Z]+\d+>", p or ""):
                out.append(p)
            else:
                out.append(DIGITS_RE.sub(lambda m: self._token("N", m.group()), p))
        return "".join(out)

    def unmask(self, text: str | None) -> str | None:
        if text is None:
            return None
        return re.sub(r"<[A-Z]+\d+>", lambda m: self._rev.get(m.group(), m.group()), text)

    @property
    def mapping_size(self) -> int:
        return len(self._rev)


class PiiLogFilter(logging.Filter):
    """Belt and braces: redact anything that slips into a log line."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # pragma: no cover - malformed log call
            return True
        record.msg = mask_for_log(msg)
        record.args = ()
        return True
