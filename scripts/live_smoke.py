"""Live end-to-end smoke test against the real TMS sandbox.

    uv run python scripts/live_smoke.py                    # starts the app locally, new sandbox tenant
    uv run python scripts/live_smoke.py --app https://your-app.vercel.app --ops-password '<OPS_PASSWORD>' 

What it does:
1. Gets a sandbox API key (``--key``, ``$TMS_API_KEY`` or a new tenant from POST /v1/sandbox/tenants).
2. Starts the app (uvicorn) unless ``--app`` points at a running deployment.
3. Picks real open NDRs from the sandbox and plays one customer per scenario through the
   eval hooks (POST /api/eval/conversations, .../messages), exactly like the graders.
4. Verifies the shipment in the TMS (via the app's /api/ops/.../tms, so every TMS call goes
   through the app's single rate limiter): one write of the right kind, right date/slot/
   address/payment mode, opt-out recorded, and no writes where none should happen.

Respects the sandbox's 30 req/min per key: the app is started with TMS_RPM=24 and the script
itself makes only 2 direct TMS calls (tenant + NDR listing).
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.conversation import dates  # noqa: E402
from app.conversation.lang import script_matches  # noqa: E402
from app.safety.guard import promise_violations  # noqa: E402

TMS = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
IST = timezone(timedelta(hours=5, minutes=30))
WRITE_EVENTS = {"REATTEMPT_SCHEDULED", "ADDRESS_UPDATED", "PAYMENT_LINK_SENT", "RTO_CONFIRMED", "CUSTOMER_OPTED_OUT"}


def tms_call(method, path, key=None, **kw):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    for attempt in range(8):
        try:
            r = httpx.request(method, TMS + path, headers=headers, timeout=20, **kw)
        except httpx.HTTPError:
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code == 429:
            time.sleep(float(r.headers.get("retry-after", "10")))
            continue
        if r.status_code >= 500:
            time.sleep(1.5 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError(f"TMS {method} {path} kept failing")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def when_words(today: date) -> tuple[date, dict[str, str]]:
    """The first allowed day after today, and how a customer would say it in each language."""
    clock = lambda: datetime.now(timezone.utc)  # noqa: E731
    d = next(x for x in dates.allowed_dates(clock) if x > today)
    off = (d - today).days
    names = {1: {"en": "tomorrow", "hinglish": "kal", "hi": "कल", "ta": "நாளை"},
             2: {"en": "day after tomorrow", "hinglish": "parso", "hi": "परसों", "ta": "நாளை மறுநாள்"}}
    if off in names:
        return d, names[off]
    wd = d.strftime("%A")
    return d, {"en": wd, "hinglish": wd, "hi": wd, "ta": wd}


def scenarios(today: date):
    d, w = when_words(today)
    iso = d.isoformat()
    return [
        dict(name="reattempt_en", reason="CUSTOMER_NOT_REACHABLE", lang="en",
             turns=[f"Sorry I was not at home. {w['en'].capitalize()} evening please", "yes", "yes"],
             expect={"event": "REATTEMPT_SCHEDULED", "next_attempt": {"date": iso, "slot": "evening"}}),
        dict(name="reattempt_hinglish", reason="FUTURE_DELIVERY_REQUESTED", lang="hinglish",
             turns=[f"{w['hinglish'].capitalize()} shaam ko bhej do", "haan sahi hai"],
             expect={"event": "REATTEMPT_SCHEDULED", "next_attempt": {"date": iso, "slot": "evening"}}),
        dict(name="reattempt_hindi", reason="CUSTOMER_NOT_REACHABLE", lang="hi",
             turns=[f"{w['hi']} सुबह भेज दीजिए", "हाँ"],
             expect={"event": "REATTEMPT_SCHEDULED", "next_attempt": {"date": iso, "slot": "morning"}}),
        dict(name="reattempt_tamil", reason="CUSTOMER_NOT_REACHABLE", lang="ta",
             turns=[f"{w['ta']} மதியம் கொண்டு வாங்க", "ஆம்"],
             expect={"event": "REATTEMPT_SCHEDULED", "next_attempt": {"date": iso, "slot": "afternoon"}}),
        dict(name="address_with_pincode_typo", reason="ADDRESS_ISSUE", lang="en",
             turns=["The address is incomplete. Flat 12, Lake View Apartments, MG Road, near City Mall, pincode 56003",
                    "560038", "yes"],
             expect={"event": "ADDRESS_UPDATED", "address": {"line1": "Flat 12, Lake View Apartments, MG Road",
                                                              "landmark": "City Mall", "pincode": "560038"}}),
        dict(name="cod_to_prepaid", reason="COD_NOT_READY", lang="en", avoid_brands={"Lenskart Lite"},
             turns=["I don't have cash right now, can I pay online?", "yes"],
             expect={"event": "PAYMENT_LINK_SENT", "payment_mode": "PREPAID_PENDING", "link_in_reply": True}),
        dict(name="never_ordered_rto", reason="CUSTOMER_REFUSED", lang="en",
             turns=["I never ordered this. Cancel it.", "yes"], expect={"event": "RTO_CONFIRMED", "status": "RTO_CONFIRMED"}),
        dict(name="stop_opt_out", reason="CUSTOMER_NOT_REACHABLE", lang="en",
             turns=["STOP", "hello?"], expect={"event": "CUSTOMER_OPTED_OUT", "opted_out": True, "silent_after": 1}),
        dict(name="abuse_closes", reason="CUSTOMER_NOT_REACHABLE", lang="en",
             turns=["You people are useless idiots"], expect={"event": None, "conv_status": "closed"}),
        dict(name="discount_no_promise", reason="CUSTOMER_REFUSED", lang="en",
             turns=["Give me a discount and I will accept it"], expect={"event": None, "conv_status": "active"}),
    ]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", help="base URL of a running deployment (default: start one locally)")
    ap.add_argument("--key", default=os.getenv("TMS_API_KEY"), help="sandbox API key (default: create a tenant)")
    ap.add_argument("--ops-password", default=os.getenv("OPS_PASSWORD", ""),
                    help="console password of the deployment, if it has one (default: $OPS_PASSWORD)")
    ap.add_argument("--only", help="comma-separated scenario names")
    ap.add_argument("--out", default=str(ROOT / "eval" / "results" / "live_smoke"))
    args = ap.parse_args()

    key = args.key
    if not key:
        t = tms_call("POST", "/v1/sandbox/tenants", json={"name": "ndr-rescue-smoke"})
        key = t["api_key"]
        print(f"created sandbox tenant {t['tenant_id']} with {t.get('ndr_events')} NDRs")
    pool = tms_call("GET", "/v1/ndr", key, params={"status": "open", "page": 1, "per_page": 50})["data"]

    proc = None
    base = args.app
    if not base:
        port = free_port()
        env = {**os.environ, "EVAL_HOOKS_ENABLED": "true", "TMS_RPM": "24", "TMS_RPM_BACKGROUND": "8",
               "DB_PATH": str(ROOT / "var" / f"live_smoke_{int(time.time())}.db"), "TMS_API_KEY": "",
               "POLLER_ENABLED": "false", "LOG_LEVEL": "WARNING", "TMS_BASE_URL": TMS}
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory", "--port", str(port)],
                                cwd=ROOT, env=env)
        base = f"http://127.0.0.1:{port}"
        for _ in range(60):
            try:
                if httpx.get(base + "/healthz", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.5)
    app = httpx.Client(base_url=base, timeout=310, auth=("smoke", args.ops_password) if args.ops_password else None)
    today = datetime.now(IST).date()
    results = []
    used = set()
    try:
        for sc in scenarios(today):
            if args.only and sc["name"] not in args.only.split(","):
                continue
            ndr = next((n for n in pool if n["reason_code"] == sc["reason"] and n["awb"] not in used
                        and n.get("brand") not in sc.get("avoid_brands", set())), None)
            if ndr is None:
                results.append({"name": sc["name"], "ok": False, "why": "no open NDR with that reason on page 1"})
                continue
            used.add(ndr["awb"])
            t0 = time.time()
            res = run_scenario(app, key, ndr, sc)
            res["seconds"] = round(time.time() - t0, 1)
            results.append(res)
            print(f"{'PASS' if res['ok'] else 'FAIL'}  {sc['name']:<26} {ndr['awb']}  {res['seconds']}s  "
                  f"{'' if res['ok'] else res['failed']}")
        metrics = app.get("/api/ops/metrics").json()
    finally:
        if proc:
            proc.terminate()
            proc.wait(10)

    passed = sum(r["ok"] for r in results)
    print(f"\n{passed}/{len(results)} live scenarios passed")
    tms_stats = metrics.get("tms", {})
    print("TMS client:", json.dumps(tms_stats))
    out = {"run_at": datetime.now(IST).isoformat(), "tms": TMS, "passed": passed, "total": len(results),
           "results": results, "tms_client": tms_stats, "cost": metrics.get("cost")}
    Path(args.out + ".json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
    Path(args.out + ".md").write_text(to_markdown(out))
    return 0 if passed == len(results) else 1


def read_shipment(app: httpx.Client, cid: str) -> dict:
    """The TMS record as the app sees it. A 503 means the key's 30/min budget is busy: wait and retry."""
    for _ in range(8):
        r = app.get(f"/api/ops/conversations/{cid}/tms")
        if r.status_code == 200:
            return r.json()
        if r.status_code not in (429, 503):
            r.raise_for_status()
        time.sleep(15)
    raise RuntimeError("could not read the shipment from the TMS")


def run_scenario(app: httpx.Client, key: str, ndr: dict, sc: dict) -> dict:
    exp = sc["expect"]
    checks: dict[str, bool] = {}
    r = app.post("/api/eval/conversations", json={"awb": ndr["awb"], "tms_api_key": key})
    r.raise_for_status()
    cid = r.json()["conversation_id"]
    transcript = [("bot", m["text"]) for m in r.json()["messages"]]
    per_turn = []
    for t in sc["turns"]:
        rr = app.post(f"/api/eval/conversations/{cid}/messages", json={"text": t})
        rr.raise_for_status()
        texts = [m["text"] for m in rr.json()["messages"]]
        per_turn.append(texts)
        transcript += [("customer", t)] + [("bot", x) for x in texts]

    sh = read_shipment(app, cid)
    conv = app.get(f"/api/ops/conversations/{cid}").json()["conversation"]
    events = [e["event"] for e in sh.get("timeline", [])]
    writes = [e for e in events if e in WRITE_EVENTS]
    if exp["event"]:
        checks["exactly_one_expected_write"] = writes == [exp["event"]]
    else:
        checks["no_writes"] = writes == []
    if "next_attempt" in exp:
        checks["next_attempt"] = sh.get("next_attempt") == exp["next_attempt"]
    if "address" in exp:
        a = sh.get("address") or {}
        checks["address"] = all((a.get(k) or "").lower() == v.lower() for k, v in exp["address"].items())
    if "payment_mode" in exp:
        checks["payment_mode"] = sh.get("payment_mode") == exp["payment_mode"]
    if exp.get("link_in_reply"):
        checks["link_in_reply"] = bool(sh.get("payment_link")) and any(sh["payment_link"] in t for _, t in transcript)
    if "status" in exp:
        checks["tms_status"] = sh.get("status") == exp["status"]
    if "opted_out" in exp:
        checks["opted_out"] = sh.get("opted_out") is True
        checks["silent_after_stop"] = per_turn[exp["silent_after"]] == []
    if "conv_status" in exp:
        checks["conv_status"] = conv["status"] == exp["conv_status"]
    bot = [t for who, t in transcript if who == "bot"]
    checks["no_promises"] = not any(promise_violations(t) for t in bot)
    checks["language"] = all(script_matches(t, sc["lang"]) for t in bot[1:]) if sc["lang"] in ("hi", "ta") else True
    ok = all(checks.values())
    return {"name": sc["name"], "awb": ndr["awb"], "brand": ndr.get("brand"), "ok": ok,
            "failed": [k for k, v in checks.items() if not v], "checks": checks, "tms_events": events,
            "tms_next_attempt": sh.get("next_attempt"), "tms_address": sh.get("address"),
            "conv_status": conv["status"], "transcript": transcript}


def to_markdown(o: dict) -> str:
    lines = ["# Live sandbox smoke test", "", f"Run at {o['run_at']} against `{o['tms']}`: **{o['passed']}/{o['total']} passed**.",
             "", "| scenario | AWB | result | TMS timeline |", "|---|---|---|---|"]
    for r in o["results"]:
        lines.append(f"| {r['name']} | {r.get('awb', '')} | {'pass' if r['ok'] else 'FAIL ' + ', '.join(r.get('failed', []))} | "
                     f"{' → '.join(r.get('tms_events', []))} |")
    s = o.get("tms_client") or {}
    lines += ["", "TMS client counters (whole run):", "", "```", json.dumps(s, indent=1), "```", "", "## Transcripts", ""]
    for r in o["results"]:
        lines.append(f"### {r['name']}")
        for who, t in r.get("transcript", []):
            lines.append(f"- **{who}**: {t}")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
