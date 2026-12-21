# NDR Rescue: saving failed deliveries over chat

When a cash-on-delivery parcel can't be delivered (an **NDR**, non-delivery report), NDR Rescue messages the customer in their own language: English, Hinglish, Hindi or Tamil. It agrees a fix with them: a new delivery slot, a corrected address, paying online, or a return. It reads the fix back, and after the customer says yes it writes it to Dellivery's TMS **exactly once**. The NDR desk watches every conversation live, can take over at any time, and sees how many shipments were rescued and what each rescue cost.

| | |
|---|---|
| **Live demo** | `https://YOUR-PROJECT.vercel.app` ← replace after deploying |
| **Ops console** | `/ops` (login below) |
| **API reference** | `/docs` |
| **Architecture** | [ARCHITECTURE.md](ARCHITECTURE.md) |
| **Discovery (M1)** | [docs/discovery.md](docs/discovery.md) |
| **Eval reports** | [eval/results/](eval/results/) |

---

## Contents

1. [Test logins](#1-test-logins)
2. [Feature status](#2-feature-status)
3. [Try it in 2 minutes](#3-try-it-in-2-minutes)
4. [Test hooks (graders' API)](#4-test-hooks-graders-api)
5. [Run it locally](#5-run-it-locally)
6. [Deploy to Vercel](#6-deploy-to-vercel)
7. [Tests and evals](#7-tests-and-evals)
8. [Configuration](#8-configuration)
9. [How it works](#9-how-it-works)
10. [AI usage log](#10-ai-usage-log)
11. [Project layout](#11-project-layout)

---

## 1. Test logins

| Where | Username | Password |
|---|---|---|
| Ops console `/ops` (browser login prompt) | `desk` (any name works) | `ndr-desk-demo` |
| Customer chat | no login: each conversation has a private link `/chat/<token>` | |
| Test hooks `/api/eval/*` | no login: you pass your own TMS sandbox key in the request | |
| TMS sandbox | create your own key: see [§3](#3-try-it-in-2-minutes) | |

> The console password is whatever `OPS_PASSWORD` is set to on the deployment. The live demo uses `ndr-desk-demo`.

---

## 2. Feature status

✅ done and tested · ⚠️ done, with a limitation noted

| # | Requirement | Status | Where / notes |
|---|---|---|---|
| **M1** | Discovery: users, today's process, metrics, scope, risks | ✅ | [docs/discovery.md](docs/discovery.md) |
| **M2** | TMS client: retries + backoff, rate limiting, pagination, idempotent write-backs | ✅ | [app/tms/](app/tms/) (client, rate limiter, [write ledger](app/tms/ledger.py)). Jittered exponential backoff, honours `Retry-After`. 27 req/min per key, shared by every instance. Idempotency key on every write, plus a ledger that allows one successful write per shipment and action. |
| **M3** | Right conversation per failure reason, in the customer's language | ✅ | 5 reason-specific openers × 4 languages. The bot switches language when the customer does. |
| | Structured outcome: new slot, corrected address with pincode check, landmark, switch to prepaid, all confirmed back | ✅ | Slots: today to +3 days, no Sundays, morning/afternoon/evening. Address: house + landmark + pincode, with the format checked locally and serviceability checked with the TMS. |
| | One reminder when there is no reply, then hand to the desk | ✅ | ⚠️ On Vercel Hobby the timing depends on traffic or a pinger: see [§6](#6-deploy-to-vercel). |
| | Polite close on refusal or abuse | ✅ | "Never ordered" → confirm, then return to origin (RTO). Abuse → polite close with the support contact. |
| **M4** | Write-back (re-attempt, address, RTO, prepaid, opt-out) and a per-shipment timeline of every event | ✅ | `events` table; the console also shows the TMS's own timeline. |
| **M5** | Ops console: live list + filters, conversation view, human takeover, metrics | ✅ | Metrics: contacted, replied, resolved, rescued %, RTO, time to resolve (median/p90), ₹ per rescued shipment, breakdowns by reason/language/brand. |
| **M6** | PII masked in LLM prompts and logs | ✅ | Names, phones, emails and every number become placeholder tokens before a prompt leaves the service. Logs are masked. |
| | Never promise refunds or discounts | ✅ | Reviewed templates + a runtime filter on every outbound message, desk messages included. |
| | STOP opts the customer out | ✅ | Calls the TMS opt-out endpoint. After that, no message, reminder or restart reaches the customer. |
| **G1** | Eval harness on the 300 samples + ₹ cost per rescued shipment | ✅ | **300/300**, also with TMS faults injected. ₹0.54 per rescued shipment. Plus 45 held-out paraphrases (45/45) and a live sandbox run (10/10). |
| **G2** | Per-brand config: tone, allowed actions, languages | ✅ | [config/brands.yaml](config/brands.yaml) (e.g. Lenskart Lite: formal tone, no prepaid). |
| | Claude fallback for messages the rules can't parse | ⚠️ | Built and tested with a stub client. Needs `ANTHROPIC_API_KEY`; without it the service runs on rules only and asks a clarifying question. |
| | Real WhatsApp | — | Out of scope: a WhatsApp-style web chat stands in ([why](docs/discovery.md#not-in-scope-pilot)). |

---

## 3. Try it in 2 minutes

**As the NDR desk:**

1. Open `/ops` and log in (`desk` / `ndr-desk-demo`).
2. Click **New demo NDR**, pick a failure reason and a language. A failed shipment is created in the TMS sandbox and the customer chat opens in a new tab.
3. Reply as the customer, for example:
   - `kal shaam ko bhej do` (Hinglish: tomorrow evening)
   - `नया पता: 12 MG Road, मंदिर के पास, 560001` (Hindi: new address)
   - `can I pay online?`
   - `STOP`
4. Back in the console, watch the transcript, the timeline and the TMS write appear. Use **Take over** to reply as a human.

**As a grader, with curl:**

```bash
# 1. A sandbox key (comes with 2,000 NDRs)
curl -s -X POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants \
     -H 'content-type: application/json' -d '{"name":"me"}'

# 2. An AWB to work on
curl -s 'https://d2fx6o52qv8n2b.cloudfront.net/v1/ndr?status=open&per_page=5' -H 'Authorization: Bearer tms_...'

# 3. Start the conversation and reply (see §4)
```

---

## 4. Test hooks (graders' API)

These are kept exactly as specified. They are enabled only when `EVAL_HOOKS_ENABLED=true` (otherwise 404).

**Start a conversation** for a shipment's NDR, read from the TMS sandbox with your key:

```http
POST /api/eval/conversations
{"awb": "DLV3D22100000", "tms_api_key": "tms_..."}

200 {"conversation_id": "c_9f2…", "messages": [{"text": "Hi Kavya! I'm the delivery assistant for your Wakefit order …"}]}
```

**Send one customer message.** It returns the agent's replies once it has finished acting, including any TMS write-back:

```http
POST /api/eval/conversations/{conversation_id}/messages
{"text": "kal shaam ko bhej do"}

200 {"messages": [{"text": "Confirm karne ke liye: hum aapka order kal, Tue 22 Dec, shaam (4–8 baje) deliver karenge. Kya yeh sahi hai? (Haan/Nahi)"}]}
```

What to expect:

- **Nothing is written to the TMS until the customer confirms a read-back** ("yes", "haan", "हाँ", "ஆம்" …).
- If the TMS loses the response to a write that succeeded, the retry reuses the same idempotency key, so the TMS replays it instead of booking twice. A second "yes", or a desk click, never books a second re-attempt.
- If the TMS stays down for longer than `TMS_INLINE_DEADLINE_S` (100 s), the write is parked and retried with the same key. The customer is told now and again when it lands.

**Debug helpers** (same flag):
- `GET /api/eval/conversations/{id}` returns the transcript and timeline.
- `POST /api/eval/conversations/{id}/expire-wait {"seconds": 10000}` pretends the customer has been silent that long and runs the scheduler once. Use it to see the single reminder and then the hand-off.

---

## 5. Run it locally

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
git clone <this repo> && cd ndr-rescue
uv sync                                   # installs runtime + test dependencies
cp .env.example .env                      # optional: edit values, then `set -a; source .env; set +a`

uv run pytest                             # 165 tests, ~5 s, no network needed

EVAL_HOOKS_ENABLED=true uv run uvicorn index:app --reload
# → http://localhost:8000  (console at /ops, API docs at /docs)
```

Locally the data goes to a SQLite file in `var/`; nothing else is needed. To use **New demo NDR** in the console, or the NDR poller, give it a sandbox key: `TMS_API_KEY=tms_...`.

---

## 6. Deploy to Vercel

The repo is ready for Vercel's FastAPI support: `index.py` is the entrypoint, set in `pyproject.toml`, and [vercel.json](vercel.json) sets the function duration and a cron job.

**1. Import the repo.** Vercel → *Add New → Project* → pick the GitHub repo. Framework preset: **FastAPI** (auto-detected). Leave the build settings empty.

**2. Add a database (required).** Vercel → your project → *Storage* → *Create Database* → **Neon (Postgres)** → connect it to the project. This sets `DATABASE_URL` automatically. Without it, each serverless instance would have its own temporary storage and conversations would be lost between requests; `/healthz` warns about this.

**3. Set environment variables** (*Settings → Environment Variables*):

| Variable | Value |
|---|---|
| `EVAL_HOOKS_ENABLED` | `true` |
| `OPS_PASSWORD` | `ndr-desk-demo` (must match the test login in §1) |
| `CRON_SECRET` | any random string of 16+ characters |
| `TMS_API_KEY` | a sandbox key (for **New demo NDR** in the console) |
| `ANTHROPIC_API_KEY` | optional: turns on the Claude fallback |

**4. Deploy**, then open `https://<project>.vercel.app/healthz`. You should see `"storage": "postgres"`, `"serverless": true` and `"warnings": []`.

**5. Keep the scheduler ticking** (reminders, hand-offs, retries of parked writes). Without an always-on server, this work runs in three ways:

- on incoming requests (at most every 20 s);
- when a customer writes while their write is parked;
- from `GET /api/cron/tick`.

Vercel Hobby runs cron **once a day** (set in `vercel.json`). For timely reminders, point a free uptime pinger (cron-job.org, UptimeRobot …) at `https://<project>.vercel.app/api/cron/tick?secret=<CRON_SECRET>` every 5 minutes. On Vercel Pro you can instead change the schedule in `vercel.json` to `*/5 * * * *`.

**6. Verify against the real sandbox** from your machine. This creates a fresh tenant and plays 10 customer scenarios through the deployed test hooks:

```bash
uv run python scripts/live_smoke.py --app https://<project>.vercel.app --ops-password ndr-desk-demo
```

> **Not on Vercel?** The same app runs anywhere as one process: `uvicorn index:app` or the included `Dockerfile`. There, the scheduler runs in-process every 15 s.

---

## 7. Tests and evals

| What | Command | Result |
|---|---|---|
| Unit + API + flow tests | `uv run pytest` | 165 passed |
| Same tests on Postgres | `TEST_DATABASE_URL=postgresql://… uv run pytest` | 165 passed |
| Lint (unused / undefined names, import order) | `uvx ruff check .` | clean |
| Eval: 300 sample conversations | `uv run python -m eval.run_eval` | **300/300** |
| Eval with TMS faults (10% 500s, 10% lost write responses) | `uv run python -m eval.run_eval --faults` | **300/300**, 0 double writes |
| Held-out paraphrases written for this build | `uv run python -m eval.run_eval --file eval/extra_cases.jsonl` | **45/45** |
| Eval with the Claude fallback | `ANTHROPIC_API_KEY=… uv run python -m eval.run_eval --llm` | not yet run (no key) |
| Live sandbox, 10 scenarios | `uv run python scripts/live_smoke.py` | **10/10** ([report](eval/results/live_smoke.md)) |
| Live sandbox, serverless mode (`VERCEL=1`, Postgres, 2 instances) | `scripts/live_smoke.py --app …` | **10/10**, 0 rate-limit hits ([report](eval/results/live_smoke_serverless.md)) |

**What the eval checks.** Each sample is played against an in-process copy of the sandbox ([app/testing/mock_tms.py](app/testing/mock_tms.py)). That copy reproduces the probed behaviour: 30/min limit, random 500s, lost responses, idempotent replay, no state guards, and validation errors. A conversation passes only if **every** check passes:

- exactly one expected TMS write and no others;
- the right date/slot, address/landmark/pincode, or payment mode;
- a mistyped pincode is never sent;
- STOP is recorded and followed by silence;
- one reminder, then the hand-off;
- a polite close with a contact;
- every reply is in the customer's language and script;
- no promise words.

**Cost per rescued shipment** (Ritu's ₹10 question) appears in every report and on the console. It is LLM token cost plus outbound messages × ₹0.12 (an assumed WhatsApp utility-message rate), divided by rescued shipments. On the samples it comes to **₹0.54**, because the rules handle all of them. Even if every message went to Claude (≈₹0.35 per call), it would stay well under ₹10.

---

## 8. Configuration

All settings are environment variables; [.env.example](.env.example) lists the common ones.

| Variable | Default | Purpose |
|---|---|---|
| `EVAL_HOOKS_ENABLED` | `false` | Enables `/api/eval/*` |
| `DATABASE_URL` (or `POSTGRES_URL`) | – | Postgres connection string. **Required on Vercel.** Empty → SQLite at `DB_PATH`. |
| `OPS_PASSWORD` | – | Password for `/ops` and `/api/ops/*` (HTTP Basic, any username). Empty = no login. |
| `CRON_SECRET` | – | Protects `/api/cron/tick` (`Authorization: Bearer …` or `?secret=`) |
| `TMS_BASE_URL` | `https://d2fx6o52qv8n2b.cloudfront.net` | TMS sandbox |
| `TMS_API_KEY` | – | This deployment's tenant: demo NDRs, poller, webhook. Test hooks bring their own key. |
| `TMS_RPM` / `TMS_RPM_BACKGROUND` | `27` / `15` | Request budget per key per minute (the sandbox allows 30); background work gets the smaller share |
| `TMS_INLINE_DEADLINE_S` | `100` | Longest a customer turn waits on the TMS before parking the write |
| `ANTHROPIC_API_KEY`, `LLM_MODE`, `LLM_MODEL` | –, `fallback`, `claude-opus-5-5` | Claude fallback: `off`, `fallback` (rules first) or `primary` |
| `POLLER_ENABLED`, `POLL_INTERVAL_S` | `false`, `300` | Poll the TMS NDR feed for new failures |
| `WEBHOOK_SECRET` | – | Secret for `POST /api/webhooks/tms?secret=…` |
| `REMINDER_AFTER_S`, `HANDOFF_AFTER_REMINDER_S` | `7200`, `7200` | Real customers: reminder after 2 h of silence, hand-off 2 h later |
| `EVAL_REMINDER_AFTER_S`, `EVAL_HANDOFF_AFTER_REMINDER_S` | `120`, `180` | The same timers for test-hook conversations |
| `QUIET_HOURS_START` / `QUIET_HOURS_END` | `21` / `8` (IST) | No first messages or reminders to real customers at night |
| `MSG_COST_INR`, `USD_INR` | `0.12`, `88` | Cost model |
| `OPPORTUNISTIC_TICK_S`, `BACKGROUND_ENABLED`, `LIVE_STREAM` | set automatically for Vercel | Scheduler and console-refresh mode (see ARCHITECTURE §5) |

---

## 9. How it works

```
 TMS sandbox ──poll / webhook──► Ingestion ──► Orchestrator ◄──► Customer chat  /  test hooks
      ▲                                         │   │   │
      │ idempotent writes                       │   │   └──► Ops console (/ops)
      └──── TMS client ◄── Write ledger ◄───────┘   │
            (rate limit,    (one write per          ├──► Understanding: rules → Claude fallback (PII masked)
             retries)        NDR + action)          └──► Agent: state machine, read-back + "yes", guards
                                     all state in Postgres / SQLite
```

- **Understanding.** A script-aware rules parser reads dates (`kal`, `parso`, `कल`, `நாளை`, weekdays), slots and times (`5 baje`, `after 6pm`), addresses (`near` / `opp` / `ke paas` / `के पास` / `அருகில்`), STOP, abuse, refusals and payment requests. Claude is asked only when the rules are unsure. STOP and requests for discounts are always decided by the rules.
- **Agent.** A per-conversation state machine decides what to ask next and validates every value before anything is written. All replies come from reviewed templates in four languages.
- **Write ledger.** One successful write per shipment and action. Every retry of a write uses the same deterministic idempotency key, `ndr-<id>-<action>-v<n>`. This matters because the sandbox itself accepts a second re-attempt under a new key.

Full details, diagrams, the data model and trade-offs: **[ARCHITECTURE.md](ARCHITECTURE.md)**.

---

## 10. AI usage log

**In the product.** Claude (`claude-opus-5-5`) is an *optional* fallback that reads customer messages the rules parser can't understand.
- Before a call, names, phone numbers, emails and every number in the text are replaced with placeholder tokens. The values are restored locally afterwards.
- Address fields the model returns are discarded unless they appear in the customer's own text.
- Every call is logged with its masked prompt, tokens and cost (`/api/ops/llm-calls`) and counted in ₹ per rescued shipment.
- With no API key, the service runs entirely on rules.

**In building it.** This project was built with **Claude Code** (Anthropic's coding agent, model Claude Opus 5.5) as a pair programmer. All work is from 21 Dec 2026.

| Area | What the AI did | How it was checked |
|---|---|---|
| TMS discovery | Probed the sandbox API: pagination, error codes, rate limit, idempotent replay. Found that the sandbox has no state guards (a second re-attempt is accepted). | Scripted calls against the real sandbox; the findings are encoded in `app/testing/mock_tms.py` and documented in `docs/discovery.md`. |
| Code | Wrote the service, rules parser, agent, templates, TMS client, write ledger, console and chat UIs. | 165 automated tests on SQLite and Postgres; eval harness. |
| Multilingual templates and parsing | Drafted Hindi, Hinglish and Tamil templates and parser vocabulary. | Template tests (script, no promise words); 300/300 samples. Review by native speakers recommended before production. |
| Evals | Wrote the eval harness and 45 extra paraphrase cases. The extra cases found 3 real bugs, which were then fixed. | Reports in `eval/results/`. |
| Serverless port | Added Postgres, database-backed locks and rate limiting, the cron endpoint and the lazy entrypoint. | Test serving one conversation from two app instances; live sandbox run with 2 worker processes and Postgres. |
| Docs | Drafted README, ARCHITECTURE and discovery. | Checked against the code and test results. |

---

## 11. Project layout

```
index.py                 Vercel / uvicorn entrypoint (index:app)
vercel.json              function duration + daily cron
app/
  main.py                app factory: wires settings, storage, TMS client, services and routers
  config.py              all settings, from environment variables
  api/                   HTTP layer (FastAPI routers)
    eval_hooks.py          /api/eval/*   test hooks for the grader (fixed contract)
    chat.py                /chat, /api/chat/*   customer web chat
    ops.py                 /ops, /api/ops/*     ops console API, live stream
    system.py              /, /healthz, /api/cron/tick, /api/webhooks/tms
    deps.py schemas.py errors.py   shared context + auth, request bodies, error -> HTTP mapping
  services/              application logic
    orchestrator.py        conversations, customer turns, write-backs, timeline
    queries.py             console read models: lists, filters, metrics, cost
    scheduler.py           reminders, hand-offs, write retries, polling (loop or cron)
    ingest.py              NDR poller + webhook
    locks.py bus.py errors.py   per-conversation lock, live event bus, service errors
  conversation/          what the customer sees
    agent.py               conversation state machine
    templates.py           replies in en / hi / hinglish / ta
    dates.py lang.py brands.py   slot rules, language detection, per-brand config
  nlu/                   understanding customer messages
    rules.py               multilingual rules parser
    llm.py                 Claude fallback (masked text, structured output)
    understanding.py       combines the two
  tms/                   Dellivery TMS integration
    client.py              HTTP client: retries, backoff, pagination, idempotency keys
    ratelimit.py           30/min per key (in memory, or shared through the database)
    ledger.py              write ledger: exactly-once write-backs, parking, retries
    errors.py
  safety/                guard.py (no promises)  pii.py (masking for logs and LLM prompts)
  storage/db.py          SQLite (local) / Postgres (serverless) storage, leases, key-value
  testing/               mock_tms.py (in-process copy of the sandbox), harness.py (tests + evals)
  static/                landing page, ops console, customer chat (plain HTML + JS)
config/brands.yaml       per-brand tone, actions, languages
data/                    NDR feed + 300 sample conversations from the pilot pack
docs/discovery.md        M1
eval/                    eval harness, held-out cases, reports
scripts/                 live sandbox smoke test
tests/                   165 tests
```

Dependencies point one way: `api` → `services` → `conversation` / `nlu` / `tms` / `safety` → `storage` / `config`. Nothing below `api` imports FastAPI.
