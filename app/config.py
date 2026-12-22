"""Runtime settings, all from environment variables (12-factor).

Every knob that ops or the FDE might want to change at the pilot site lives here,
so behaviour can be tuned per deployment without a code change.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    v = os.getenv(name)
    return int(v) if v not in (None, "") else default


def _float(name: str, default: float) -> float:
    v = os.getenv(name)
    return float(v) if v not in (None, "") else default


# Vercel sets VERCEL=1 in its build and runtime. Serverless means: no local disk that survives,
# no always-on background loop, and several instances may serve the same conversation.
ON_VERCEL = os.getenv("VERCEL") == "1"


@dataclass
class Settings:
    # --- TMS -----------------------------------------------------------------
    tms_base_url: str = field(default_factory=lambda: os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/"))
    # Key of the tenant this deployment serves (poller, webhook, ops console demo NDRs).
    # Eval conversations bring their own key per request.
    tms_api_key: str = field(default_factory=lambda: os.getenv("TMS_API_KEY", ""))
    # The sandbox allows 30 req/min per key. We stay under it and keep headroom for others using the key.
    tms_rpm: int = field(default_factory=lambda: _int("TMS_RPM", 27))
    # Background work (poller, retries) may only use this many of the per-minute slots,
    # so live conversations never queue behind a sweep.
    tms_rpm_background: int = field(default_factory=lambda: _int("TMS_RPM_BACKGROUND", 15))
    tms_timeout_s: float = field(default_factory=lambda: _float("TMS_TIMEOUT_S", 10.0))
    tms_max_attempts: int = field(default_factory=lambda: _int("TMS_MAX_ATTEMPTS", 7))
    tms_backoff_base_s: float = field(default_factory=lambda: _float("TMS_BACKOFF_BASE_S", 0.4))
    tms_backoff_cap_s: float = field(default_factory=lambda: _float("TMS_BACKOFF_CAP_S", 8.0))
    # How long a customer-facing turn may wait on the TMS (incl. rate-limit waits) before
    # the write is handed to the background retrier.
    tms_inline_deadline_s: float = field(default_factory=lambda: _float("TMS_INLINE_DEADLINE_S", 100.0))

    # --- Storage -------------------------------------------------------------
    # MongoDB (e.g. Atlas) when set: required on Vercel, where every instance must see the same data.
    # Vercel's MongoDB Atlas integration sets MONGODB_URI for you.
    mongodb_uri: str = field(default_factory=lambda: os.getenv("MONGODB_URI", "").strip())
    mongodb_db: str = field(default_factory=lambda: os.getenv("MONGODB_DB", "ndr_rescue").strip() or "ndr_rescue")
    # SQLite file used when MONGODB_URI is empty (local runs). On Vercel only /tmp is writable,
    # and it is per instance: fine for a quick look, not for real use.
    db_path: str = field(default_factory=lambda: os.getenv(
        "DB_PATH", "/tmp/ndr_rescue.db" if ON_VERCEL else str(ROOT / "var" / "ndr_rescue.db")))
    brands_file: str = field(default_factory=lambda: os.getenv("BRANDS_FILE", str(ROOT / "config" / "brands.yaml")))

    # --- Agent behaviour -----------------------------------------------------
    reminder_after_s: int = field(default_factory=lambda: _int("REMINDER_AFTER_S", 2 * 3600))
    handoff_after_reminder_s: int = field(default_factory=lambda: _int("HANDOFF_AFTER_REMINDER_S", 2 * 3600))
    # Eval conversations use short timers so the reminder path can be exercised in a test run.
    eval_reminder_after_s: int = field(default_factory=lambda: _int("EVAL_REMINDER_AFTER_S", 120))
    eval_handoff_after_reminder_s: int = field(default_factory=lambda: _int("EVAL_HANDOFF_AFTER_REMINDER_S", 180))
    quiet_hours_start: int = field(default_factory=lambda: _int("QUIET_HOURS_START", 21))  # IST hour
    quiet_hours_end: int = field(default_factory=lambda: _int("QUIET_HOURS_END", 8))
    max_unclear_turns: int = field(default_factory=lambda: _int("MAX_UNCLEAR_TURNS", 3))
    scheduler_tick_s: float = field(default_factory=lambda: _float("SCHEDULER_TICK_S", 15.0))

    # --- LLM (optional) ------------------------------------------------------
    # off | fallback (rules first, LLM for what rules can't parse) | primary (LLM first, rules as guard)
    llm_mode: str = field(default_factory=lambda: os.getenv("LLM_MODE", "fallback"))
    llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", "claude-opus-5-5"))
    llm_timeout_s: float = field(default_factory=lambda: _float("LLM_TIMEOUT_S", 20.0))
    # USD per million tokens for cost tracking (input, output). Defaults: Claude Opus 5.5 list price.
    llm_price_in_per_mtok: float = field(default_factory=lambda: _float("LLM_PRICE_IN_PER_MTOK", 4.0))
    llm_price_out_per_mtok: float = field(default_factory=lambda: _float("LLM_PRICE_OUT_PER_MTOK", 20.0))
    usd_inr: float = field(default_factory=lambda: _float("USD_INR", 88.0))
    # Assumed cost of one outbound WhatsApp message (Meta utility template, India). Used in cost per rescue.
    msg_cost_inr: float = field(default_factory=lambda: _float("MSG_COST_INR", 0.12))

    # --- Ingestion -----------------------------------------------------------
    poller_enabled: bool = field(default_factory=lambda: _bool("POLLER_ENABLED", False))
    poll_interval_s: int = field(default_factory=lambda: _int("POLL_INTERVAL_S", 300))
    poll_max_new_per_cycle: int = field(default_factory=lambda: _int("POLL_MAX_NEW_PER_CYCLE", 25))
    public_base_url: str = field(default_factory=lambda: os.getenv("PUBLIC_BASE_URL", "").rstrip("/"))
    webhook_register: bool = field(default_factory=lambda: _bool("WEBHOOK_REGISTER", False))
    webhook_secret: str = field(default_factory=lambda: os.getenv("WEBHOOK_SECRET", ""))

    # --- Surfaces ------------------------------------------------------------
    eval_hooks_enabled: bool = field(default_factory=lambda: _bool("EVAL_HOOKS_ENABLED", False))
    ops_password: str = field(default_factory=lambda: os.getenv("OPS_PASSWORD", ""))
    # In-process scheduler loop (reminders, hand-offs, write retries, polling). Off on serverless,
    # where the same work runs from /api/cron/tick and opportunistically on incoming requests.
    background_enabled: bool = field(default_factory=lambda: _bool("BACKGROUND_ENABLED", not ON_VERCEL))
    # Run the scheduler inline on incoming requests, at most once per this many seconds (0 = never).
    opportunistic_tick_s: float = field(default_factory=lambda: _float("OPPORTUNISTIC_TICK_S", 20.0 if ON_VERCEL else 0.0))
    # Secret for /api/cron/tick (Vercel Cron sends "Authorization: Bearer $CRON_SECRET").
    cron_secret: str = field(default_factory=lambda: os.getenv("CRON_SECRET", ""))
    # Server-sent events for the console. Off on serverless (each stream would hold a function open);
    # the console then refreshes by polling.
    live_stream: bool = field(default_factory=lambda: _bool("LIVE_STREAM", not ON_VERCEL))
    on_vercel: bool = field(default_factory=lambda: ON_VERCEL)
    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO"))

    @property
    def llm_available(self) -> bool:
        if self.llm_mode == "off":
            return False
        return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))


settings = Settings()
