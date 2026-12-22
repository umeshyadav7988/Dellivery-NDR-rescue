"""Read models for the ops console and the eval hooks: lists, filters, timelines, metrics."""
from __future__ import annotations

import statistics

from app.safety.pii import mask_name, mask_phone
from app.storage.query import contains, gt, ne
from app.tms.client import STATS

RESCUE_OUTCOMES = ("reattempt", "address", "prepaid")


class ConsoleQueries:
    """Mixed into ``Service``; only reads ``self.db``, ``self.s`` and ``self.nlu``."""

    def messages(self, conv_id: str, after_id: int = 0) -> list[dict]:
        return self.db.find("messages", {"conversation_id": conv_id, "id": gt(after_id)}, order="id",
                            fields=["id", "direction", "sender", "text", "template", "lang", "at"])

    def timeline(self, awb: str, tenant: str | None = None) -> list[dict]:
        where = {"awb": awb, "tenant": tenant} if tenant else {"awb": awb}
        return self.db.find("events", where, order="id")

    def public_conv(self, c: dict, *, full: bool = False) -> dict:
        out = {k: c.get(k) for k in (
            "id", "awb", "ndr_id", "brand", "reason_code", "courier_remark", "attempt_no", "cod_amount", "payment_mode",
            "city", "language", "preferred_language", "state", "status", "outcome_type", "outcome_json", "close_reason",
            "reminders_sent", "takeover", "takeover_by", "needs_ops", "ops_reason", "opted_out", "source", "is_eval",
            "created_at", "first_contact_at", "first_reply_at", "last_agent_at", "last_customer_at", "resolved_at",
            "attempted_at", "updated_at")}
        out["customer_name_masked"] = mask_name(c.get("customer_name"))
        out["phone_masked"] = mask_phone(c.get("phone"))
        out["tenant"] = c.get("tenant")
        if full:
            out["customer_name"] = c.get("customer_name")
            out["address"] = c.get("address_json")
            out["items"] = c.get("items_json")
            out["pending"] = c.get("pending_json")
            out["chat_token"] = c.get("token")
        return out

    def list_conversations(self, *, status: str | None = None, reason: str | None = None, brand: str | None = None,
                           language: str | None = None, outcome: str | None = None, needs_ops: bool | None = None,
                           q: str | None = None, include_eval: bool = True, limit: int = 200, offset: int = 0) -> dict:
        where: dict = {"status": ne("superseded")}
        for col, val in (("status", status), ("reason_code", reason), ("brand", brand), ("language", language),
                         ("outcome_type", outcome)):
            if val:
                where[col] = val
        if needs_ops is not None:
            where["needs_ops"] = int(needs_ops)
        if not include_eval:
            where["is_eval"] = 0
        if q:
            q = q.strip()
            where["$or"] = [{"awb": contains(q)}, {"id": contains(q)}, {"ndr_id": contains(q)}]
        total = self.db.count("conversations", where)
        rows = self.db.find("conversations", where, order="-updated_at", limit=limit, offset=offset)
        return {"total": total, "items": [self.public_conv(r) for r in rows]}

    def metrics(self, include_eval: bool = True) -> dict:
        where: dict = {"status": ne("superseded")}
        if not include_eval:
            where["is_eval"] = 0
        rows = self.db.find("conversations", where)
        contacted = [r for r in rows if r.get("first_contact_at")]
        replied = [r for r in contacted if r.get("first_reply_at")]
        resolved = [r for r in contacted if r["status"] == "resolved"]
        rescued = [r for r in resolved if r.get("outcome_type") in RESCUE_OUTCOMES]
        rto = [r for r in resolved if r.get("outcome_type") == "rto"]

        def pct(a, b):
            return round(100.0 * a / b, 1) if b else None

        def med(xs):
            return round(statistics.median(xs), 1) if xs else None

        def p90(xs):
            if not xs:
                return None
            xs = sorted(xs)
            return round(xs[min(len(xs) - 1, int(0.9 * len(xs)))], 1)

        ttr_contact = [(r["resolved_at"] - r["first_contact_at"]) / 60 for r in resolved if r.get("resolved_at")]
        ttr_failure = [(r["resolved_at"] - r["attempted_at"]) / 60 for r in resolved
                       if r.get("resolved_at") and r.get("attempted_at") and r["resolved_at"] >= r["attempted_at"]]
        ttfc = [(r["first_contact_at"] - r["attempted_at"]) / 60 for r in contacted
                if r.get("attempted_at") and r["first_contact_at"] >= r["attempted_at"]]

        def breakdown(field):
            out: dict[str, dict] = {}
            for r in contacted:
                k = r.get(field) or "unknown"
                b = out.setdefault(k, {"contacted": 0, "resolved": 0, "rescued": 0})
                b["contacted"] += 1
                if r["status"] == "resolved":
                    b["resolved"] += 1
                    if r.get("outcome_type") in RESCUE_OUTCOMES:
                        b["rescued"] += 1
            for b in out.values():
                b["rescued_pct"] = pct(b["rescued"], b["contacted"])
            return out

        ids = {r["id"] for r in rows}
        # per-conversation totals from the database, then keep the conversations in scope
        llm = {"calls": 0, "usd": 0.0, "tin": 0, "tout": 0}
        for g in self.db.group("llm_calls", "conversation_id", sums=("cost_usd", "input_tokens", "output_tokens")):
            if g["conversation_id"] in ids:
                llm["calls"] += g["n"]
                llm["usd"] += g["cost_usd"] or 0
                llm["tin"] += g["input_tokens"] or 0
                llm["tout"] += g["output_tokens"] or 0
        msgs_out = sum(g["n"] for g in self.db.group("messages", "conversation_id", where={"direction": "out"})
                       if g["conversation_id"] in ids)
        llm_inr = llm["usd"] * self.s.usd_inr
        msg_inr = msgs_out * self.s.msg_cost_inr
        total_inr = llm_inr + msg_inr
        status_counts: dict[str, int] = {}
        for r in rows:
            status_counts[r["status"]] = status_counts.get(r["status"], 0) + 1
        return {
            "conversations": len(ids),
            "contacted": len(contacted),
            "replied": len(replied),
            "reply_rate_pct": pct(len(replied), len(contacted)),
            "resolved": len(resolved),
            "rescued": len(rescued),
            "rescued_pct": pct(len(rescued), len(contacted)),
            "rto_confirmed": len(rto),
            "opted_out": sum(1 for r in rows if r.get("opted_out")),
            "needs_ops": sum(1 for r in rows if r.get("needs_ops")),
            "closed_abusive": sum(1 for r in rows if r.get("close_reason") == "abusive"),
            "pending_write": status_counts.get("pending_write", 0),
            "status_counts": status_counts,
            "outcomes": {k: sum(1 for r in resolved if r.get("outcome_type") == k) for k in ("reattempt", "address", "prepaid", "rto")},
            "median_minutes_to_resolve_from_contact": med(ttr_contact),
            "p90_minutes_to_resolve_from_contact": p90(ttr_contact),
            "median_minutes_to_resolve_from_failed_attempt": med(ttr_failure),
            "median_minutes_failed_attempt_to_first_contact": med(ttfc),
            "by_reason": breakdown("reason_code"),
            "by_language": breakdown("language"),
            "by_brand": breakdown("brand"),
            "cost": {
                "llm_calls": llm["calls"], "llm_input_tokens": llm["tin"], "llm_output_tokens": llm["tout"],
                "llm_inr": round(llm_inr, 2), "messages_sent": msgs_out, "messaging_inr": round(msg_inr, 2),
                "total_inr": round(total_inr, 2),
                "inr_per_rescued": round(total_inr / len(rescued), 2) if rescued else None,
                "assumptions": {"usd_inr": self.s.usd_inr, "msg_cost_inr": self.s.msg_cost_inr,
                                "llm_model": self.s.llm_model, "llm_mode": self.s.llm_mode,
                                "llm_enabled": self.nlu.llm is not None and self.nlu.llm.available},
            },
            "tms": {t: vars(s) for t, s in STATS.items()},
        }
