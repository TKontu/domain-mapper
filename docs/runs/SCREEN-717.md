# SCREEN-717: paid runs on the local-model route that the spend ledger lacks (round 729 / A1)

Base df42360. Aggregates only (D-003). 0 USD, no model call. The ledger was read, not changed: the planner decides about a correction line.
**Result: 1.9826 USD is missing, from 700 calls in 179 runs of ten rounds (507 to 681).** It is not one lost line: until this change the route never wrote one.

## Missing, by run

| Round | Run ids | Purpose | Calls | USD |
| --- | --- | --- | ---: | ---: |
| 507 | 966 | screen | 23 | 0.0633 |
| 507 | 967, 1013-1017 | local verifier of `understand` | 6 | 0.0621 |
| 507 | 106 runs within 974-1103 | assess, extract and verify | 340 | 0.8380 |
| 516, 520 | 48 runs within 1123-1220 | assess, extract and verify | 168 | 0.5068 |
| 520 | 1155, 1163, 1165, 1167 | local verifier of `understand` | 4 | 0.0651 |
| 665 | 1438-1441 | recall | 4 | 0.0455 |
| 666 | 1432 | screen | 15 | 0.0408 |
| 668 | 1433, 1434 | screen | 27 | 0.0738 |
| 667 | 1446, 1447 | screen | 68 | 0.1663 |
| 671 | 1448, 1449 | screen | 18 | 0.0502 |
| **674** | 1450, 1451 | screen | 26 | **0.0692** |
| 681 | 1435 | screen | 1 | 0.0016 |
| **Sum** | | | **700** | **1.9826** |

## Basis
- Population: `llm_call` rows with a cost in 406 of the 425 stores under `.agent-runs/` (19 have no such table; the running lane's directory was left out), opened read-only, counted once by run, model, purpose, prompt hash and time.
- Period: after the ledger's baseline line of 2026-11-30, which already counts the earlier paid rows.
- Missing: no ledger line has the run id and the model within 3 hours. Then rows and lines were compared by amount, which found the four verifier runs of round 520: their line holds the extractor only.
- USD are the configured rates (0.5 in, 2.0 out per million tokens), set as conservative, not the provider's bill. The sums agree with the run records of the rounds that give one for this route (520 gives only a joint sum).
- The paid runs on this route from 2026-12-13 on are in the ledger; for `screen` a private wrapper wrote the line (SCREEN-713). A wrapper that still does so after this change counts the run twice.

## Limits
- Run ids repeat between store copies; a store that was deleted cannot be counted, so the sum is a lower bound.
- A paid endpoint with rate 0 is neither capped nor recorded. All zero-cost rows in these stores are from models of the local gateway.
- Not this route, seen on the way: three runs through named models have no line (29 calls, 0.7127 USD: two in round 509, one in round 697). The cause was not looked for; a process killed before its exit writes no line.

## Cause of the three runs without a line (round 734)
They belong to two processes that were stopped: one run row is still `running`, the other was closed by hand later (its end time has no fraction of a second, unlike the rows the program closes). The spend was written only when a process ended by itself. That they were killed is read from these rows; no log of the stop was looked for. Fixed by PR #1440 (SPEND-734): each paid call is written at once. The planner added the 0.7127 USD to the ledger as a `baseline` line: 122.90 becomes 123.61 USD.
