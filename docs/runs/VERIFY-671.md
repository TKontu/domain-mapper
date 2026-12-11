# VERIFY-671: verified-only entities on every channel, population re-estimate

Round 671/A2, item CAPMAP-582 / RC-01 (follows `docs/runs/VERIFY-667.md`, residual "the filter
is one-sided"), base `3454b94`. Input: a copy of the VERIFY-667 store (`m1.sqlite`, after its
crawl and screen, before its llm_recall-only filter) and pack, copied read-only from lane
r667a2 into the gitignored `.agent-runs/671/a2/`. Primary and served stores, the scope checkout,
the source copy and other lanes were not touched. Aggregates only (D-003). Every verdict is
LLM-built; nothing is expert-judged.

## Premise checks

| Premise | Result |
| --- | --- |
| (1) list/search entities already carry screen verdicts | true for 41/43: list 23/25 screened (2 unscreened, no snapshot: VERIFY-667 crawl found no text), search 18/18 |
| (2) same model/policy as VERIFY-667 (deepseek-v4-flash) | **partly false**: list 23 and search 2 were screened by deepseek-v4-flash (run of 2026-12-07); search 16 by `c2.qwen3.5-4b` (run of 2026-12-04, before `enough_text` existed) |

Because of (2) the 16 qwen-screened search entities were re-screened with deepseek-v4-flash on the
copy (status reset to `unscreened` on the copy only; earlier rows kept). Both versions are reported.

## Commands

`.env` loaded into the process env only; `DM_DATABASE_URL` at the copy; gateway URL/key overridden
to the DeepSeek endpoint (as in VERIFY-667); rates 0.5/2 USD per Mtok; `DM_LLM_BUDGET_USD` 0.40.

| Step | Command | rc | Result |
| --- | --- | --- | --- |
| baseline | `landscape recall-estimate --key entity` / `--key domain` | 0, 0 | reproduces VERIFY-667 "before" |
| dry run | `landscape crawl/screen --scope <pack copy> --dry-run` | 0, 0 | plan only |
| crawl | not run: the 2 unscreened list entities were already crawled by VERIFY-667 (no text); the 16 have snapshots | - | - |
| screen 1 | `landscape screen --scope <pack copy> --jobs 4` | 1 | screened 14, skipped 17 (no text), errors 2 (output missing `enough_text`, same transient as VERIFY-667) |
| screen 2 | same, `--jobs 2` | 0 | screened 2, skipped 17, errors 0 |
| filter | on a second copy: delete candidates of every channel unless their entity status is `in_scope` | - | 117 deleted; 48 candidates on 26 entities kept |
| estimate | `landscape recall-estimate --key entity` / `--key domain` on the filtered copy | 0, 0 | below |

"Verified" = entity status `in_scope` (latest screen in_scope, not borderline, enough text).
The one merged llm_recall entity is excluded, as in VERIFY-667.

## Re-screen of the 16 search entities (qwen -> deepseek)

| Outcome | qwen (old) | deepseek (new) |
| --- | --- | --- |
| in_scope, not borderline | 12 | 6 |
| borderline | 0 | 2 |
| out_of_scope | 4 | 6 |
| insufficient_text | - | 2 |

Search verified after re-screen: 7 of 18 (was 13).

## Verified entities per channel

| Channel | all | verified (deepseek everywhere) |
| --- | --- | --- |
| list | 25 | 11 |
| search | 18 | 7 |
| llm_recall | 95 | 16 |

(llm_recall verified is 16, not 17 as in VERIFY-667: one entity in both llm_recall and search
moved to out_of_scope on the deepseek re-screen.)

## Recall estimate, pooled stratum `<all> x <all>`, entity key

| Pair | before (unfiltered) n1/n2/m, N-hat (sd) | verified all channels, mixed verdicts | verified all channels, deepseek only |
| --- | --- | --- | --- |
| list/llm_recall | 25/95/10, 225.9 (46.8) | 11/17/4, 42.2 (11.4) | 11/16/4, 39.8 (10.7) |
| list/search | 25/18/2, 163.7 (71.1) | 11/13/2, 55.0 (21.5) | 11/7/2, 31.0 (11.0) |
| llm_recall/search | 95/18/7, 227.0 (55.4) | 17/13/5, 41.0 (9.8) | 16/7/4, 26.2 (5.7) |
| observed | 121 | 32 | 26 |

Domain key (deepseek only, observed 28): list/llm_recall 11/16/4, 39.8 (10.7); list/search
m 0, no estimate; llm_recall/search 16/7/2, 44.3 (16.3). Before (observed 122): 225.9, no
overlap, 259.6 (70.5).

**Population figure (verified, deepseek-consistent, entity key): about 26-40 in-scope providers**
for the pooled FI stratum, against 26 verified observed. The three pairs span 26.2-39.8; the
range, not a single pair, is the honest figure. All m are 2-4, so the sds are wide.

## Cost

18 screen calls (16 first pass incl. the 2 with missing `enough_text`, 2 retry), all status ok, 0.0502 USD (llm_call rows since the run start). Cap
1.00 USD, not reached. No crawl, no local compute (no gq lease needed).

## Residuals

- Small overlaps (m 2-4): every N-hat is fragile; one changed verdict moves a pair by 5-15.
- Chapman independence: all three channels favour visible providers (positive dependence), so
  the figures are likely lower bounds.
- Borderline verdicts (list 3, search 2, llm_recall 10) are excluded, not resolved; one screen
  run per entity, no human review by ruling.
- 18 entities (2 list, 16 llm_recall) have no fetchable text; existence unconfirmed. PDFs not
  parsed.
- The qwen-to-deepseek re-screen halved search's verified count: verdicts from different screen
  models are not comparable; older store verdicts should be re-screened before any estimate.
- 2 transient outputs missing `enough_text` again (4 in VERIFY-667); a retry fixed both. Not
  fixed in code here; a parse retry inside `screen` would avoid the second run.
- No code changes.
