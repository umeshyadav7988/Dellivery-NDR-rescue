# NDR Rescue: discovery

*Pilot scope for Dellivery's last-mile ops. Sources: client brief, kick-off call (Ritu, Karan, Fatima), TMS sandbox probing, the 2,000 seeded NDRs and 300 sample conversations.*

## Users

| Who | What they need from this |
|---|---|
| **COD customer** whose delivery failed | A short chat in their own language (English, Hinglish, Hindi script, Tamil) that fixes the problem in a few messages, without being chased or spammed. |
| **NDR desk** (Fatima's 40 agents, Gurugram) | One screen with every conversation and its status. They need to see which ones need a human, jump into any chat, and act (reschedule, address, prepaid, RTO) without double-booking. |
| **Ritu** (Head of Last-Mile Ops) | Rescued %, time to resolve, RTO trend and **₹ cost per rescued shipment** (anything over ₹10 needs a story for finance). |
| **Brands** (Wakefit, Plum, boAt, …) | Their tone, and only the actions they allow. **No promises** of refunds, discounts or free delivery. |
| **TMS team** (Karan) | No load spikes (30 req/min per key), idempotent writes, no double re-attempts (couriers get penalised). |
| **Legal** | No phone numbers or addresses in third-party AI logs. STOP means never again. |

## Today's process

1. Courier marks a delivery attempt failed and the TMS creates an NDR (≈18% of COD shipments).
2. NDRs land in a spreadsheet. Desk agents call customers one by one.
3. They reach ≈35% of customers, often after the courier has already marked the shipment for return to origin (RTO).
4. Outcomes are typed into the TMS by hand, inconsistently.
5. RTO costs the brand ₹150–200 in two-way freight. RTO on pilot brands is 31%.

**Where it breaks:** reach (calls, office hours, language), speed (hours or days, not minutes), and data quality (free text, double bookings from retries).

## Success metrics

| Metric | Baseline | Pilot target (4 wks) | How we measure it |
|---|---|---|---|
| RTO rate, pilot brands | 31% | **< 24%** | TMS `RTO_CONFIRMED` / shipments with NDR (brand level, from the TMS) |
| Re-attempt success | n/a | **> 70%** | Delivered after a re-attempt we booked (needs the TMS delivery event; see risks) |
| Reach | ≈35% | **≥ 95% contacted, < 30 min** | Console: *contacted* and *failed attempt → first contact* |
| Median time to resolve | days | **< 2 h** | Console: first contact → outcome written (median and p90) |
| Rescued % | n/a | tracked | (re-attempt + address fixed + prepaid) / contacted |
| Cost per rescued shipment | n/a | **< ₹10** | (LLM ₹ + messages × ₹/msg) / rescued, live on the console |
| Guardrails | | **0** | double-booked re-attempts, messages after STOP, promise phrases sent, PII in LLM logs |

The eval harness reports offline numbers: 300/300 gold outcomes, also with 10% TMS 500s and 10% lost write responses. Cost on that set is ₹0.54 per rescued shipment, with the LLM fallback off.

## Scope (pilot)

- **Ingest:** poll the NDR feed (paginated, de-duplicated) every 5 minutes. Accept the webhook too, but never rely on it, because it drops events.
- **Converse:** WhatsApp-style web chat with one opener per failure reason, in the customer's language, switching when they switch.
  - It collects a structured outcome and **reads it back for a yes before writing**: new slot (today to +3 days, no Sundays, morning/afternoon/evening), corrected address (house number + landmark + pincode, checked for format and serviceability), COD → prepaid (payment link sent by the TMS), or RTO when the customer insists.
  - **One reminder** if there is no reply, then hand to the desk. No messages in quiet hours (21:00–08:00 IST).
  - Abuse: end politely with the support contact. "Never ordered": confirm and mark RTO, don't argue.
- **Write-back:** re-attempt / address / payment mode / RTO / opt-out. Retries, backoff, rate limiting and an **idempotency key per logical write** (`ndr-<id>-<action>-v<n>`) mean a retry can never book twice. Every step goes on the shipment timeline.
- **Ops console:** live list with filters, transcript, timeline (ours and the TMS's), takeover and release, manual actions through the same idempotent path, and metrics including cost per rescued shipment.
- **Safety:** customer text is pseudonymised before any LLM call (names, phones, emails, every number). Logs are masked too.
  - A promise filter checks every outbound message, the desk's included.
  - STOP calls the opt-out endpoint and suppresses that customer for that brand from then on.
  - Opt-out, refusal and safety words are decided by rules, never by the model.
- **Per-brand config:** tone, allowed actions (e.g. Lenskart Lite: no prepaid), languages, support contact, on/off.

## Not in scope (pilot)

- Real WhatsApp Business API: template approval, the 24-hour session window and phone-number verification. The web chat stands in, and the message model maps 1:1.
- Voice calls, IVR and SMS fallback.
- Payment collection or refunds of any kind (the TMS owns the payment link).
- Changing a customer's phone number, or delivering to a different person.
- Courier-side changes (route planning, penalties), and RTO reversal after it is booked.
- Languages beyond en / hi / Hinglish / ta, and free-text promises negotiated by the bot.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| **Double-booked re-attempt.** The sandbox accepts a second re-attempt under a new key, and even after RTO. | Our write ledger allows one successful write per NDR and action. The same key is used on every retry, and the key generation moves on only after a definitive 4xx. Tested under 30% failures and lost responses: 0 double bookings. |
| TMS slow, down or rate-limited (≈10% random 500s; lost responses after a successful write). | Per-key limiter at 27/min, with background work capped at 15 so live chats never queue. Equal-jitter backoff and Retry-After are honoured. A chat turn waits at most 100 s, then the write is parked, retried in the background and the customer is told when it lands. After 6 h it goes to the desk. |
| Wrong understanding leads to a wrong write. | Deterministic multilingual parser first (100% of the sample first turns). The LLM is used only for what the rules can't parse, and its address fields are dropped unless they appear in the customer's text. **Every write needs an explicit yes on a read-back.** |
| PII leaks to the AI vendor. | Pseudonymisation before the call and masked prompt logs. The LLM is optional (`LLM_MODE=off` runs fully on rules). |
| Promises (refund, discount, free delivery). | Templates are reviewed and tested in all four languages. A runtime filter blocks bot and desk messages, and customer requests get a fixed no-promise reply. |
| Messaging after STOP. | Checked before every send, reminder and restart. Opt-out also goes to the TMS. Phone+brand suppression applies to new shipments. |
| The sandbox reuses one phone number for every created NDR. | Cross-shipment phone suppression is skipped for the eval hooks and console demo NDRs (otherwise one STOP would silence every later test). STOP still ends its own conversation, and it applies to polled and webhook NDRs. |
| Re-attempt success needs a delivery outcome the sandbox doesn't expose. | Track booked re-attempts now. Ask the TMS team for a delivery event or poll shipment status after the slot. |
| Pincode is valid but the city text is stale. | The pincode endpoint decides serviceability. City comes from the TMS record. Ask the TMS for pincode → city. |
| Desk agents edit in the TMS directly and bypass the ledger. | Console actions go through the ledger. Ask the TMS team for server-side state guards (one open re-attempt per shipment). |
