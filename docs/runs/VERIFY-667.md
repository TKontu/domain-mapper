# VERIFY-667: crawl and screen the 80 new llm_recall entities, verified-only recall estimate

Round 667/A2, item CAPMAP-582 (follows `docs/runs/RECALL-665.md`), base `6a337c1`. Input: a copy of
the round-665 store and pack (after recall and resolve) in the gitignored `.agent-runs/667/a2/`;
primary and served stores, the scope checkout, the source copy and other lanes were not touched.
Aggregates only (D-003). Every screen verdict is LLM-built (deepseek-v4-flash); nothing is
expert-judged.

## Cohort

Entities whose only channel is `llm_recall`: 80 (79 unscreened + 1 already merged before this run,
left as is). Two other unscreened entities (list, list+llm_recall) were swept up by the same stages;
both had no fetchable text.

## Commands

`.env` loaded into the process env only; `DM_DATABASE_URL` pointed at the copy; `RAW_STORE_DIR`
set to a lane directory outside the worktree (the default inside a linked worktree is refused).

| Step | Command | rc | Result |
| --- | --- | --- | --- |
| dry run | `landscape crawl/screen/verify --scope <pack copy> --dry-run` | 0 | plan only (no entity count is printed) |
| crawl 1 | `landscape crawl --scope <pack copy>` | 2 | `MINERU_URL` not set (pack has `max_documents: 10`) |
| crawl 2 | same, pack copy set to `max_documents: 0` | 1 | `RAW_STORE_DIR` inside worktree refused |
| crawl 3 | same, `RAW_STORE_DIR` set | 124 | outer 50 min timeout; 532 pages ok, 21 boilerplate, 31 skipped |
| crawl 4 | same (done units skipped) | 0 | 104 pages ok, 4 boilerplate, 3 skipped, 91 entities skipped as done |
| screen 1 | `landscape screen --scope <pack copy> --jobs 4` | 1 | screened 60, skipped 17 (no text), errors 4 (output missing `enough_text`) |
| screen 2 | same (retry of the 4) | 0 | screened 4, skipped 17, errors 0 |
| verify | `landscape verify` | - | not run: the stage is a stub (plan only); "verified" is defined below |

Screen model: deepseek-v4-flash through the local (OpenAI-compatible) path with the gateway URL and
key overridden to the DeepSeek endpoint in the process env (as in RECALL-665); rates 0.5/2 USD per
Mtok; per-run cap `DM_LLM_BUDGET_USD` 0.60, then 0.40.

## Counts (80 llm_recall-only entities)

| Outcome | n |
| --- | --- |
| fetchable, text stored | 64 |
| no snapshot (404, robots, no text) | 15 |
| merged before this run | 1 |
| in_scope (not borderline, enough text) = **verified** | **10** |
| borderline (6 leaning in, 1 leaning out) | 7 |
| out_of_scope | 40 |
| insufficient_text (screened, not enough text) | 7 |

"Verified" here = fetchable homepage text, LLM-built screen verdict in_scope, not borderline, enough
text. No existence check beyond the fetch and no expert review. Precision of the raw recall output
for the new entities: 10/80 = 12.5% (LLM-built).

## Recall estimate, pooled stratum `<all> x <all>`

After: on a second copy, `llm_recall` candidates were deleted unless their entity is `in_scope`
(91 deleted; 29 candidates on 17 entities kept: the 10 verified new plus 7 earlier in_scope entities
also recalled). List and search were not filtered.

`landscape recall-estimate --key entity`, rc 0 both:

| Pair | before n1/n2/m, N-hat (sd) | after n1/n2/m, N-hat (sd) |
| --- | --- | --- |
| list/llm_recall | 25/95/10, 225.9 (46.8) | 25/17/4, 92.6 (29.2) |
| list/search | 25/18/2, 163.7 (71.1) | unchanged |
| llm_recall/search | 95/18/7, 227.0 (55.4) | 17/18/5, 56.0 (14.6) |

Observed 121 -> 51. Domain key (rc 0): list/llm_recall 225.9 -> 92.6; llm_recall/search
259.6 (m 6) -> 84.5 (m 3); list/search no overlap.

## Cost

68 screen calls, all ok, 0.166 USD (llm_call rows of the two screen runs). Cap 0.60 USD, not
reached. Crawl made no model calls.

## Residuals

- The filter is one-sided: list and search still include out_of_scope and borderline entities,
  so the after-N-hats mix a verified channel with unverified ones and are not a population figure.
  Next: filter every channel to in_scope (or add a `--status` option to `recall-estimate`).
- 15 recalled entities had no fetchable page and 7 had too little text; their existence is
  unconfirmed, not refuted. PDFs were not parsed (`max_documents: 0` on the copy, no MinerU).
- 7 borderline verdicts are unresolved (no human review by ruling); one screen run per entity.
- 4 transient screen outputs omitted `enough_text`; a retry fixed all 4. Not treated as a code
  defect.
- The timed-out crawl left its run row in `running` on the copy (copy only).
- The merged entity kept its earlier verdict and was not re-screened.
- No code changes.
