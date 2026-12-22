"""Storage contract: SQLite and MongoDB must behave the same for everything the app asks of them."""
from __future__ import annotations

import mongomock
import pytest

from app.storage import SqliteStore
from app.storage.base import COLUMNS
from app.storage.mongo import MongoStore
from app.storage.query import contains, gt, in_, lte, ne
from app.storage.sqlite import SqliteStore as _Sqlite


@pytest.fixture(params=["sqlite", "mongodb"])
def store(request):
    if request.param == "sqlite":
        s = SqliteStore(":memory:")
    else:
        s = MongoStore(mongomock.MongoClient(), "ndr_rescue_test")
    yield s


def conv(i: int, **over) -> dict:
    row = {"id": f"c_{i}", "token": f"tok{i}", "tenant": "t1", "tms_key": "k", "source": "eval", "is_eval": 1,
           "awb": f"DLV{i:04d}", "ndr_id": f"NDR-{i}", "state": "intent", "status": "active", "reminders_sent": 0,
           "takeover": False, "needs_ops": 0, "opted_out": 0, "created_at": float(i), "updated_at": float(i)}
    row.update(over)
    return row


def test_rows_have_every_field_and_decode_structured_data(store):
    store.insert("conversations", conv(1, address_json={"city": "Pune", "pins": [411001]}, takeover=True))
    c = store.find_one("conversations", {"id": "c_1"})
    assert set(c) == set(COLUMNS["conversations"])
    assert c["address_json"] == {"city": "Pune", "pins": [411001]}
    assert c["takeover"] == 1 and c["takeover_by"] is None and c["outcome_json"] is None


def test_numeric_ids_increase_and_insert_returns_them(store):
    ids = [store.insert("messages", {"conversation_id": "c_1", "direction": "out", "sender": "bot", "text": str(i),
                                     "at": float(i)}) for i in range(5)]
    assert ids == sorted(ids) and len(set(ids)) == 5
    after = store.find("messages", {"conversation_id": "c_1", "id": gt(ids[2])}, order="id", fields=["id", "text"])
    assert [m["text"] for m in after] == ["3", "4"] and set(after[0]) == {"id", "text"}
    assert store.find_one("messages", order="-id")["id"] == ids[-1]


def test_filters_order_limit_offset_and_count(store):
    for i in range(1, 7):
        store.insert("conversations", conv(i, status="resolved" if i % 2 else "active", last_agent_at=None if i == 6 else 1.0))
    q = {"status": ne("superseded"), "last_agent_at": ne(None)}
    assert store.count("conversations", q) == 5
    assert [r["id"] for r in store.find("conversations", q, order="-updated_at", limit=2, offset=1)] == ["c_4", "c_3"]
    assert store.count("conversations", {"status": in_(["resolved"])}) == 3
    assert store.count("conversations", {"status": in_([])}) == 0
    assert store.count("conversations", {"last_agent_at": None}) == 1
    assert store.count("conversations", {"created_at": lte(2.0)}) == 2
    assert store.find("conversations", {"id": "c_1"}, limit=0) == []


def test_case_insensitive_search_and_or(store):
    store.insert("conversations", conv(1, awb="DLVAB12"))
    store.insert("conversations", conv(2, awb="ZZ_9%"))
    store.insert("conversations", conv(3, ndr_id="special-ab12"))
    hits = store.find("conversations", {"$or": [{"awb": contains("ab12")}, {"ndr_id": contains("AB12")}]}, order="id")
    assert [r["id"] for r in hits] == ["c_1", "c_3"]
    # LIKE / regex special characters are taken literally
    assert [r["id"] for r in store.find("conversations", {"awb": contains("_9%")})] == ["c_2"]
    assert store.count("conversations", {"awb": contains(".*")}) == 0


def test_update_delete_and_group(store):
    for i in range(1, 4):
        store.insert("conversations", conv(i))
    assert store.update("conversations", {"id": "c_2"}, {"status": "resolved", "outcome_json": {"slot": "evening"}}) == 1
    assert store.find_one("conversations", {"id": "c_2"})["outcome_json"] == {"slot": "evening"}
    for cid, cost in (("c_1", 0.5), ("c_1", 0.25), ("c_2", 1.0)):
        store.insert("llm_calls", {"conversation_id": cid, "at": 1.0, "cost_usd": cost, "input_tokens": 10, "ok": 1})
    g = {r["conversation_id"]: r for r in store.group("llm_calls", "conversation_id", sums=("cost_usd", "input_tokens"))}
    assert g["c_1"]["n"] == 2 and g["c_1"]["cost_usd"] == pytest.approx(0.75) and g["c_1"]["input_tokens"] == 20
    assert store.delete("llm_calls", {"conversation_id": "c_1"}) == 2
    assert store.count("llm_calls") == 1


def test_uniqueness_rules_back_insert_ignore(store):
    row = {"tenant": "t1", "ndr_id": "N1", "awb": "A", "source": "poller", "seen_at": 1.0}
    assert store.insert_ignore("ndr_seen", row) is True
    assert store.insert_ignore("ndr_seen", row) is False
    w = {"tenant": "t1", "awb": "A", "ndr_id": "N1", "action": "reattempt", "idem_key": "ndr-N1-reattempt-v1",
         "payload_json": {}, "status": "pending", "attempts": 0, "created_at": 1.0, "updated_at": 1.0}
    assert store.insert_ignore("writes", w) and not store.insert_ignore("writes", w)
    assert store.count("writes") == 1
    store.insert("conversations", conv(1))
    with pytest.raises(Exception):
        store.insert("conversations", conv(2, token="tok1"))          # chat tokens are unique


def test_kv_and_leases(store):
    assert store.kv_get("x", "d") == "d"
    store.kv_set("x", "1")
    store.kv_set("x", "2")
    store.kv_set("y", "3")
    assert store.kv_get("x") == "2" and store.kv_get("y") == "3"
    assert store.try_lock("a", "o1", 30) and not store.try_lock("a", "o2", 30) and store.try_lock("a", "o1", 30)
    assert store.try_lock("b", "o2", -1) and store.try_lock("b", "o3", 30)   # expired lease can be taken over
    store.unlock("a", "o2")
    assert not store.try_lock("a", "o2", 30)
    store.unlock("a", "o1")
    assert store.try_lock("a", "o2", 30)


def test_unknown_tables_and_fields_are_refused(store):
    with pytest.raises(Exception):
        store.insert("conversations", {**conv(1), "not_a_field": 1})
    with pytest.raises(ValueError):
        store.find("nope")
    with pytest.raises(ValueError):
        store.find("conversations", {"status; DROP TABLE x": 1})


def test_reset_empties_everything(store):
    store.insert("conversations", conv(1))
    store.insert("messages", {"conversation_id": "c_1", "direction": "in", "sender": "customer", "text": "hi", "at": 1.0})
    store.reset()
    assert store.count("conversations") == 0 and store.count("messages") == 0
    first = store.insert("messages", {"conversation_id": "c_1", "direction": "in", "sender": "customer", "text": "hi",
                                      "at": 1.0})
    assert first == 1


def test_mongo_refuses_to_wipe_a_real_database():
    s = MongoStore(mongomock.MongoClient(), "ndr_rescue")
    with pytest.raises(RuntimeError):
        s.reset()


def test_sqlite_schema_matches_the_data_model():
    s = _Sqlite(":memory:")
    for table, cols in COLUMNS.items():
        got = tuple(r["name"] for r in s._rows(f"PRAGMA table_info({table})"))
        assert got == cols, table
