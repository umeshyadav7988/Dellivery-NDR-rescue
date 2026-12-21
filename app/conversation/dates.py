"""Delivery-date rules, all in IST.

TMS contract: re-attempt date is today .. today+3 (IST), never a Sunday, slot is
morning | afternoon | evening.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable

IST = timezone(timedelta(hours=5, minutes=30))
SLOTS = ("morning", "afternoon", "evening")
# Hour (IST) after which a same-day slot can no longer be offered.
SLOT_CUTOFF_HOUR = {"morning": 11, "afternoon": 15, "evening": 19}
SLOT_WINDOW = {"morning": "9am–12pm", "afternoon": "12–4pm", "evening": "4–8pm"}
MAX_DAYS_AHEAD = 3

Clock = Callable[[], datetime]


def system_clock() -> datetime:
    return datetime.now(timezone.utc)


def ist_now(clock: Clock = system_clock) -> datetime:
    return clock().astimezone(IST)


def ist_today(clock: Clock = system_clock) -> date:
    return ist_now(clock).date()


@dataclass
class DateCheck:
    ok: bool
    date: date | None = None
    problem: str | None = None  # "past" | "too_far" | "sunday" | "slot_passed"


def resolve_offset(offset: int, clock: Clock = system_clock) -> date:
    return ist_today(clock) + timedelta(days=offset)


def next_weekday(weekday: int, clock: Clock = system_clock) -> date:
    """Next date (today included) that falls on ``weekday`` (Mon=0)."""
    today = ist_today(clock)
    delta = (weekday - today.weekday()) % 7
    return today + timedelta(days=delta)


def day_of_month(dom: int, clock: Clock = system_clock) -> date | None:
    today = ist_today(clock)
    for add in range(0, 40):
        d = today + timedelta(days=add)
        if d.day == dom:
            return d
    return None


def check(d: date, slot: str | None, clock: Clock = system_clock) -> DateCheck:
    now = ist_now(clock)
    today = now.date()
    if d < today:
        return DateCheck(False, d, "past")
    if d.weekday() == 6:  # checked before the range: "we don't deliver on Sundays" is the useful answer
        return DateCheck(False, d, "sunday")
    if d > today + timedelta(days=MAX_DAYS_AHEAD):
        return DateCheck(False, d, "too_far")
    if slot and d == today and now.hour >= SLOT_CUTOFF_HOUR.get(slot, 24):
        return DateCheck(False, d, "slot_passed")
    return DateCheck(True, d)


def allowed_dates(clock: Clock = system_clock) -> list[date]:
    now = ist_now(clock)
    today = now.date()
    out = []
    for i in range(0, MAX_DAYS_AHEAD + 1):
        d = today + timedelta(days=i)
        if d.weekday() == 6:
            continue
        if i == 0 and now.hour >= SLOT_CUTOFF_HOUR["evening"]:
            continue
        out.append(d)
    return out
