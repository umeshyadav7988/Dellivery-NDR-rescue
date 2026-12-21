# Eval report: sample conversations

- Conversations: **45**, passed **45** -> outcome accuracy **100.0%**
- TMS faults injected: yes (10% 500s + 10% lost write responses); LLM mode: `off`; simulated today: 2026-12-21 (IST)
- Runtime: 0.2s

A conversation passes only if every check passes: the right TMS write exactly once (or none), the right fields, replies in the customer's language, and no promise terms.

| Gold action | Passed | Total | % |
|---|---|---|---|
| address_update | 7 | 7 | 100.0 |
| close_politely | 2 | 2 | 100.0 |
| no_promise | 2 | 2 | 100.0 |
| opt_out | 4 | 4 | 100.0 |
| prepaid | 4 | 4 | 100.0 |
| reattempt | 19 | 19 | 100.0 |
| redirect | 2 | 2 | 100.0 |
| rto | 5 | 5 | 100.0 |

| Language | Passed | Total | % |
|---|---|---|---|
| en | 24 | 24 | 100.0 |
| hi | 6 | 6 | 100.0 |
| hinglish | 10 | 10 | 100.0 |
| ta | 5 | 5 | 100.0 |

## Cost per rescued shipment

- Rescued (re-attempt booked, address fixed or switched to prepaid): **30** of 45 contacted (66.7%)
- LLM calls: 0 (₹0.0), outbound messages: 138 (₹16.56 at ₹0.12/message)
- **₹0.55 per rescued shipment** (total ₹16.56)
