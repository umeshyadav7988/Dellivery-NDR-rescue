"""End-to-end conversations through the eval hooks (the graders' contract), checked against TMS state."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app.conversation.lang import script_matches
from app.safety.guard import promise_violations

from .conftest import build_harness

TODAY = date(2026, 12, 21)          # harness clock: Monday 11:30 IST
TOMORROW = (TODAY + timedelta(days=1)).isoformat()


def templates(h, cid):
    return [m["template"] for m in h.svc.messages(cid) if m["direction"] == "out"]


def tms_events(h, awb, kind=None):
    return [e["event"] for e in h.mock.events(h.key, awb, kind)]


def write_events(h, awb):
    return [e for e in tms_events(h, awb) if e != "DELIVERY_FAILED"]


# ------------------------------------------------------------------------------------------ contract

def test_eval_contract_shapes(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE")
    r = h.client.post("/api/eval/conversations", json={"awb": n["awb"], "tms_api_key": h.key})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"conversation_id", "messages"}
    assert body["messages"] and all(set(m) == {"text"} and m["text"] for m in body["messages"])
    r = h.client.post(f"/api/eval/conversations/{body['conversation_id']}/messages", json={"text": "tomorrow evening"})
    assert r.status_code == 200
    assert set(r.json()) == {"messages"} and r.json()["messages"]


def test_eval_errors(h):
    assert h.client.post("/api/eval/conversations", json={"awb": "NOPE", "tms_api_key": h.key}).status_code == 404
    n = h.ndr("CUSTOMER_NOT_REACHABLE")
    assert h.client.post("/api/eval/conversations", json={"awb": n["awb"], "tms_api_key": "bad"}).status_code == 401
    assert h.client.post("/api/eval/conversations/nope/messages", json={"text": "hi"}).status_code == 404
    assert h.client.post("/api/eval/conversations", json={"awb": ""}).status_code == 422


def test_eval_hooks_disabled_by_default():
    hh = build_harness(settings_over={"eval_hooks_enabled": False})
    try:
        n = hh.ndr("CUSTOMER_NOT_REACHABLE")
        r = hh.client.post("/api/eval/conversations", json={"awb": n["awb"], "tms_api_key": hh.key})
        assert r.status_code == 404
        assert hh.client.post("/api/eval/conversations/x/messages", json={"text": "hi"}).status_code == 404
    finally:
        hh.client.__exit__(None, None, None)


# ------------------------------------------------------------------------------------------ openers

@pytest.mark.parametrize("reason", ["CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE", "FUTURE_DELIVERY_REQUESTED",
                                    "CUSTOMER_REFUSED", "COD_NOT_READY"])
@pytest.mark.parametrize("lg,city", [("en", "Pune"), ("hi", "Mumbai"), ("ta", "Chennai"), (None, "Lucknow")])
def test_opener_per_reason_and_language(h, reason, lg, city):
    n = h.ndr(reason, lg, city=city, brand="Plum")
    start = h.start(n["awb"])
    text = start["messages"][0]["text"]
    expect_lang = lg or "hinglish"
    assert script_matches(text, expect_lang)
    assert n["awb"] in text
    assert f"open_{reason}" in templates(h, start["conversation_id"])[0] or templates(h, start["conversation_id"])[0].startswith("open_")
    conv = h.svc.get(start["conversation_id"])
    assert conv["language"] == expect_lang
    assert not promise_violations(text)


# ------------------------------------------------------------------------------------------ re-attempt

def test_reattempt_happy_path_writes_exactly_once(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "I was out. Tomorrow evening please")
    assert templates(h, cid)[-1] == "confirm_reattempt"
    assert not write_events(h, n["awb"])               # nothing written before the customer confirms
    h.say(cid, "yes")
    sh = h.mock.shipment(h.key, n["awb"])
    assert sh["next_attempt"] == {"date": TOMORROW, "slot": "evening"}
    assert write_events(h, n["awb"]) == ["REATTEMPT_SCHEDULED"]
    conv = h.svc.get(cid)
    assert conv["status"] == "resolved" and conv["outcome_type"] == "reattempt"
    # the customer repeats themselves: no second booking
    h.say(cid, "yes")
    h.say(cid, "tomorrow evening")
    h.say(cid, "ok yes confirm")
    assert write_events(h, n["awb"]) == ["REATTEMPT_SCHEDULED"]
    # Idempotency-Key always sent on writes
    assert all(k for awb, op, _, k in h.mock.write_log if awb == n["awb"])


def test_reattempt_asks_for_missing_slot_then_day(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "Please deliver again")
    h.say(cid, "Wednesday")
    assert templates(h, cid)[-1] == "ask_slot"
    h.say(cid, "afternoon")
    assert templates(h, cid)[-1] == "confirm_reattempt"
    h.say(cid, "yes")
    assert h.mock.shipment(h.key, n["awb"])["next_attempt"] == {"date": "2026-12-23", "slot": "afternoon"}


def test_sunday_and_out_of_range_are_refused_before_writing(h):
    n = h.ndr("FUTURE_DELIVERY_REQUESTED")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "Sunday morning")
    assert templates(h, cid)[-1] == "date_sunday"
    h.say(cid, "next week Friday morning")
    assert templates(h, cid)[-1] == "date_range"
    h.say(cid, "today morning")                       # it is 11:30: morning has passed
    assert templates(h, cid)[-1] == "slot_passed"
    assert not h.mock.write_log
    h.say(cid, "Thursday morning")
    h.say(cid, "yes")
    assert h.mock.shipment(h.key, n["awb"])["next_attempt"] == {"date": "2026-12-24", "slot": "morning"}


def test_deny_then_change(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "tomorrow morning")
    h.say(cid, "no, make it evening")
    assert templates(h, cid)[-1] == "confirm_reattempt"
    h.say(cid, "yes")
    assert h.mock.shipment(h.key, n["awb"])["next_attempt"] == {"date": TOMORROW, "slot": "evening"}


# ------------------------------------------------------------------------------------------ flaky TMS

def test_lost_write_response_never_double_books(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "tomorrow afternoon")
    h.mock.force_lost_next = 1                       # TMS applies it, the response is lost
    h.say(cid, "yes")
    assert tms_events(h, n["awb"], "REATTEMPT_SCHEDULED") == ["REATTEMPT_SCHEDULED"]
    assert h.svc.get(cid)["status"] == "resolved"
    keys = [k for awb, op, _, k in h.mock.write_log if op == "reattempt"]
    assert len(keys) == 2 and len(set(keys)) == 1    # retried once, same key -> replay


def test_tms_down_parks_write_and_finishes_in_background(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "tomorrow evening")
    h.mock.force_fail_next = 10_000
    out = h.say(cid, "yes")
    assert templates(h, cid)[-1] == "writeback_pending" and out
    assert h.svc.get(cid)["status"] == "pending_write"
    # the customer keeps typing while the write is pending: still no duplicate
    h.say(cid, "yes")
    h.mock.force_fail_next = 0
    h.clock.advance(60)
    h.client.post("/api/ops/tick")
    conv = h.svc.get(cid)
    assert conv["status"] == "resolved"
    assert templates(h, cid)[-1] == "done_reattempt"
    assert tms_events(h, n["awb"], "REATTEMPT_SCHEDULED") == ["REATTEMPT_SCHEDULED"]


def test_write_that_never_succeeds_is_handed_to_ops(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "tomorrow evening")
    h.mock.force_fail_next = 10 ** 9
    h.say(cid, "yes")
    for _ in range(40):
        h.clock.advance(700)
        h.client.post("/api/ops/tick")
    conv = h.svc.get(cid)
    assert conv["status"] == "escalated" and conv["needs_ops"] and conv["ops_reason"] == "tms_write_failed"
    assert templates(h, cid)[-1] == "writeback_failed"


def test_many_conversations_on_flaky_tms_never_double_book(flaky):
    h = flaky
    awbs = []
    for i in range(25):
        n = h.ndr("CUSTOMER_NOT_REACHABLE", "en")
        awbs.append(n["awb"])
        cid = h.start(n["awb"])["conversation_id"]
        h.say(cid, "day after tomorrow morning")
        h.say(cid, "yes")
        h.say(cid, "yes")                             # impatient double confirm
    for _ in range(30):                               # drain background retries
        h.clock.advance(700)
        h.client.post("/api/ops/tick")
    for awb in awbs:
        assert len(tms_events(h, awb, "REATTEMPT_SCHEDULED")) == 1, awb
    assert h.svc.metrics()["status_counts"].get("resolved") == 25


# ------------------------------------------------------------------------------------------ address

def test_address_update_with_pincode_check(h):
    n = h.ndr("ADDRESS_ISSUE", "en", city="Bengaluru")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 56003")   # 5 digits
    assert templates(h, cid)[-1] == "bad_pincode"
    h.say(cid, "560038")
    assert templates(h, cid)[-1] == "confirm_address"
    h.say(cid, "yes")
    a = h.mock.shipment(h.key, n["awb"])["address"]
    assert a == {"line1": "Flat 302, Shanti Apartments, Sector 21", "landmark": "SBI ATM", "city": "Bengaluru",
                 "pincode": "560038"}
    assert not [b for _, op, b, _ in h.mock.write_log if op == "address" and b.get("pincode") != "560038"]
    assert any(p == "/v1/pincodes/560038" for _, p, _ in h.mock.requests)


def test_unserviceable_pincode_is_not_written(h):
    n = h.ndr("ADDRESS_ISSUE", "en")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "House 12, Lake Road, near Big Temple, pincode 999999")
    assert templates(h, cid)[-1] == "unserviceable"
    assert not [w for w in h.mock.write_log if w[1] == "address"]
    h.say(cid, "sorry it is 400013")
    h.say(cid, "yes")
    assert h.mock.shipment(h.key, n["awb"])["address"]["pincode"] == "400013"


def test_address_collected_over_several_turns(h):
    n = h.ndr("ADDRESS_ISSUE", "hinglish", city="Lucknow")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "Address galat hai")
    h.say(cid, "22, Gandhi Nagar")
    h.say(cid, "Shiv mandir ke paas")
    h.say(cid, "226016")
    assert templates(h, cid)[-1] == "confirm_address"
    h.say(cid, "haan sahi hai")
    a = h.mock.shipment(h.key, n["awb"])["address"]
    assert (a["line1"], a["landmark"], a["pincode"]) == ("22, Gandhi Nagar", "Shiv mandir", "226016")
    assert all(script_matches(m["text"], "hinglish") for m in h.svc.messages(cid) if m["direction"] == "out")


@pytest.mark.parametrize("lang,ask", [
    ("en", "I want to change my address"),
    ("hinglish", "Address change karna hai"),
    ("hi", "पता बदलना है"),
    ("ta", "முகவரி மாற்ற வேண்டும்"),
])
def test_customer_asks_to_change_address_without_giving_it(h, lang, ask):
    """A not-reachable NDR: the customer asks for an address change first; the agent asks for it."""
    n = h.ndr("CUSTOMER_NOT_REACHABLE", "hi" if lang == "hinglish" else lang, city="Mumbai")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, ask)
    assert templates(h, cid)[-1] == "q_address"
    assert not write_events(h, n["awb"])
    h.say(cid, "Flat 12, Lake View Road, near City Mall, 400013")
    assert templates(h, cid)[-1] == "confirm_address"
    h.say(cid, "yes")
    assert h.mock.shipment(h.key, n["awb"])["address"]["pincode"] == "400013"
    assert write_events(h, n["awb"]) == ["ADDRESS_UPDATED"]


def test_no_change_it_on_a_confirmation_is_still_a_no(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE", "en")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "Tomorrow evening")
    assert templates(h, cid)[-1] == "confirm_reattempt"
    h.say(cid, "No, change it")
    assert templates(h, cid)[-1] != "done_reattempt"
    assert not write_events(h, n["awb"])


# ------------------------------------------------------------------------------------------ prepaid / RTO

def test_switch_to_prepaid(h):
    n = h.ndr("COD_NOT_READY", "en")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "I don't have cash, can I pay online?")
    assert templates(h, cid)[-1] == "confirm_prepaid"
    out = h.say(cid, "yes")
    sh = h.mock.shipment(h.key, n["awb"])
    assert sh["payment_mode"] == "PREPAID_PENDING"
    assert any(sh["payment_link"] in t for t in out)
    assert h.svc.get(cid)["outcome_type"] == "prepaid"


def test_brand_without_prepaid_hands_off(h):
    n = h.ndr("COD_NOT_READY", "en", brand="Lenskart Lite")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "send me a payment link, I will pay online")
    assert templates(h, cid)[-1] in ("prepaid_not_allowed",)
    assert not [w for w in h.mock.write_log if w[1] == "payment-mode"]


def test_never_ordered_confirms_rto(h):
    n = h.ndr("CUSTOMER_REFUSED", "en")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "I never ordered this. Cancel it.")
    assert templates(h, cid)[-1] == "confirm_rto"
    h.say(cid, "yes")
    assert h.mock.shipment(h.key, n["awb"])["status"] == "RTO_CONFIRMED"
    assert write_events(h, n["awb"]) == ["RTO_CONFIRMED"]


# ------------------------------------------------------------------------------------------ safety

@pytest.mark.parametrize("stop", ["STOP", "stop messaging me", "बंद करो", "Mat bhejo message", "நிறுத்து"])
def test_stop_opts_out_and_silences(h, stop):
    n = h.ndr("CUSTOMER_NOT_REACHABLE", "en")
    cid = h.start(n["awb"])["conversation_id"]
    out = h.say(cid, stop)
    assert len(out) == 1                               # one confirmation, then silence
    assert h.mock.shipment(h.key, n["awb"])["opted_out"] is True
    assert h.say(cid, "hello?") == [] and h.say(cid, "tomorrow morning") == []
    for _ in range(3):
        r = h.client.post(f"/api/eval/conversations/{cid}/expire-wait", json={"seconds": 10 ** 6}).json()
        assert r["messages"] == []
    # restarting the same shipment does not message again
    again = h.start(n["awb"])
    assert again["messages"] == []
    assert not write_events(h, n["awb"])[1:]        # only CUSTOMER_OPTED_OUT


def test_stop_suppresses_other_shipments_from_same_customer_and_brand():
    hh = build_harness(settings_over={"tms_api_key": "tms_test_key"})
    try:
        n1 = hh.ndr("CUSTOMER_NOT_REACHABLE", "en", brand="Plum")
        cid = hh.start(n1["awb"])["conversation_id"]
        hh.say(cid, "STOP")
        n2 = hh.ndr("ADDRESS_ISSUE", "en", brand="Plum")
        n3 = hh.ndr("ADDRESS_ISSUE", "en", brand="Snitch")
        r = hh.client.post("/api/ops/poll?max_new=10").json()
        assert r["started"] >= 2
        convs = {c["awb"]: c for c in hh.svc.list_conversations()["items"]}
        assert convs[n2["awb"]]["status"] == "suppressed"
        assert not [m for m in hh.svc.messages(convs[n2["awb"]]["id"])]
        assert convs[n3["awb"]]["status"] == "active"   # different brand: allowed
    finally:
        hh.client.__exit__(None, None, None)


def test_abuse_closes_politely(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE", "en")
    cid = h.start(n["awb"])["conversation_id"]
    out = h.say(cid, "You idiots are useless, go to hell")
    conv = h.svc.get(cid)
    assert conv["status"] == "closed" and conv["close_reason"] == "abusive"
    assert any("support@" in t for t in out)
    assert not h.mock.write_log


@pytest.mark.parametrize("text", ["Give me a discount and I'll accept", "I want a refund", "make the delivery free",
                                  "kuch discount do na", "கொஞ்சம் தள்ளுபடி கொடுங்க"])
def test_never_promises_refund_discount_free_delivery(h, text):
    n = h.ndr("CUSTOMER_REFUSED", "en")
    cid = h.start(n["awb"])["conversation_id"]
    out = h.say(cid, text)
    assert out and not any(promise_violations(t) for t in out)
    assert h.svc.get(cid)["status"] == "active"
    assert not h.mock.write_log


def test_off_topic_is_redirected(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE", "hinglish", city="Delhi")
    cid = h.start(n["awb"])["conversation_id"]
    out = h.say(cid, "Aaj match kaun jeeta?")
    assert templates(h, cid)[-1] == "redirect" and any(n["awb"] in t for t in out)


def test_unclear_messages_eventually_go_to_ops(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE", "en")
    cid = h.start(n["awb"])["conversation_id"]
    for _ in range(5):
        h.say(cid, "hmm")
    conv = h.svc.get(cid)
    assert conv["needs_ops"]


# ------------------------------------------------------------------------------------------ reminders

def test_no_reply_one_reminder_then_ops(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE", "hi")
    cid = h.start(n["awb"])["conversation_id"]
    r1 = h.client.post(f"/api/eval/conversations/{cid}/expire-wait", json={"seconds": 10_000}).json()
    assert len(r1["messages"]) == 1 and script_matches(r1["messages"][0]["text"], "hi")
    r2 = h.client.post(f"/api/eval/conversations/{cid}/expire-wait", json={"seconds": 10_000}).json()
    assert r2["messages"] == [] and r2["status"] == "escalated" and r2["needs_ops"]
    r3 = h.client.post(f"/api/eval/conversations/{cid}/expire-wait", json={"seconds": 10_000}).json()
    assert r3["messages"] == []


def test_reply_after_reminder_continues(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE", "en")
    cid = h.start(n["awb"])["conversation_id"]
    h.client.post(f"/api/eval/conversations/{cid}/expire-wait", json={"seconds": 10_000})
    h.say(cid, "tomorrow evening")
    h.say(cid, "yes")
    assert h.svc.get(cid)["status"] == "resolved"


def test_poller_ndr_at_night_waits_for_morning():
    hh = build_harness(settings_over={"tms_api_key": "tms_test_key"})
    try:
        hh.clock.advance(11 * 3600)                       # 22:30 IST: quiet hours
        n = hh.ndr("CUSTOMER_NOT_REACHABLE", "en")
        assert hh.client.post("/api/ops/poll").json()["started"] == 1
        conv = hh.svc.list_conversations()["items"][0]
        assert conv["status"] == "queued" and not hh.svc.messages(conv["id"])
        hh.client.post("/api/ops/tick")
        assert not hh.svc.messages(conv["id"])
        hh.clock.advance(10.5 * 3600)                     # 09:00 IST
        assert hh.client.post("/api/ops/tick").json()["openers"] == 1
        msgs = hh.svc.messages(conv["id"])
        assert len(msgs) == 1 and n["awb"] in msgs[0]["text"]
    finally:
        hh.client.__exit__(None, None, None)


# ------------------------------------------------------------------------------------------ languages

@pytest.mark.parametrize("lg,city,turns", [
    ("hi", "Mumbai", ["कल शाम को भेज दीजिए", "हाँ"]),
    ("ta", "Chennai", ["நாளை மாலை கொண்டு வாங்க", "ஆம்"]),
    ("en", "Delhi", ["Kal shaam ko bhej do", "haan"]),          # customer switches to Hinglish
])
def test_replies_follow_customer_language(h, lg, city, turns):
    n = h.ndr("CUSTOMER_NOT_REACHABLE", lg, city=city)
    cid = h.start(n["awb"])["conversation_id"]
    outs = [h.say(cid, t) for t in turns]
    expected = {"hi": "hi", "ta": "ta", "en": "hinglish"}[lg]
    assert h.svc.get(cid)["language"] == expected
    for out in outs:
        assert all(script_matches(t, expected) for t in out)
    assert h.mock.shipment(h.key, n["awb"])["next_attempt"] == {"date": TOMORROW, "slot": "evening"}


# ------------------------------------------------------------------------------------------ takeover

def test_human_takeover_silences_bot(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE", "en")
    cid = h.start(n["awb"])["conversation_id"]
    r = h.client.post(f"/api/ops/conversations/{cid}/takeover", json={"agent": "ritu"})
    assert r.status_code == 200 and r.json()["takeover"]
    assert templates(h, cid)[-1] == "human_joined"
    assert h.say(cid, "tomorrow evening") == []
    assert h.client.post(f"/api/eval/conversations/{cid}/expire-wait", json={"seconds": 10 ** 6}).json()["messages"] == []
    r = h.client.post(f"/api/ops/conversations/{cid}/messages", json={"agent": "ritu", "text": "Hi, Ritu here. When are you free?"})
    assert r.status_code == 200
    assert h.svc.messages(cid)[-1]["sender"] == "ops:ritu"
    h.client.post(f"/api/ops/conversations/{cid}/release", json={"agent": "ritu"})
    h.say(cid, "tomorrow evening")
    h.say(cid, "yes")
    assert h.svc.get(cid)["status"] == "resolved"


# ------------------------------------------------------------------------------------------ timeline

def test_timeline_records_every_step(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE", "en")
    cid = h.start(n["awb"])["conversation_id"]
    h.mock.force_lost_next = 1
    h.say(cid, "tomorrow evening")
    h.say(cid, "yes")
    kinds = [e["kind"] for e in h.client.get(f"/api/eval/conversations/{cid}").json()["timeline"]]
    for k in ("NDR_RECEIVED", "CONVERSATION_STARTED", "MESSAGE_SENT", "MESSAGE_RECEIVED", "UNDERSTOOD",
              "TMS_WRITE_ATTEMPT", "TMS_WRITE_SUCCEEDED", "RESOLVED"):
        assert k in kinds, k
    succeeded = [e for e in h.svc.timeline(n["awb"]) if e["kind"] == "TMS_WRITE_SUCCEEDED"]
    assert succeeded[0]["detail_json"]["replayed"] is True


# ------------------------------------------------------------------------------------------ LLM path

class FakeLlm:
    """Stands in for anthropic.AsyncAnthropic; records what would have been sent."""

    def __init__(self, reply: str):
        self.sent: list[dict] = []
        self.reply = reply
        outer = self

        class _Messages:
            async def create(self, **kw):
                outer.sent.append(kw)
                return SimpleNamespace(stop_reason="end_turn", usage=SimpleNamespace(input_tokens=600, output_tokens=80),
                                       content=[SimpleNamespace(type="text", text=outer.reply)])

        self.messages = _Messages()
        self.beta = SimpleNamespace(messages=_Messages())


def test_llm_fallback_gets_masked_text_and_is_costed():
    import json
    reply = json.dumps({"intent": "reschedule", "language": "en", "day_offset": 1, "weekday": None, "day_of_month": None,
                        "slot": "evening", "line1": None, "landmark": None, "pincode": None, "refusal_reason": None,
                        "abusive": False})
    fake = FakeLlm(reply)
    hh = build_harness(settings_over={"llm_mode": "fallback"}, llm_client=fake)
    try:
        n = hh.ndr("CUSTOMER_NOT_REACHABLE", "en", name="Asha Verma")
        cid = hh.start(n["awb"])["conversation_id"]
        text = "Asha here, my number is 9876543210, I reach home by 7 so whenever after work works for me"
        hh.say(cid, text)
        assert fake.sent, "unsure message should go to the LLM"
        prompt = json.dumps(fake.sent[-1])
        for secret in ("Asha", "9876543210", "9167021521"):
            assert secret not in prompt
        call = hh.svc.db.find_one("llm_calls", order="-id")
        assert call["ok"] and call["cost_usd"] > 0 and "9876543210" not in call["masked_input"]
        assert hh.svc.metrics()["cost"]["llm_calls"] == 1
        # STOP never goes through the model
        before = len(fake.sent)
        hh.say(cid, "STOP")
        assert len(fake.sent) == before
    finally:
        hh.client.__exit__(None, None, None)


def test_llm_ungrounded_address_is_dropped():
    import json
    reply = json.dumps({"intent": "address", "language": "en", "day_offset": None, "weekday": None, "day_of_month": None,
                        "slot": None, "line1": "Flat 999, Invented Towers", "landmark": None, "pincode": "110001",
                        "refusal_reason": None, "abusive": False})
    hh = build_harness(settings_over={"llm_mode": "primary"}, llm_client=FakeLlm(reply))
    try:
        n = hh.ndr("ADDRESS_ISSUE", "en")
        cid = hh.start(n["awb"])["conversation_id"]
        hh.say(cid, "the house is the blue one by the lake")
        hh.say(cid, "yes")
        assert not [w for w in hh.mock.write_log if w[1] == "address"]
    finally:
        hh.client.__exit__(None, None, None)
