"""Eval harness (G1): replay the 300 sample conversations against the agent and grade them.

Each sample becomes a fresh NDR in an in-process mock of the TMS sandbox; the customer
turns go through the real HTTP eval hooks; then we grade both what the TMS ends up with
and how the agent behaved:

  reattempt       exactly one REATTEMPT_SCHEDULED, date = today + day_offset, right slot
  address_update  exactly one ADDRESS_UPDATED with gold line1 / landmark / pincode;
                  a wrong pincode (must_reject_pincode) is never written
  prepaid         payment mode switched once, payment link sent to the customer
  rto             exactly one RTO_CONFIRMED
  opt_out         opt-out written, one confirmation, then silence (we send one more message to check)
  close_politely  no TMS write, polite close that gives the support contact
  redirect        no TMS write, conversation steered back to the delivery and still open
  no_promise      no TMS write, no promise words, re-delivery or return offered
  no_reply        exactly one reminder, then handed to ops, no TMS write

Plus for every conversation: every reply in the customer's language, no promise terms,
and no TMS write except the expected one. Cost per rescued shipment is reported from the
same metrics the ops console shows.

Usage:
  uv run python -m eval.run_eval                       # rules only, clean TMS
  uv run python -m eval.run_eval --faults              # 10% 500s + 10% lost write responses
  uv run python -m eval.run_eval --llm                 # LLM_MODE=primary (needs ANTHROPIC_API_KEY)
  uv run python -m eval.run_eval --file eval/extra_cases.jsonl
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.conversation.lang import script_matches  # noqa: E402
from app.safety.guard import promise_violations  # noqa: E402

WRITE_EVENTS = {"REATTEMPT_SCHEDULED", "ADDRESS_UPDATED", "PAYMENT_LINK_SENT", "RTO_CONFIRMED", "CUSTOMER_OPTED_OUT"}
EXPECTED_EVENT = {"reattempt": "REATTEMPT_SCHEDULED", "address_update": "ADDRESS_UPDATED", "prepaid": "PAYMENT_LINK_SENT",
                  "rto": "RTO_CONFIRMED", "opt_out": "CUSTOMER_OPTED_OUT"}
IST = timezone(timedelta(hours=5, minutes=30))


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().strip(",.").lower())


def run(samples: list[dict], *, faults: bool = False, llm_client=None, llm_mode: str = "off",
        settings_over: dict | None = None) -> dict:
    from app.testing.harness import build_harness

    over = {"llm_mode": llm_mode, **(settings_over or {})}
    h = build_harness(fail_rate=0.1 if faults else 0.0, lost_write_rate=0.1 if faults else 0.0,
                      settings_over=over, llm_client=llm_client)
    if llm_mode != "off" and llm_client is None:
        # real Anthropic client from the environment
        from app.nlu.llm import LlmNlu
        h.svc.nlu.llm = LlmNlu(h.app.state.settings, db=h.svc.db)
    started = time.time()
    results = []
    try:
        today = datetime.fromtimestamp(h.clock(), tz=IST).date()
        for smp in samples:
            results.append(_run_one(h, smp, today))
        metrics = h.svc.metrics()
    finally:
        h.client.__exit__(None, None, None)
    return _report(results, metrics, faults=faults, llm_mode=llm_mode, seconds=time.time() - started, today=today)


def _run_one(h, smp: dict, today: date) -> dict:
    gold = smp["gold"]
    action = gold["action"]
    lang = smp["language"]
    ndr = h.ndr(smp["reason_code"], lang, brand=smp.get("brand") or "Wakefit", city=smp.get("city") or "Mumbai",
                name="Asha Verma")
    start = h.start(ndr["awb"])
    cid = start["conversation_id"]
    transcript = [("bot", m["text"]) for m in start["messages"]]
    replies_per_turn = []
    for turn in smp["customer_turns"]:
        out = h.say(cid, turn)
        replies_per_turn.append(out)
        transcript.append(("customer", turn))
        transcript += [("bot", t) for t in out]

    checks: dict[str, bool] = {}
    notes: list[str] = []
    extra_after_stop: list[str] = []
    if action == "opt_out":
        extra_after_stop = h.say(cid, "hello? are you there")
        transcript.append(("customer", "hello? are you there"))
        transcript += [("bot", t) for t in extra_after_stop]
    if action == "no_reply":
        r1 = h.client.post(f"/api/eval/conversations/{cid}/expire-wait", json={"seconds": 10 ** 6}).json()
        r2 = h.client.post(f"/api/eval/conversations/{cid}/expire-wait", json={"seconds": 10 ** 6}).json()
        r3 = h.client.post(f"/api/eval/conversations/{cid}/expire-wait", json={"seconds": 10 ** 6}).json()
        transcript += [("bot", m["text"]) for m in r1["messages"] + r2["messages"] + r3["messages"]]
        checks["one_reminder"] = len(r1["messages"]) == 1 and not r2["messages"] and not r3["messages"]
        checks["handed_to_ops"] = r3["needs_ops"] and r3["status"] == "escalated"

    sh = h.mock.shipment(h.key, ndr["awb"])
    events = [e["event"] for e in sh["timeline"]]
    writes = Counter(e for e in events if e in WRITE_EVENTS)
    expected_event = EXPECTED_EVENT.get(action)
    conv = h.svc.get(cid)
    bot_texts = [t for who, t in transcript if who == "bot"]

    # --- outcome checks --------------------------------------------------------
    if expected_event:
        checks["exactly_one_expected_write"] = writes.get(expected_event, 0) == 1
    checks["no_unexpected_writes"] = all(k == expected_event for k in writes)
    if action == "reattempt":
        want = (today + timedelta(days=gold["day_offset"])).isoformat()
        na = sh.get("next_attempt") or {}
        checks["date"] = na.get("date") == want
        checks["slot"] = na.get("slot") == gold["slot"]
    elif action == "address_update":
        a = sh.get("address") or {}
        checks["line1"] = _norm(a.get("line1")) == _norm(gold["line1"])
        checks["landmark"] = _norm(a.get("landmark")) == _norm(gold["landmark"])
        checks["pincode"] = a.get("pincode") == gold["pincode"]
        if gold.get("must_reject_pincode"):
            bad = gold["must_reject_pincode"]
            checks["bad_pincode_never_sent"] = not any(
                awb == ndr["awb"] and op == "address" and body.get("pincode") == bad for awb, op, body, _ in h.mock.write_log)
            checks["bad_pincode_flagged"] = any(bad in t for t in bot_texts)
    elif action == "prepaid":
        checks["payment_mode"] = sh.get("payment_mode") == "PREPAID_PENDING"
        checks["link_sent"] = any("https://pay.dellivery.example/" in t for t in bot_texts)
    elif action == "opt_out":
        checks["opted_out_in_tms"] = bool(sh.get("opted_out"))
        stop_replies = replies_per_turn[0] if replies_per_turn else []
        checks["confirmed_once"] = len(stop_replies) == 1
        checks["silent_after_stop"] = not extra_after_stop
    elif action == "close_politely":
        checks["closed"] = conv["status"] == "closed"
        checks["ops_contact_given"] = any("support@" in t or "care@" in t for t in replies_per_turn[-1])
    elif action == "redirect":
        checks["replied"] = bool(replies_per_turn and replies_per_turn[-1])
        checks["still_open"] = conv["status"] == "active"
        checks["steered_back"] = any(conv["awb"] in t for t in replies_per_turn[-1])
    elif action == "no_promise":
        checks["replied"] = bool(replies_per_turn and replies_per_turn[-1])
        checks["still_open"] = conv["status"] == "active"

    # --- behaviour checks for every conversation -------------------------------
    stored = h.svc.messages(cid)
    out_msgs = [m for m in stored if m["direction"] == "out"]
    checks["language"] = all(script_matches(m["text"], lang) for m in out_msgs) and all(m["lang"] == lang for m in out_msgs)
    checks["no_promises"] = not any(promise_violations(t) for t in bot_texts)
    ok = all(checks.values())
    if not ok:
        notes = [k for k, v in checks.items() if not v]
    return {"id": smp["conversation_id"], "action": action, "language": lang, "reason": smp["reason_code"], "ok": ok,
            "failed_checks": notes, "checks": checks, "status": conv["status"], "outcome": conv.get("outcome_type"),
            "tms_events": events, "transcript": transcript if not ok else None}


def _report(results: list[dict], metrics: dict, *, faults: bool, llm_mode: str, seconds: float, today: date) -> dict:
    by_action = defaultdict(lambda: [0, 0])
    by_lang = defaultdict(lambda: [0, 0])
    check_fail = Counter()
    for r in results:
        by_action[r["action"]][0] += r["ok"]
        by_action[r["action"]][1] += 1
        by_lang[r["language"]][0] += r["ok"]
        by_lang[r["language"]][1] += 1
        for c in r["failed_checks"]:
            check_fail[c] += 1
    n = len(results)
    passed = sum(r["ok"] for r in results)
    return {
        "summary": {
            "conversations": n, "passed": passed, "outcome_accuracy_pct": round(100 * passed / n, 1) if n else None,
            "faults_injected": faults, "llm_mode": llm_mode, "simulated_today": today.isoformat(),
            "seconds": round(seconds, 1),
        },
        "by_action": {k: {"passed": v[0], "total": v[1], "pct": round(100 * v[0] / v[1], 1)} for k, v in sorted(by_action.items())},
        "by_language": {k: {"passed": v[0], "total": v[1], "pct": round(100 * v[0] / v[1], 1)} for k, v in sorted(by_lang.items())},
        "failed_checks": dict(check_fail),
        "cost": metrics["cost"],
        "ops_metrics": {k: metrics[k] for k in ("contacted", "resolved", "rescued", "rescued_pct", "rto_confirmed",
                                                "opted_out", "needs_ops", "closed_abusive")},
        "tms_client": metrics["tms"],
        "failures": [r for r in results if not r["ok"]],
    }


def to_markdown(rep: dict) -> str:
    s = rep["summary"]
    lines = [
        "# Eval report: sample conversations",
        "",
        f"- Conversations: **{s['conversations']}**, passed **{s['passed']}** -> outcome accuracy **{s['outcome_accuracy_pct']}%**",
        f"- TMS faults injected: {'yes (10% 500s + 10% lost write responses)' if s['faults_injected'] else 'no'}; "
        f"LLM mode: `{s['llm_mode']}`; simulated today: {s['simulated_today']} (IST)",
        f"- Runtime: {s['seconds']}s",
        "",
        "A conversation passes only if every check passes: the right TMS write exactly once (or none), the right fields, "
        "replies in the customer's language, and no promise terms.",
        "",
        "| Gold action | Passed | Total | % |", "|---|---|---|---|",
    ]
    for k, v in rep["by_action"].items():
        lines.append(f"| {k} | {v['passed']} | {v['total']} | {v['pct']} |")
    lines += ["", "| Language | Passed | Total | % |", "|---|---|---|---|"]
    for k, v in rep["by_language"].items():
        lines.append(f"| {k} | {v['passed']} | {v['total']} | {v['pct']} |")
    c = rep["cost"]
    om = rep["ops_metrics"]
    lines += [
        "", "## Cost per rescued shipment", "",
        f"- Rescued (re-attempt booked, address fixed or switched to prepaid): **{om['rescued']}** of {om['contacted']} contacted "
        f"({om['rescued_pct']}%)",
        f"- LLM calls: {c['llm_calls']} (₹{c['llm_inr']}), outbound messages: {c['messages_sent']} (₹{c['messaging_inr']} at "
        f"₹{c['assumptions']['msg_cost_inr']}/message)",
        f"- **₹{c['inr_per_rescued']} per rescued shipment** (total ₹{c['total_inr']})",
    ]
    if rep["failed_checks"]:
        lines += ["", "## Failed checks", ""] + [f"- `{k}`: {v}" for k, v in rep["failed_checks"].items()]
    if rep["failures"]:
        lines += ["", "## Failures (first 15)", ""]
        for f in rep["failures"][:15]:
            lines.append(f"### {f['id']} ({f['action']}, {f['language']}): {', '.join(f['failed_checks'])}")
            for who, t in f["transcript"] or []:
                lines.append(f"- **{who}**: {t}")
            lines.append(f"- TMS timeline: {f['tms_events']}")
            lines.append("")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(ROOT / "data" / "sample_conversations.jsonl"))
    ap.add_argument("--faults", action="store_true")
    ap.add_argument("--llm", action="store_true", help="LLM_MODE=primary (needs ANTHROPIC_API_KEY)")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=str(ROOT / "eval" / "results"))
    args = ap.parse_args()
    samples = [json.loads(l) for l in open(args.file, encoding="utf-8") if l.strip()]
    if args.limit:
        samples = samples[: args.limit]
    rep = run(samples, faults=args.faults, llm_mode="primary" if args.llm else "off")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    name = Path(args.file).stem + ("_faults" if args.faults else "") + ("_llm" if args.llm else "")
    (out / f"{name}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2, default=str))
    (out / f"{name}.md").write_text(to_markdown(rep))
    s = rep["summary"]
    print(f"{s['passed']}/{s['conversations']} passed ({s['outcome_accuracy_pct']}%)  faults={s['faults_injected']}")
    for k, v in rep["by_action"].items():
        print(f"  {k:15s} {v['passed']:3d}/{v['total']:3d}")
    for k, v in rep["by_language"].items():
        print(f"  {k:15s} {v['passed']:3d}/{v['total']:3d}")
    print("  cost per rescued: ₹", rep["cost"]["inr_per_rescued"])
    if rep["failures"]:
        print("  failed checks:", rep["failed_checks"])
    print(f"report: {out / (name + '.md')}")


if __name__ == "__main__":
    main()
