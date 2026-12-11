# SC06-REST-668: screen the entities still owed on the r666 store copy (round 668 / A2)

Item SC-06. Base 674d15e. Follows SC06-LIVE-666 (lane r666a1, PR not yet on main: 13 of 39 screened,
0 `insufficient_text`). Aggregates only (D-003). All verdicts are LLM-built; nobody checked them.
The primary and served stores, scopes/fa, the source copy and other lanes' worktrees were not touched.

## Setup (private, not tracked)

Store and pack copied from the r666 lane copy (after run 1432) into `.agent-runs/668/a2/`.
The `.env` was loaded into the process environment only (never printed). Same route as r666: the
`local` backend pointed at the deepseek provider endpoint through per-process env only
(`DM_LLM_GATEWAY_URL`/`_API_KEY` from the provider entries, `DM_LOCAL_MODEL=deepseek-v4-flash`,
conservative rates 0.5/2.0 USD per Mtok, not billed figures, `DM_LLM_TIMEOUT_S=120`,
`DM_LLM_BUDGET_USD=0.20`). Temperature 0 (local path).

```sh
export DM_DATABASE_URL=sqlite:///<store copy>
landscape screen --scope <pack copy> --rescreen-changed --limit 30   # run 1433
landscape screen --scope <pack copy> --rescreen-changed --limit 30   # run 1434, the one retry pass
```

## Runs

| Run | rc | Calls | Result |
| --- | --- | --- | --- |
| 1433 | 1 | 26 (all HTTP ok) | screened 25, unchanged 13, skipped 2 (no text), errors 1 |
| 1434 (retry) | 1 | 1 | screened 0, unchanged 38, errors 1 (same entity) |

Errors by kind: 1 `ScreenError` (reply had no `enough_text` field), the same entity in both runs; at
temperature 0 the retry got the same kind of reply. This entity was also an r666 error (then
`LlmSchemaError`, invalid JSON). It keeps its old status and stays owed. rc 1 reflects that error.

Spend (from `llm_call`, conservative rates): run 1433 0.0718 USD (77 404 tokens in, 16 528 out),
run 1434 0.0020 USD (2 101 in, 489 out). Total 0.074 USD, under the 0.20 cap. The `local` backend
writes no line to the CS-01 cloud ledger.

## Verdicts before and after (store copy, all 43 entities)

| Status | Before | After |
| --- | ---: | ---: |
| in_scope | 17 | 15 |
| out_of_scope | 17 | 18 |
| borderline | 5 | 3 |
| insufficient_text | 0 | **3** |
| unscreened (no text) | 2 | 2 |
| merged | 2 | 2 |

Changed statuses (7 of 25 screened): out_of_scope -> insufficient_text 2, in_scope -> insufficient_text 1,
borderline -> out_of_scope 2, borderline -> in_scope 1, in_scope -> borderline 1, in_scope -> out_of_scope 1.
Model, provider and prompt version differ from the earlier verdicts, so the run cannot say which caused a change.

## Outcome

A store screen run now shows the outcome: 3 `insufficient_text` verdicts of 38 screened entities
(13 in r666 + 25 here), LLM-built. That meets the "store run shows insufficient_text" part of SC-06;
whether the item is ticked is the planner's call. Whether these 3 are right (the pages really are
thin) is not checked.

## Residuals

- 1 entity still owed: deepseek omits `enough_text` for it, repeatably at temperature 0. Treated as a
  retryable error, as designed; no code defect found, no code changed.
- Mosaic treatment of `insufficient_text` is still open (today counted as in scope, r662 nit).
- Runs 1433 and 1434 are stored `failed` on the copy because each had an error; only the copy is affected.
