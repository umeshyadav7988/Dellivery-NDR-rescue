"""Ops console API (M5), customer chat API, ingestion (poller + webhook), auth."""
from __future__ import annotations

import base64

import pytest

from app.conversation.brands import BrandRegistry

from .conftest import build_harness

KEY = "tms_test_key"


@pytest.fixture
def hk():
    """Harness with TMS_API_KEY configured (poller, webhook and demo endpoints enabled)."""
    hh = build_harness(settings_over={"tms_api_key": KEY})
    yield hh
    hh.client.__exit__(None, None, None)


def started(h, reason="CUSTOMER_NOT_REACHABLE", lang="en", **kw):
    n = h.ndr(reason, lang, **kw)
    return n, h.start(n["awb"])["conversation_id"]


# ------------------------------------------------------------------------------------------ pages / health

def test_pages_and_health(h):
    assert h.client.get("/healthz").json()["ok"] is True
    r = h.client.get("/ops")
    assert r.status_code == 200 and "NDR desk" in r.text
    n, cid = started(h)
    token = h.client.get(f"/api/ops/conversations/{cid}").json()["conversation"]["chat_token"]
    r = h.client.get(f"/chat/{token}")
    assert r.status_code == 200 and "<textarea" in r.text
    assert h.client.get("/chat/not-a-token").status_code == 404


def test_ops_auth_when_password_set():
    hh = build_harness(settings_over={"ops_password": "s3cret"})
    try:
        assert hh.client.get("/ops").status_code == 401
        assert hh.client.get("/api/ops/metrics").status_code == 401
        bad = base64.b64encode(b"ritu:nope").decode()
        assert hh.client.get("/api/ops/metrics", headers={"Authorization": f"Basic {bad}"}).status_code == 401
        good = base64.b64encode(b"ritu:s3cret").decode()
        assert hh.client.get("/api/ops/metrics", headers={"Authorization": f"Basic {good}"}).status_code == 200
        # the eval hooks and customer chat are not behind ops auth
        n = hh.ndr("CUSTOMER_NOT_REACHABLE")
        assert hh.client.post("/api/eval/conversations", json={"awb": n["awb"], "tms_api_key": hh.key}).status_code == 200
    finally:
        hh.client.__exit__(None, None, None)


# ------------------------------------------------------------------------------------------ list + detail

def test_list_filters(h):
    n1, c1 = started(h, "CUSTOMER_NOT_REACHABLE", "en", brand="Plum")
    n2, c2 = started(h, "ADDRESS_ISSUE", "hi", brand="Wakefit")
    n3, c3 = started(h, "COD_NOT_READY", "ta", brand="Plum", city="Chennai")
    h.say(c1, "tomorrow evening")
    h.say(c1, "yes")
    h.say(c3, "STOP")
    get = lambda q="": h.client.get(f"/api/ops/conversations{q}").json()
    assert get()["total"] == 3
    assert [c["awb"] for c in get("?status=resolved")["items"]] == [n1["awb"]]
    assert [c["awb"] for c in get("?reason=ADDRESS_ISSUE")["items"]] == [n2["awb"]]
    assert {c["awb"] for c in get("?brand=Plum")["items"]} == {n1["awb"], n3["awb"]}
    assert [c["awb"] for c in get("?language=ta")["items"]] == [n3["awb"]]
    assert [c["awb"] for c in get("?outcome=reattempt")["items"]] == [n1["awb"]]
    assert [c["awb"] for c in get(f"?q={n2['awb'][-4:]}")["items"]] == [n2["awb"]]
    assert get("?include_eval=false")["total"] == 0
    # list rows never carry the raw phone number or full name
    row = get()["items"][0]
    assert "phone" not in row and row["phone_masked"].startswith("******")
    assert "customer_name" not in row


def test_detail_has_messages_timeline_writes_and_tms(h):
    n, cid = started(h)
    h.say(cid, "tomorrow evening")
    h.say(cid, "yes")
    d = h.client.get(f"/api/ops/conversations/{cid}").json()
    assert d["conversation"]["outcome_type"] == "reattempt"
    assert len(d["messages"]) >= 4
    assert any(e["kind"] == "RESOLVED" for e in d["timeline"])
    assert d["writes"][0]["action"] == "reattempt" and d["writes"][0]["status"] == "succeeded"
    assert d["writes"][0]["idem_key"].startswith("ndr-")
    tms = h.client.get(f"/api/ops/conversations/{cid}/tms").json()
    assert tms["status"] == "REATTEMPT_SCHEDULED"
    assert h.client.get("/api/ops/conversations/nope").status_code == 404


# ------------------------------------------------------------------------------------------ human actions

def test_ops_message_guard_blocks_promises(h):
    n, cid = started(h)
    r = h.client.post(f"/api/ops/conversations/{cid}/messages", json={"text": "Sorry! We'll give you a 20% discount"})
    assert r.status_code == 409
    assert not [m for m in h.svc.messages(cid) if m["sender"].startswith("ops")]
    r = h.client.post(f"/api/ops/conversations/{cid}/messages", json={"text": "Hi, this is the NDR desk."})
    assert r.status_code == 200 and r.json()["takeover"]          # sending implies takeover


def test_ops_cannot_message_opted_out_customer(h):
    n, cid = started(h)
    h.say(cid, "STOP")
    assert h.client.post(f"/api/ops/conversations/{cid}/messages", json={"text": "hello"}).status_code == 409
    assert h.client.post(f"/api/ops/conversations/{cid}/takeover", json={}).status_code == 409


def test_ops_reattempt_validation_and_idempotency(h):
    n, cid = started(h)
    url = f"/api/ops/conversations/{cid}/actions"
    assert h.client.post(url, json={"type": "reattempt", "date": "2026-12-27", "slot": "morning"}).status_code == 422  # Sunday
    assert h.client.post(url, json={"type": "reattempt", "date": "2026-12-31", "slot": "morning"}).status_code == 422  # too far
    assert h.client.post(url, json={"type": "reattempt", "date": "2026-12-22", "slot": "night"}).status_code == 422
    assert h.client.post(url, json={"type": "teleport"}).status_code == 422
    r = h.client.post(url, json={"type": "reattempt", "date": "2026-12-22", "slot": "evening"})
    assert r.status_code == 200 and r.json()["status"] == "resolved"
    # a second click (or a different agent) does not double-book
    h.client.post(url, json={"type": "reattempt", "date": "2026-12-23", "slot": "morning"})
    assert len(h.mock.events(h.key, n["awb"], "REATTEMPT_SCHEDULED")) == 1
    assert h.svc.messages(cid)[-1]["template"] in ("done_reattempt", "already_done")


def test_ops_address_checks_pincode(h):
    n, cid = started(h, "ADDRESS_ISSUE")
    url = f"/api/ops/conversations/{cid}/actions"
    assert h.client.post(url, json={"type": "address", "line1": "12 MG Road", "pincode": "5600"}).status_code == 422
    assert h.client.post(url, json={"type": "address", "line1": "12 MG Road", "pincode": "999999"}).status_code == 422
    assert not [w for w in h.mock.write_log if w[1] == "address"]
    r = h.client.post(url, json={"type": "address", "line1": "12 MG Road", "landmark": "Metro", "pincode": "560001",
                                 "notify_customer": False})
    assert r.status_code == 200
    assert h.mock.shipment(h.key, n["awb"])["address"]["pincode"] == "560001"


def test_ops_prepaid_rto_and_close(h):
    n1, c1 = started(h, "COD_NOT_READY")
    assert h.client.post(f"/api/ops/conversations/{c1}/actions", json={"type": "prepaid"}).status_code == 200
    assert h.mock.shipment(h.key, n1["awb"])["payment_mode"] == "PREPAID_PENDING"
    n2, c2 = started(h, "CUSTOMER_REFUSED")
    assert h.client.post(f"/api/ops/conversations/{c2}/actions", json={"type": "rto"}).status_code == 200
    assert h.mock.shipment(h.key, n2["awb"])["status"] == "RTO_CONFIRMED"
    n3, c3 = started(h)
    r = h.client.post(f"/api/ops/conversations/{c3}/close", json={"reason": "customer called the brand"})
    assert r.json()["status"] == "closed"


# ------------------------------------------------------------------------------------------ metrics

def test_metrics(h):
    _, a = started(h)
    h.say(a, "tomorrow evening")
    h.say(a, "yes")
    _, b = started(h, "CUSTOMER_REFUSED")
    h.say(b, "I never ordered this")
    h.say(b, "yes")
    _, c = started(h)
    h.say(c, "STOP")
    started(h)                                              # contacted, never replied
    m = h.client.get("/api/ops/metrics").json()
    assert m["contacted"] == 4 and m["replied"] == 3
    assert m["resolved"] == 2 and m["rescued"] == 1 and m["rto_confirmed"] == 1
    assert m["rescued_pct"] == 25.0
    assert m["opted_out"] == 1
    assert m["median_minutes_to_resolve_from_contact"] is not None
    assert m["by_reason"]["CUSTOMER_NOT_REACHABLE"]["contacted"] == 3
    cost = m["cost"]
    assert cost["messages_sent"] > 0 and cost["inr_per_rescued"] == round(cost["total_inr"], 2)
    assert m["tms"]                                         # client stats exposed


def test_brands_and_llm_calls_endpoints(h):
    b = h.client.get("/api/ops/brands").json()
    assert b["Lenskart Lite"]["allowed_actions"] == ["reattempt", "address_update", "rto"]
    assert h.client.get("/api/ops/llm-calls").json() == []


# ------------------------------------------------------------------------------------------ customer chat

def test_customer_web_chat(h):
    n, cid = started(h)
    token = h.client.get(f"/api/ops/conversations/{cid}").json()["conversation"]["chat_token"]
    info = h.client.get(f"/api/chat/{token}").json()
    assert info["awb"] == n["awb"] and "phone" not in info
    msgs = h.client.get(f"/api/chat/{token}/messages").json()["messages"]
    assert len(msgs) == 1
    r = h.client.post(f"/api/chat/{token}/messages", json={"text": "tomorrow evening"})
    assert r.status_code == 200 and r.json()["messages"]
    after = h.client.get(f"/api/chat/{token}/messages?after={msgs[-1]['id']}").json()["messages"]
    assert [m["direction"] for m in after] == ["in", "out"]
    assert h.client.post(f"/api/chat/{token}/messages", json={"text": "  "}).status_code == 422
    assert h.client.get("/api/chat/bogus/messages").status_code == 404


# ------------------------------------------------------------------------------------------ ingestion

def test_poller_dedupes_and_paginates(hk):
    for i in range(60):
        hk.ndr("CUSTOMER_NOT_REACHABLE", "en")
    r1 = hk.client.post("/api/ops/poll?max_new=100").json()
    assert r1["started"] == 60 and r1["pages"] == 2
    r2 = hk.client.post("/api/ops/poll?max_new=100").json()
    assert r2["started"] == 0
    assert hk.svc.list_conversations(limit=500)["total"] == 60


def test_poller_respects_cycle_cap(hk):
    for i in range(10):
        hk.ndr("CUSTOMER_NOT_REACHABLE", "en")
    assert hk.client.post("/api/ops/poll?max_new=4").json()["started"] == 4
    assert hk.client.post("/api/ops/poll?max_new=4").json()["started"] == 4
    assert hk.client.post("/api/ops/poll?max_new=4").json()["started"] == 2


def test_poller_skips_disabled_brand(hk):
    hk.svc.brands = BrandRegistry(data={"brands": {"Snitch": {"enabled": False}}})
    hk.ndr("CUSTOMER_NOT_REACHABLE", "en", brand="Snitch")
    hk.ndr("CUSTOMER_NOT_REACHABLE", "en", brand="Plum")
    r = hk.client.post("/api/ops/poll").json()
    assert r["started"] == 1 and r["skipped_brand"] == 1


def test_poller_survives_tms_outage(hk):
    hk.ndr("CUSTOMER_NOT_REACHABLE", "en")
    hk.mock.force_fail_next = 10 ** 6
    r = hk.client.post("/api/ops/poll").json()
    assert r["errors"] == 1 and r["started"] == 0
    hk.mock.force_fail_next = 0
    assert hk.client.post("/api/ops/poll").json()["started"] == 1


def test_webhook_full_and_thin_events_and_dedupe_with_poller(hk):
    n1 = hk.ndr("CUSTOMER_NOT_REACHABLE", "en")
    r = hk.client.post("/api/webhooks/tms", json={"event": "ndr.created", "data": n1})
    assert r.json()["accepted"] is True
    n2 = hk.ndr("ADDRESS_ISSUE", "en")
    r = hk.client.post("/api/webhooks/tms", json={"event": "ndr.created", "data": {"awb": n2["awb"]}})
    assert r.json()["accepted"] is True
    # the same events again (webhook retries) and the poller do not start duplicates or re-message
    hk.client.post("/api/webhooks/tms", json={"event": "ndr.created", "data": n1})
    assert hk.client.post("/api/ops/poll").json()["started"] == 0
    assert hk.svc.list_conversations()["total"] == 2
    cid = [c for c in hk.svc.list_conversations()["items"] if c["awb"] == n1["awb"]][0]["id"]
    assert len(hk.svc.messages(cid)) == 1
    assert hk.client.post("/api/webhooks/tms", json={"event": "shipment.delivered", "data": {}}).json()["accepted"] is False


def test_webhook_secret():
    hh = build_harness(settings_over={"tms_api_key": KEY, "webhook_secret": "abc"})
    try:
        n = hh.ndr("CUSTOMER_NOT_REACHABLE")
        assert hh.client.post("/api/webhooks/tms", json={"data": n}).status_code == 401
        assert hh.client.post("/api/webhooks/tms?secret=abc", json={"data": n}).status_code == 200
    finally:
        hh.client.__exit__(None, None, None)


def test_demo_ndr_endpoint(hk):
    r = hk.client.post("/api/ops/demo/ndr", json={"reason_code": "ADDRESS_ISSUE", "language": "ta", "customer_name": "Kavya"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["chat_url"].startswith("/chat/") and body["messages"]
    assert hk.client.get(body["chat_url"]).status_code == 200


def test_stop_in_one_demo_does_not_silence_the_next_demo(hk):
    """The sandbox gives every NDR the same phone, so demos skip cross-shipment suppression; polled NDRs do not."""
    first = hk.client.post("/api/ops/demo/ndr", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"}).json()
    token = first["chat_url"].rsplit("/", 1)[-1]
    assert hk.client.post(f"/api/chat/{token}/messages", json={"text": "STOP"}).status_code == 200
    assert hk.client.get(f"/api/chat/{token}").json()["status"] == "opted_out"
    second = hk.client.post("/api/ops/demo/ndr", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"}).json()
    assert second["messages"], "a fresh demo must still open"
    assert hk.client.get(second["chat_url"].replace("/chat/", "/api/chat/")).json()["status"] == "active"
    # a real (polled) NDR for the same customer and brand is still suppressed
    n = hk.ndr("ADDRESS_ISSUE", "en")
    assert hk.client.post("/api/ops/poll?max_new=10").json()["started"] >= 1
    conv = {c["awb"]: c for c in hk.svc.list_conversations()["items"]}[n["awb"]]
    assert conv["status"] == "suppressed" and not hk.svc.messages(conv["id"])


def test_demo_and_poll_need_tms_key(h):
    assert h.client.post("/api/ops/demo/ndr", json={}).status_code == 422
    assert h.client.post("/api/ops/poll").status_code == 422


def test_public_summary_has_aggregates_only(h):
    n = h.ndr("CUSTOMER_NOT_REACHABLE", "en")
    cid = h.start(n["awb"])["conversation_id"]
    h.say(cid, "Tomorrow evening")
    h.say(cid, "yes")
    r = h.client.get("/api/public/summary")
    assert r.status_code == 200
    body = r.json()
    assert body["rescued"] == 1 and body["outcomes"]["reattempt"] == 1 and body["languages"] == {"en": 1}
    text = r.text
    assert n["awb"] not in text and cid not in text and "phone" not in text and "customer" not in text
