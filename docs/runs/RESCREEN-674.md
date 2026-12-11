# RESCREEN-674: deepseek re-screen of older non-deepseek / pre-`enough_text` verdicts

Round 674/A1, item CAPMAP-582 (follows `docs/runs/VERIFY-671.md`, residual "older store verdicts
from other screen models need a deepseek re-screen"), base `79439c7`. Input: a copy of the newest
store in the M1 lineage (the VERIFY-671 store, after its re-screen, before its verified-only
filter), its pack and raw-store directory, copied read-only into the gitignored `.agent-runs/674/a1/`.
The PostgreSQL default store was not reachable and was not used; primary and served stores, scopes/fa
and other lanes' worktrees were not written. Aggregates only (D-003). Every verdict is LLM-built;
nothing is expert-judged.

## Premise checks

| Premise | Result |
| --- | --- |
| (1) store records the screening model per verdict | **indirectly true**: `screen_result` has no model column; each verdict's `run_id` maps to exactly one model in `llm_call` (purpose `screen`) for all 7 screen runs |
| (2) entities whose latest verdict is non-deepseek or predates `enough_text` | 25: 23 live entities screened by deepseek-v4-flash on 2026-12-07 with `enough_text` NULL (channels: list 23, of which also llm_recall 9, search 2); 2 merged-away entities with a qwen3.5-4b verdict (no candidates of their own; survivors carry their own verdicts) - not re-screened |

No live entity has a latest non-deepseek verdict any more (VERIFY-671 re-screened the 16 qwen search
ones); the 23 were re-screened because their verdicts predate `enough_text`.

## Commands

`.env` loaded into the process env only; `DM_DATABASE_URL` at the copy; gateway URL/key overridden
to the DeepSeek endpoint; rates 0.5/2 USD per Mtok; `DM_LLM_BUDGET_USD` 0.40 (the cap).

| Step | Command | rc | Result |
| --- | --- | --- | --- |
| baseline | filter copy (VERIFY-671 rule: keep candidates whose entity is `in_scope`) + `landscape recall-estimate --key entity` / `--key domain` | 0, 0 | reproduces VERIFY-671 deepseek-only exactly (observed 26 / 28) |
| reset | 23 entities set to `unscreened` on the copy (old `screen_result` rows kept) | - | - |
| dry run | `landscape screen --scope <pack copy> --dry-run` | 0 | plan only |
| screen 1 | `landscape screen --scope <pack copy> --jobs 4` (base code incl. SCRETRY-673) | 1 | screened 22, skipped 17 (no text), errors 1 (`LlmSchemaError`: output not valid JSON) |
| fix | invalid-JSON output now retried within `PARSE_ATTEMPTS` (TDD, this PR) | - | - |
| screen 2 | same, `--jobs 2`, fixed code | 0 | screened 1, errors 0 |
| estimate | filter + `recall-estimate` on a second copy | 0, 0 | below |

**Retry (SCRETRY-673) live sighting:** screen 1 made 25 calls for 23 entities with no cache hits:
2 validation retries happened and both succeeded on the second attempt. The one invalid-JSON output
was not retried by the base code (it is an `LlmSchemaError` from the adapter, not a `ScreenError`);
fixed here. Screen 2: 1 call, no retry.

## Old -> new outcome (23 entities)

| old \ new | in_scope | out_of_scope | insufficient_text |
| --- | --- | --- | --- |
| in_scope (11) | 7 | 3 | 1 |
| borderline (3) | 0 | 3 | 0 |
| out_of_scope (9) | 0 | 8 | 1 |

No borderline outcomes in the new verdicts; none moved into in_scope.

## Verified entities per channel

| Channel | VERIFY-671 (deepseek only) | after re-screen |
| --- | --- | --- |
| list | 11 | 7 |
| search | 7 | 6 |
| llm_recall | 16 | 15 |
| observed (entity / domain key) | 26 / 28 | 22 / 23 |

## Recall estimate, pooled stratum `<all> x <all>`, entity key

| Pair | before n1/n2/m, N-hat (sd) | after n1/n2/m, N-hat (sd) |
| --- | --- | --- |
| list/llm_recall | 11/16/4, 39.8 (10.7) | 7/15/3, 31.0 (8.8) |
| list/search | 11/7/2, 31.0 (11.0) | 7/6/1, 27.0 (11.8) |
| llm_recall/search | 16/7/4, 26.2 (5.7) | 15/6/3, 27.0 (7.1) |

Domain key after (observed 23): list/llm_recall 7/15/3, 31.0 (8.8); list/search m 0, no estimate;
llm_recall/search 15/6/2, 36.3 (12.7).

**Population figure (verified, all verdicts deepseek with `enough_text`, entity key): about 27-31
in-scope providers** for the pooled FI stratum, against 22 verified observed (was 26-40 against 26).

## Cost

26 screen calls (25 in screen 1, 1 in screen 2), 1 error row, 0 cache hits: 0.0692 USD (`llm_call`
rows since the run start). Cap 0.40 USD (DM_LLM_BUDGET_USD), not reached. No crawl, no local compute (no gq lease needed).

## Residuals

- m 1-3: every N-hat is fragile; list/search rests on one overlap.
- Chapman independence: channels favour visible providers, so the figures are likely lower bounds.
- One screen run per entity; 3 in_scope -> out_of_scope and 3 borderline -> out_of_scope flips are
  not re-checked by a second model (judge family != extractor still owed for verdicts).
- 17 entities still have no fetchable text; 2 merged-away entities keep their old qwen rows (no effect
  on the estimate).
- The fix is seen on real data only for the one entity in screen 2 (which returned valid JSON
  first time); the retry path itself is unit-tested only.
