# Eval report: sample conversations

- Conversations: **300**, passed **300** -> outcome accuracy **100.0%**
- TMS faults injected: yes (10% 500s + 10% lost write responses); LLM mode: `off`; simulated today: 2026-12-21 (IST)
- Runtime: 1.0s

A conversation passes only if every check passes: the right TMS write exactly once (or none), the right fields, replies in the customer's language, and no promise terms.

| Gold action | Passed | Total | % |
|---|---|---|---|
| address_update | 55 | 55 | 100.0 |
| close_politely | 20 | 20 | 100.0 |
| no_promise | 17 | 17 | 100.0 |
| no_reply | 21 | 21 | 100.0 |
| opt_out | 15 | 15 | 100.0 |
| prepaid | 31 | 31 | 100.0 |
| reattempt | 97 | 97 | 100.0 |
| redirect | 18 | 18 | 100.0 |
| rto | 26 | 26 | 100.0 |

| Language | Passed | Total | % |
|---|---|---|---|
| en | 94 | 94 | 100.0 |
| hi | 69 | 69 | 100.0 |
| hinglish | 88 | 88 | 100.0 |
| ta | 49 | 49 | 100.0 |

## Cost per rescued shipment

- Rescued (re-attempt booked, address fixed or switched to prepaid): **183** of 300 contacted (61.0%)
- LLM calls: 0 (₹0.0), outbound messages: 820 (₹98.4 at ₹0.12/message)
- **₹0.54 per rescued shipment** (total ₹98.4)
