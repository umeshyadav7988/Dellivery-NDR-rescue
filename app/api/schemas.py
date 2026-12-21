"""Request bodies."""
from __future__ import annotations

from pydantic import BaseModel, Field


class EvalStart(BaseModel):
    awb: str = Field(min_length=1)
    tms_api_key: str = Field(min_length=1)


class TextIn(BaseModel):
    text: str = Field(min_length=0, max_length=4000)


class ExpireWait(BaseModel):
    seconds: int = 0


class OpsText(BaseModel):
    agent: str = "ops"
    text: str = Field(min_length=1, max_length=2000)


class OpsAgent(BaseModel):
    agent: str = "ops"


class OpsClose(BaseModel):
    agent: str = "ops"
    reason: str = "closed by ops"


class OpsAction(BaseModel):
    agent: str = "ops"
    type: str
    date: str | None = None
    slot: str | None = None
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    city: str | None = None
    reason: str | None = None
    notify_customer: bool = True


class DemoNdr(BaseModel):
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str | None = "en"
    customer_name: str = "Test Customer"
