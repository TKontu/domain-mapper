# SC06-LIVE-666: first store screen run after PR #824 / #1225 (round 666 / A1)

Item SC-06. Base 710eada. Aggregates only (D-003). All verdicts are LLM-built; nobody checked them.
The primary and served stores, scopes/fa, the source copy and lane r665a1's worktree were not touched.

## Setup (private, not tracked)

Store and pack copied from `.agent-runs/660/a2/` (UK01-APPLY-660 copy) into `.agent-runs/666/a1/`.
The `.env` was loaded into the process environment only (never printed).

**Model routing (deviation from the prompt's `--cloud`):** in this code `screen --cloud` builds the
Anthropic backend (`build_llm` "cloud"), not deepseek. To follow the Op rulings (non-Anthropic cloud
model, no local GPU), the run used the `local` backend pointed at deepseek, as in M1-06, through
per-process env only: `DM_LOCAL_MODEL=deepseek-v4-flash`, rates 0.5/2.0 USD per Mtok (conservative,
not billed figures), `DM_LLM_BUDGET_USD=0.30`. So temperature 0 was sent (local path), and the unit
digest is the local one.

```sh
export DM_DATABASE_URL=sqlite:///<store copy>
landscape screen --scope <pack copy> --dry-run [--rescreen-changed]   # plan only, prints no count
# attempt 1 (run 1431): gateway endpoint
landscape screen --scope <pack copy> --rescreen-changed --limit 15
# attempt 2 (run 1432): gateway URL/key -> provider endpoint, DM_LLM_TIMEOUT_S=120
landscape screen --scope <pack copy> --rescreen-changed --limit 15
```

## Step 1: what is owed

`--dry-run` prints the settings and not a count, so the owed count was taken offline with the real
`_screen_unit_digest` / `is_screen_owed` / `load_entity_text`: all 39 entities with text are owed
under `--rescreen-changed` (their verdicts predate PROMPT_VERSION v2), 2 have no text, 2 are merged.
No work units were reset.

## Step 2: runs

| Run | Endpoint | rc | Calls | Result |
| --- | --- | --- | --- | --- |
| 1431 | shared gateway | stopped by the executor | 1 error (`LlmTimeout`, 600 s) | 0 verdicts; run row left `running`, its unit `failed` |
| 1432 | provider endpoint | 1 | 16 (14 ok, 2 error) | screened 13, errors 2, unchanged 0 |

Run 1432 errors: 1 `LlmSchemaError` (reply not valid JSON) and 1 `ScreenError` (reply had no
`enough_text` field). Both entities keep their old status and stay owed.

Spend (from `llm_call`, at the conservative rates): 0.041 USD for run 1432 (39 316 tokens in,
10 549 out), 0 for run 1431. Total 0.041 USD, under the 0.30 cap. The `local` backend writes no line to the
CS-01 cloud ledger.

## Step 3: verdicts before and after (store copy, all entities)

| Status | Before | After |
| --- | ---: | ---: |
| in_scope | 22 | 17 |
| out_of_scope | 14 | 17 |
| borderline | 3 | 5 |
| insufficient_text | 0 | **0** |
| unscreened (no text) | 2 | 2 |
| merged | 2 | 2 |

Changed statuses (6 of 13 screened): in_scope -> out_of_scope 4, in_scope -> borderline 1,
out_of_scope -> borderline 1. The model, provider and prompt version all differ from the earlier
verdicts, so the run cannot say which of these caused a change.

## Outcome

No `insufficient_text` verdict appeared in 13 entities, so SC-06 stays partial. Round 651 (Anthropic
cloud, another store copy) saw 3 of 39.

## Residuals

- 26 entities on the copy are still owed: 24 never sent plus the 2 errors. A run over the rest
  (about 0.08 USD at the same rates) is the cheapest next chance to see the outcome.
- `screen --cloud` is Anthropic-only. Screening on deepseek needs the env re-point above. Whether
  the screen should get a named-model route (RD-00) is a planner question.
- The shared gateway's `deepseek-v4-flash` did not answer within 600 s (also seen in M1-06).
- deepseek sometimes leaves out `enough_text` or returns invalid JSON (2 of 15). These were
  handled as retryable errors. No code defect was found, and no code changed.
- Mosaic treatment of `insufficient_text` is still open (operator/planner decision). Today the mosaic
  counts it as in scope (r662 nit).
- Run 1431 on the copy stays `running` because its process was stopped. Only the copy is affected.
