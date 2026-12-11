# SCOWED-681: screen the one SC-06 entity still owed (round 681 / A1)

Item SC-06. Base 6455490. Follows SC06-REST-668, residual "1 entity owed (ScreenError)". Since then
SCRETRY-673 (malformed output retried) and RESCREEN-674 (invalid-JSON `LlmSchemaError` retried too)
are on main. Aggregates only (D-003). The verdict is LLM-built; nobody checked it. Primary and served
stores, scopes/fa and other lanes' worktrees were not written.

## Setup (private, not tracked)

The r668 store copy survived in lane worktree r668a2 (after runs 1433/1434). It and its pack were
copied (read only from that worktree) into the gitignored `.agent-runs/681/a1/`. Same route as
SC06-REST-668: `local` backend pointed at the deepseek provider endpoint through per-process env
only (`.env` never printed), `DM_LOCAL_MODEL=deepseek-v4-flash`, conservative rates 0.5/2.0 USD per
Mtok (not billed figures), `DM_LLM_TIMEOUT_S=120`, `DM_LLM_BUDGET_USD=0.05`, temperature 0.

```sh
export DM_DATABASE_URL=sqlite:///<store copy>
landscape screen --scope <pack copy> --rescreen-changed --limit 5   # run 1435
```

## Run

| Run | rc | Calls | Result |
| --- | --- | --- | --- |
| 1435 | 0 | 1 (HTTP ok) | screened 1, unchanged 38, skipped 2 (no text), errors 0 |

The owed entity was screened on the first call: the reply was valid and carried `enough_text`, so
no retry was used (the SCRETRY-673 retry was not exercised here). Same input size as r668 run 1434
(2 101 tokens in), shorter output (262 vs 489 tokens out). Only one run was needed of the 2 allowed.

New status: in_scope (confidence 0.90), unchanged from its earlier status; stored with `enough_text`.
Store copy totals unchanged: in_scope 15, out_of_scope 18, borderline 3, insufficient_text 3,
unscreened (no text) 2, merged 2.

Spend (from `llm_call`, conservative rates): 0.0016 USD (2 101 in, 262 out), under the 0.05 cap.
The `local` backend writes no line to the CS-01 cloud ledger.

## Outcome

All 39 entities with text on the store copy now have a verdict under PROMPT_VERSION v2 (13 in r666,
25 in r668, 1 here). The "1 entity owed" residual is cleared. The prompt hash is identical to r668 run 1434 and the model name is the same, yet that reply lacked
`enough_text` and this one did not; the cause (likely provider-side) is not observable. No code changed.

## Residuals

- Mosaic treatment of `insufficient_text` still open (r662 nit).
- The SCRETRY-673 validation retry is seen live only in RESCREEN-674, not here.
