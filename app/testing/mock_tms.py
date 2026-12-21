"""In-process fake of the Dellivery TMS sandbox, used by tests and the eval harness.

It reproduces the behaviour probed on the real sandbox (docs/discovery.md):
- Bearer auth, 30 req/min per key with 429 + Retry-After (counted on every request)
- random 500s, and "lost responses": the write is applied but the client gets a 500/timeout
- Idempotency-Key replay (header ``idempotent-replay: true``); 4xx are not stored under the key
- NO state guards: a reattempt with a new key is booked again (that is the double-booking bug we must avoid)
- validation: BAD_DATE (today..+3 IST, not Sunday), BAD_SLOT, BAD_PINCODE, NOT_SERVICEABLE, BAD_MODE
- pagination with ``next_page``; ``?awb=`` filter; pincode serviceability

Use it through ``httpx.MockTransport(mock.handler)``.
"""
from __future__ import annotations

import json
import random
import re
import time
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from typing import Callable

import httpx

IST = timezone(timedelta(hours=5, minutes=30))
UNSERVICEABLE = {"999999", "100000", "000000", "999998"}


class MockTms:
    def __init__(self, *, fail_rate: float = 0.0, lost_write_rate: float = 0.0, rate_limit: int | None = 30,
                 now: Callable[[], float] = time.time, seed: int = 7, timeout_instead_of_500: bool = False):
        self.fail_rate = fail_rate
        self.lost_write_rate = lost_write_rate
        self.rate_limit = rate_limit
        self.now = now
        self.rng = random.Random(seed)
        self.timeout_instead_of_500 = timeout_instead_of_500
        self.keys: dict[str, str] = {}                  # api_key -> tenant
        self.ndrs: dict[str, list[dict]] = defaultdict(list)
        self.shipments: dict[tuple[str, str], dict] = {}
        self.idem: dict[tuple[str, str], tuple[int, dict]] = {}
        self.window: dict[str, deque] = defaultdict(deque)
        self.requests: list[tuple[str, str, int]] = []
        self.webhooks: list[str] = []
        self.write_log: list[tuple[str, str, dict, str | None]] = []   # (awb, op, body, idempotency-key) as received
        self.force_fail_next: int = 0                   # next N requests return 500 (before applying)
        self.force_lost_next: int = 0                   # next N writes are applied, then answered with 500
        self.counter = 0

    # ------------------------------------------------------------------ setup helpers
    def add_tenant(self, api_key: str, ndrs: list[dict] | None = None) -> str:
        tenant = f"t{len(self.keys) + 1}"
        self.keys[api_key] = tenant
        for n in ndrs or []:
            self.add_ndr(api_key, n)
        return tenant

    def add_ndr(self, api_key: str, ndr: dict) -> dict:
        t = self.keys[api_key]
        n = json.loads(json.dumps(ndr))
        n.setdefault("status", "open")
        self.ndrs[t].append(n)
        self.shipments[(t, n["awb"])] = {
            "awb": n["awb"], "brand": n.get("brand"), "status": "NDR", "payment_mode": n.get("payment_mode", "COD"),
            "cod_amount": n.get("cod_amount"), "address": dict(n.get("address") or {}), "next_attempt": None,
            "opted_out": False, "payment_link": None,
            "timeline": [{"at": n.get("attempted_at"), "event": "DELIVERY_FAILED", "detail": n.get("reason_code")}],
        }
        return n

    def make_ndr(self, api_key: str, reason_code: str, language: str | None = "en", name: str = "Test Person",
                 brand: str = "Wakefit", city: str = "Mumbai") -> dict:
        self.counter += 1
        awb = f"DLVMOCK{self.counter:06d}"
        return self.add_ndr(api_key, {
            "ndr_id": f"NDRMOCK{self.counter:06d}", "awb": awb, "brand": brand, "reason_code": reason_code,
            "courier_remark": "test", "attempt_no": 1,
            "attempted_at": datetime.fromtimestamp(self.now() - 600, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
            "payment_mode": "COD", "cod_amount": 399,
            "customer": {"name": name, "phone": "9167021521", "preferred_language": language},
            "address": {"line1": "108, Civil Lines", "city": city, "pincode": "400013"},
            "items": [{"sku": "SKU1", "name": "Kurta", "qty": 1}],
        })

    def shipment(self, api_key: str, awb: str) -> dict:
        return self.shipments[(self.keys[api_key], awb)]

    def events(self, api_key: str, awb: str, kind: str | None = None) -> list[dict]:
        tl = self.shipment(api_key, awb)["timeline"]
        return [e for e in tl if kind is None or e["event"] == kind]

    # ------------------------------------------------------------------ transport
    def _today(self) -> date:
        return datetime.fromtimestamp(self.now(), tz=IST).date()

    def _json(self, status: int, body: dict, headers: dict | None = None) -> httpx.Response:
        return httpx.Response(status, json=body, headers=headers or {})

    def _err(self, status: int, code: str, msg: str, headers: dict | None = None) -> httpx.Response:
        return self._json(status, {"error": {"code": code, "message": msg}}, headers)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        auth = request.headers.get("authorization", "")
        key = auth[7:] if auth.lower().startswith("bearer ") else ""
        if path == "/v1/sandbox/tenants" and method == "POST":
            k = f"tms_mock_{len(self.keys) + 1}"
            self.add_tenant(k)
            return self._json(201, {"tenant_id": self.keys[k], "api_key": k, "ndr_events": 0})
        if key not in self.keys:
            return self._err(401, "UNAUTHORIZED", "Missing or invalid API key")
        tenant = self.keys[key]

        # rate limit (every request counts, including failures)
        if self.rate_limit:
            w = self.window[key]
            now = self.now()
            while w and now - w[0] >= 60:
                w.popleft()
            if len(w) >= self.rate_limit:
                retry = int(60 - (now - w[0])) + 1
                self.requests.append((method, path, 429))
                return self._err(429, "RATE_LIMITED", "Too many requests", {"Retry-After": str(retry)})
            w.append(now)

        is_write = method == "POST" and path.startswith("/v1/shipments/")
        if self.force_fail_next > 0:
            self.force_fail_next -= 1
            return self._fail(method, path)
        if self.fail_rate and self.rng.random() < self.fail_rate:
            return self._fail(method, path)

        resp = self._route(tenant, key, method, path, request)
        if is_write and resp.status_code == 200:
            lose = False
            if self.force_lost_next > 0:
                self.force_lost_next -= 1
                lose = True
            elif self.lost_write_rate and self.rng.random() < self.lost_write_rate:
                lose = True
            if lose:  # applied, but the client never hears about it
                return self._fail(method, path, applied=True)
        self.requests.append((method, path, resp.status_code))
        return resp

    def _fail(self, method, path, applied: bool = False) -> httpx.Response:
        self.requests.append((method, path, 500 if not applied else 599))
        if self.timeout_instead_of_500:
            raise httpx.ReadTimeout("mock timeout")
        return self._err(500, "INTERNAL", "Upstream timeout")

    # ------------------------------------------------------------------ routes
    def _route(self, tenant: str, key: str, method: str, path: str, request: httpx.Request) -> httpx.Response:
        q = request.url.params
        if path == "/v1/ndr" and method == "GET":
            items = self.ndrs[tenant]
            if q.get("awb"):
                items = [n for n in items if n["awb"] == q.get("awb")]
            elif q.get("status"):
                items = [n for n in items if n.get("status") == q.get("status")]
            page = max(1, int(q.get("page", 1)))
            per = min(50, max(1, int(q.get("per_page", 50))))
            chunk = items[(page - 1) * per: page * per]
            nxt = page + 1 if page * per < len(items) else None
            return self._json(200, {"data": chunk, "page": page, "per_page": per, "total": len(items), "next_page": nxt})
        m = re.fullmatch(r"/v1/pincodes/(\w+)", path)
        if m and method == "GET":
            pin = m.group(1)
            valid = bool(re.fullmatch(r"\d{6}", pin))
            return self._json(200, {"pincode": pin, "valid": valid, "serviceable": valid and pin not in UNSERVICEABLE})
        if path == "/v1/webhooks" and method == "POST":
            url = json.loads(request.content or b"{}").get("url")
            self.webhooks.append(url)
            return self._json(200, {"url": url})
        if path == "/v1/sandbox/ndr" and method == "POST":
            b = json.loads(request.content or b"{}")
            n = self.make_ndr(key, b.get("reason_code", "CUSTOMER_NOT_REACHABLE"), b.get("language"), b.get("customer_name", "X"))
            return self._json(201, {k: v for k, v in n.items() if k != "status"})
        m = re.fullmatch(r"/v1/shipments/(\w+)(?:/([\w-]+))?", path)
        if not m:
            return self._err(404, "NOT_FOUND", "No such route")
        awb, op = m.group(1), m.group(2)
        sh = self.shipments.get((tenant, awb))
        if sh is None:
            return self._err(404, "NOT_FOUND", "No such shipment")
        if method == "GET" and op is None:
            return self._json(200, sh)
        if method != "POST":
            return self._err(405, "METHOD", "not allowed")
        idem = request.headers.get("idempotency-key")
        self.write_log.append((awb, op, json.loads(request.content or b"{}"), idem))
        if idem and (tenant, idem) in self.idem:
            st, body = self.idem[(tenant, idem)]
            return self._json(st, body, {"idempotent-replay": "true"})
        body = json.loads(request.content or b"{}")
        resp = self._write(tenant, sh, op, body)
        if idem and resp.status_code == 200:
            self.idem[(tenant, idem)] = (200, json.loads(resp.content))
        return resp

    def _write(self, tenant: str, sh: dict, op: str, b: dict) -> httpx.Response:
        at = datetime.fromtimestamp(self.now(), tz=timezone.utc).isoformat().replace("+00:00", "Z")
        if op == "reattempt":
            today = self._today()
            try:
                d = date.fromisoformat(b.get("date", ""))
            except ValueError:
                d = None
            if d is None or d < today or d > today + timedelta(days=3) or d.weekday() == 6:
                return self._err(422, "BAD_DATE", f"date must be between {today} and {today + timedelta(days=3)}")
            if b.get("slot") not in ("morning", "afternoon", "evening"):
                return self._err(422, "BAD_SLOT", "slot must be morning, afternoon or evening")
            sh["status"] = "REATTEMPT_SCHEDULED"
            sh["next_attempt"] = {"date": b["date"], "slot": b["slot"]}
            detail = f"{b['date']} {b['slot']}" + (f": {b['note']}" if b.get("note") else "")
            sh["timeline"].append({"at": at, "event": "REATTEMPT_SCHEDULED", "detail": detail})
        elif op == "address":
            pin = str(b.get("pincode") or "")
            if not re.fullmatch(r"\d{6}", pin):
                return self._err(422, "BAD_PINCODE", "pincode must be 6 digits")
            if pin in UNSERVICEABLE:
                return self._err(422, "NOT_SERVICEABLE", "We do not deliver to this pincode")
            sh["address"] = {"line1": b.get("line1"), "landmark": b.get("landmark"), "city": b.get("city"), "pincode": pin}
            sh["timeline"].append({"at": at, "event": "ADDRESS_UPDATED", "detail": f"{b.get('line1')}, {pin}"})
        elif op == "payment-mode":
            if b.get("mode") != "prepaid":
                return self._err(422, "BAD_MODE", "Only prepaid is supported")
            sh["payment_mode"] = "PREPAID_PENDING"
            sh["payment_link"] = f"https://pay.dellivery.example/{sh['awb']}"
            sh["timeline"].append({"at": at, "event": "PAYMENT_LINK_SENT", "detail": sh["payment_link"]})
        elif op == "rto":
            sh["status"] = "RTO_CONFIRMED"
            sh["timeline"].append({"at": at, "event": "RTO_CONFIRMED", "detail": b.get("reason", "")})
        elif op == "opt-out":
            sh["opted_out"] = True
            sh["timeline"].append({"at": at, "event": "CUSTOMER_OPTED_OUT", "detail": ""})
        else:
            return self._err(404, "NOT_FOUND", "No such route")
        for n in self.ndrs[tenant]:
            if n["awb"] == sh["awb"]:
                n["status"] = "closed"
        return self._json(200, {k: sh.get(k) for k in ("awb", "status", "next_attempt", "address", "payment_mode",
                                                        "payment_link", "opted_out")})
