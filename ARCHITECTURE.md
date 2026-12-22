# Architecture

How NDR Rescue is put together, what it stores, and why it is built this way.
For setup and deployment see the [README](README.md); for the problem and scope see [docs/discovery.md](docs/discovery.md).

## 1. System diagram

```mermaid
flowchart LR
    subgraph TMS["Dellivery TMS (sandbox)"]
        FEED["NDR feed<br/>GET /v1/ndr"]
        HOOK["Webhook<br/>(drops events)"]
        WRITE["Write APIs<br/>reattempt · address · payment-mode · rto · opt-out"]
        PIN["GET /v1/pincodes/{pin}"]
    end

    subgraph APP["NDR Rescue (FastAPI, one app)"]
        ING["Ingestion<br/>poller + webhook<br/>app/services/ingest.py"]
        SVC["Orchestrator<br/>app/services/orchestrator.py"]
        NLU["Understanding<br/>rules first, LLM fallback<br/>app/nlu/"]
        AGT["Agent state machine<br/>app/conversation/"]
        GRD["Guards<br/>STOP · promise filter · brand rules<br/>app/safety/"]
        LED["Write ledger<br/>app/tms/ledger.py"]
        CLI["TMS client<br/>rate limit · retries · idempotency<br/>app/tms/client.py"]
        SCH["Scheduler<br/>reminders · hand-offs · retries<br/>app/services/scheduler.py"]
    end

    DB[("MongoDB Atlas (Vercel)<br/>or SQLite (local, tests)")]
    LLM["Claude API<br/>(optional, PII masked)"]
    CUST["Customer<br/>web chat /chat/{token}"]
    GRADER["Graders<br/>/api/eval/*"]
    DESK["NDR desk<br/>console /ops"]
    CRON["Vercel Cron / pinger<br/>/api/cron/tick"]

    FEED --> ING
    HOOK --> ING
    ING --> SVC
    CUST <--> SVC
    GRADER <--> SVC
    DESK <--> SVC
    SVC --> NLU
    NLU -. unsure messages only .-> LLM
    SVC --> AGT
    AGT --> GRD
    SVC --> LED --> CLI --> WRITE
    SVC --> CLI --> PIN
    CRON --> SCH --> SVC
    SVC <--> DB
    LED <--> DB
    CLI <--> DB
```

Everything runs in one FastAPI application. There is no queue or worker fleet: the pilot volume (thousands of NDRs a day, 30 TMS requests a minute) fits a single service, and Vercel scales it out to as many instances as traffic needs. The pieces that would normally rely on "one process" (locks, the rate limit, the scheduler) are kept in the database so that any number of instances behave like one (see §5).

## 2. Components

| Component | Where | Responsibility |
|---|---|---|
| HTTP surface | `app/api/` (`eval_hooks.py`, `chat.py`, `ops.py`, `system.py`) | One router per area: eval hooks (fixed contract), customer chat, ops console API, health, cron endpoint, TMS webhook. `deps.py` holds the shared context and console auth; `errors.py` maps errors to HTTP codes. |
| App factory | `app/main.py` | Wires settings, storage, TMS client factory, services and routers. Lazy module-level `app` for Vercel. |
| Orchestrator | `app/services/orchestrator.py` | Starts conversations, runs each customer turn under a per-conversation lock (`locks.py`), applies the agent's decision, runs write-backs, records the timeline. |
| Read models | `app/services/queries.py` | Console list and filters, conversation view, metrics and ₹ cost per rescued shipment. |
| Scheduler | `app/services/scheduler.py` | Reminders, hand-offs, queued openers, parked write retries, polling. A background loop on a long-lived server; cron + request piggy-backing (under a database lease) on Vercel. |
| Understanding | `app/nlu/` (`rules.py`, `llm.py`, `understanding.py`) | Script-aware multilingual rules parser (en / Hinglish / Hindi / Tamil): intents, dates, slots, address parts, pincode as typed. Claude is called only when the rules are unsure, on pseudonymised text, with structured JSON output. |
| Agent | `app/conversation/` (`agent.py`, `templates.py`, `dates.py`, `lang.py`) | State machine per conversation: what to ask next, validation (date window, Sundays, slot cut-off, pincode format and serviceability), read-back and explicit "yes" before any write, one reminder, polite closes. All customer text comes from reviewed templates in four languages. |
| Guards | `app/safety/` (`guard.py`, `pii.py`), `app/conversation/brands.py` | Promise filter on every outbound message (bot and desk), PII masking for logs and LLM prompts, per-brand tone / allowed actions / languages. |
| Write ledger | `app/tms/ledger.py` | Exactly-once write-backs: one successful write per (NDR, action), deterministic idempotency keys, parking and background retry when the TMS is down. |
| TMS client | `app/tms/client.py`, `app/tms/ratelimit.py` | Retries with jittered exponential backoff, `Retry-After` on 429, deadlines, pagination, per-key rate limiter (in-memory locally, database-backed when serverless). |
| Ingestion | `app/services/ingest.py` | Resumable poller over the open-NDR feed (de-duplicated), webhook handler (fetches the full NDR when the event is thin). |
| Storage | `app/storage/` (`base.py`, `query.py`, `sqlite.py`, `mongo.py`) | One small `Store` interface (insert, find, update, count, group, leases, key-value) with neutral filters (`ne`, `lt`, `in_`, `contains`, `$or`). Two backends: SQLite for local runs and tests, MongoDB Atlas when `MONGODB_URI` is set. A contract test suite runs on both. |
| Landing, console & chat | `app/static/*.html` | No-build HTML + vanilla JS, light and dark themes, all data rendered as text (no `innerHTML`). Landing: live aggregate numbers from `/api/public/summary`, tour, health. Console: KPI tiles, quick filters, search, conversation with status banner, timeline, ledger, live TMS record, takeover and desk actions, insights charts with a table view, and the customer's chat embedded beside it. Chat: suggested replies per language and step. |
| Fake TMS | `app/testing/mock_tms.py` | In-process copy of the sandbox's behaviour (validation, 500s, lost responses, idempotent replay, no state guards, 30/min) for tests and the eval harness (`app/testing/harness.py`). |

## 3. A customer turn, end to end

```mermaid
sequenceDiagram
    participant C as Customer / grader
    participant API as FastAPI
    participant S as Service
    participant N as NLU
    participant A as Agent
    participant L as Ledger
    participant T as TMS

    C->>API: POST /api/eval/conversations/{id}/messages "kal shaam ko"
    API->>S: customer_message (conversation lease taken)
    S->>N: rules parse (LLM only if unsure, PII masked)
    N-->>S: reschedule, +1 day, evening, lang=hinglish
    S->>A: on_message(state=intent)
    A-->>S: confirm_reattempt read-back, state=confirm
    S-->>C: "Confirm karne ke liye: ... kal, Tue 22 Dec, shaam (4–8 baje) ... ?"
    C->>API: "haan"
    API->>S: customer_message
    S->>A: affirm -> action reattempt(date, slot)
    S->>L: execute(ndr, reattempt)
    L->>L: already succeeded? in flight? else key ndr-<id>-reattempt-v1
    L->>T: POST /v1/shipments/{awb}/reattempt (Idempotency-Key)
    T--xL: 500 (write applied, response lost)
    L->>T: retry, same key
    T-->>L: 200 idempotent-replay: true
    L-->>S: succeeded
    S-->>C: "Ho gaya! ... book ho gayi hai."
```

The eval endpoint returns only after the write-back has finished (or has been parked for background retry because the TMS stayed down past `TMS_INLINE_DEADLINE_S`; the customer is told, and told again when it lands).

## 4. Data model

```mermaid
erDiagram
    conversations ||--o{ messages : has
    conversations ||--o{ events : "timeline (also by awb)"
    conversations ||--o{ writes : "write-backs"
    conversations ||--o{ llm_calls : "costed calls"
    conversations }o--|| ndr_seen : "ingested once"
    optouts }o--o{ conversations : "suppresses future"
```

Each table is a SQLite table or a MongoDB collection with the same fields (`app/storage/base.py` lists them). In MongoDB, `id` is stored as `_id`; numeric ids come from a `counters` collection, and `kv` and `locks` use their key as `_id`.

| Table | Key | What it holds |
|---|---|---|
| `conversations` | `id`; unique `token` | One per NDR conversation: shipment facts copied from the NDR (AWB, brand, reason, COD amount, address, customer name/phone), `language`, agent `state` (intent → slot / address / house / landmark / pincode → confirm → done), `status` (active, pending_write, resolved, escalated, closed, opted_out, suppressed, queued, superseded), `pending_json` (what has been collected so far), outcome, reminder count, takeover flags, timestamps for metrics. |
| `messages` | `id` | Every inbound and outbound message: direction, sender (`customer`, `bot`, `system`, `ops:<agent>`), text, template key, language. |
| `events` | `id`; by `awb` | The per-shipment timeline (M4): NDR_RECEIVED, CONVERSATION_STARTED, MESSAGE_SENT/RECEIVED, UNDERSTOOD, TMS_WRITE_ATTEMPT/SUCCEEDED/RETRYING/REJECTED/FAILED/SKIPPED, RESOLVED, REMINDER_SENT, HANDED_TO_OPS, TAKEOVER, OPTED_OUT, CLOSED … with a JSON detail and the actor. |
| `writes` | `id`; unique (`tenant`, `idem_key`) | The write ledger: action, payload, idempotency key `ndr-<ndr_id>-<action>-v<n>`, status (pending, succeeded, rejected, retrying, failed), attempts, last error, next retry time, TMS response. |
| `optouts` | (`tenant`, `phone_hash`, `brand`) | STOP list. The phone is stored only as a SHA-256 hash (with the tenant mixed in). |
| `ndr_seen` | (`tenant`, `ndr_id`) | De-duplication across poller, webhook and eval starts. |
| `llm_calls` | `id` | Every model call: masked prompt (never raw PII), tokens, cost in USD, success. Feeds ₹ per rescued shipment. |
| `kv` | `k` | Small state: poller cursor, scheduler timestamps, rate-limit block-until. |
| `locks` | `name` | Leases shared by all instances: `conv:<id>`, `ratelimit:<tenant>`, `scheduler`. |
| `tms_calls` | `id`; (`tenant`, `at`) | Sliding 60 s window of TMS requests per API key, shared by all instances. |

`tenant` is `t_` + a SHA-256 prefix of the TMS API key: rows of different sandbox tenants never mix, and the key itself appears only in the conversation row that needs it to write back.

## 5. Running serverless (Vercel)

| Concern | Long-running server | On Vercel |
|---|---|---|
| Storage | SQLite file | MongoDB Atlas (`MONGODB_URI`). The same `Store` calls, compiled to MongoDB filters. Indexes (unique ones included) are created on cold start, once per schema version. A lease is one atomic upsert, so two instances can't both hold it. |
| One turn at a time per conversation | asyncio lock | asyncio lock **plus** a database lease (`locks`), so two instances never process the same conversation at once. Lease TTL > longest turn; a crashed instance blocks a conversation only until the lease expires. |
| 30 TMS requests/min per key | in-memory sliding window | the same window in the `tms_calls` table, guarded by a short lease. A 429's `Retry-After` blocks the key for every instance. |
| Reminders, hand-offs, write retries, polling | background loop every 15 s | `/api/cron/tick` (Vercel Cron, or any external pinger every few minutes) **and** an opportunistic pass on incoming requests, at most every 20 s, run by one instance at a time. A customer who writes while their write-back is parked triggers that retry on their own turn. |
| Console live updates | server-sent events | polling every 5 s (an event stream would pin a function open, and events don't cross instances). |

Tested by running the whole suite on both SQLite and MongoDB (`TEST_MONGODB_URI=mongomock`, or a real cluster, which uses only the `ndr_rescue_test` database), by storage contract tests on both backends, by a test that serves one conversation from two app instances (including two simultaneous "yes" confirmations: one booking), and by the live sandbox scenarios against the Vercel deployment (10/10).

## 6. Trade-offs

| Decision | Why | Cost / what we gave up |
|---|---|---|
| **Rules first, LLM only as fallback** | Deterministic, free, instant, testable; legal wants as little customer text sent out as possible. The rules get every first turn of the 300 samples. | More code to maintain for new phrasings; long-tail messages depend on the LLM (or a clarifying question when it is off). |
| **Templated replies, never generated** | Brands are touchy about promises; templates in four languages were reviewed and are tested for promise terms and script. | Less natural variety than free generation. |
| **Read-back + explicit "yes" before every write** | A wrong write (double booking, wrong address) costs real money; one extra message is cheap. | One more turn per conversation. |
| **Our own write ledger on top of Idempotency-Key** | The sandbox has no state guards: a second re-attempt with a new key is booked again. Idempotency keys alone cover only retries of the same request. | A table and a status machine to maintain. |
| **Deterministic idempotency keys** (`ndr-<id>-<action>-v<n>`) | Even if our database were lost, a retry would reuse the key. `n` moves only after a definitive 4xx, so a corrected request isn't answered with a stale replay. | One successful write per action per NDR: a second legitimate re-schedule after a successful one goes to the desk instead. |
| **Park writes instead of failing the turn** | The TMS is slow and flaky; the customer shouldn't have to repeat themselves. | The customer may get "we're confirming this" first and the confirmation a little later. |
| **Single FastAPI app, database-backed coordination** | Easy to run, test and deploy on Vercel's free tier; no queue/broker to operate. | Scheduler precision on Vercel Hobby depends on traffic or an external pinger (Hobby cron runs daily). A queue (Vercel Queues, Celery) would be the next step at higher volume. |
| **MongoDB Atlas in production, SQLite locally** | Zero-setup local runs and fast tests; serverless needs shared storage, and Atlas has a free tier and a Vercel integration. | Two backends to keep compatible: one narrow `Store` interface, contract tests, and the full suite run on both. |
| **Web chat instead of WhatsApp** | The WhatsApp Business API needs template approval and a verified number; the message model maps 1:1. | A real rollout must add template messages for the first contact and the 24-hour session rule. |
| **Phone + brand suppression skipped for eval and console-demo starts** | The sandbox gives every created NDR the same phone number; a STOP in one test or demo would silence all others. | Applies only to `/api/eval/*` and **New demo NDR**; a STOP still ends its own conversation, and polled or webhook NDRs always enforce it. |
| **Vanilla HTML console** | No build step, loads anywhere, small. | Less polished UI than a component framework. |
