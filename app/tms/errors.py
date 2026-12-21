"""Errors raised by the TMS client, and the tenant reference derived from an API key."""
from __future__ import annotations

import hashlib


class TmsError(Exception):
    def __init__(self, message: str, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class TmsClientError(TmsError):
    """Definitive 4xx: the request was rejected and nothing was written. Do not retry."""


class TmsUnavailable(TmsError):
    """Retries or the deadline ran out. A write may or may not have been applied:
    retry later with the SAME idempotency key."""


def key_ref(api_key: str) -> str:
    """Short, non-reversible tenant reference for storage and logs."""
    return "t_" + hashlib.sha256(api_key.encode()).hexdigest()[:12]
