"""Read models for the ops console and the eval hooks: lists, filters, timelines, metrics."""
from __future__ import annotations

import statistics

from app.safety.pii import mask_name, mask_phone
from app.tms.client import STATS

RESCUE_OUTCOMES = ("reattempt", "address", "prepaid")


class ConsoleQueries:
    """Mixed into ``Service``; only reads ``self.db``, ``self.s`` and ``self.nlu``."""

    def messages(self, conv_id: str, after_id: int = 0) -> list[dict]:
        return self.db.query("SELECT id, direction, sender, text, template, lang, at FROM messages "
                             "WHERE conversation_id=? AND id>? ORDER BY id", (conv_id, after_id))

    def timeline(self, awb: str, tenant: str | None = None) -> list[dict]:
        if tenant:
            return self.db.query("SELECT * FROM events WHERE awb=? AND tenant=? ORDER BY id", (awb, tenant))
        return self.db.query("SELECT * FROM events WHERE awb=? ORDER BY id", (awb,))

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
        where, params = ["status != 'superseded'"], []
        for col, val in (("status", status), ("reason_code", reason), ("brand", brand), ("language", language),
                         ("outcome_type", outcome)):
            if val:
                where.append(f"{col} = ?")
                params.append(val)
        if needs_ops is not None:
            where.append("needs_ops = ?")
            params.append(int(needs_ops))
        if not include_eval:
            where.append("is_eval = 0")
        if q:
            where.append("(UPPER(awb) LIKE ? OR id LIKE ? OR UPPER(ndr_id) LIKE ?)")
            params += [f"%{q.upper()}%", f"%{q}%", f"%{q.upper()}%"]
        w = " AND ".join(where)
        total = self.db.one(f"SELECT COUNT(*) AS n FROM conversations WHERE {w}", params)["n"]
        rows = self.db.query(f"SELECT * FROM conversations WHERE {w} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                             (*params, limit, offset))
        return {"total": total, "items": [self.public_conv(r) for r in rows]}

    def metrics(self, include_eval: bool = True) -> dict:
        cond = "status != 'superseded'" + ("" if include_eval else " AND is_eval = 0")
        rows = self.db.query(f"SELECT * FROM conversations WHERE {cond}")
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

        ids = [r["id"] for r in rows]
        llm = self.db.one(f"SELECT COUNT(*) AS calls, COALESCE(SUM(cost_usd),0) AS usd, COALESCE(SUM(input_tokens),0) AS tin, "
                          f"COALESCE(SUM(output_tokens),0) AS tout FROM llm_calls WHERE conversation_id IN "
                          f"(SELECT id FROM conversations WHERE {cond})")
        msgs_out = self.db.one(f"SELECT COUNT(*) AS n FROM messages WHERE direction='out' AND conversation_id IN "
                               f"(SELECT id FROM conversations WHERE {cond})")["n"]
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
