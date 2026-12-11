# RECRAWL-689: facts-only re-run, model probes (round 689 / A1)

> Correction (round 691): the deepseek timeouts here and in r687a1 were a routing fault. The model
> name had no provider prefix, so the calls went to the local gateway, which hangs on any request
> for it. `deepseek/deepseek-v4-flash` (direct provider) answers. Options 1 and 2 below are moot.

RECRAWL-681 step (3), facts-only variant (planner decision r688). Base fb23e09. Aggregates only
(D-003). **Result: blocked. Both extractor models failed the long-call probe, and the full kimi-k2.6
run would cost more than the 5.5 USD stop line.** No dossier-extract run, taxonomy or render. Spend
0.1939 USD (6 USD cap).

## Input (private, gitignored `.agent-runs/689/a1/`)

Copy of the r687a1 run dir (`m1.sqlite`, `pack/`, `bundles/`, `env.sh`). The sha256 of every file
matched the source. `DM_DATABASE_URL` points at the copy. The r687a1 copy, the source and served
stores, scopes and other worktrees were not written. `dossier-sources` was already complete in
r687a1 (22 bundles, 758 pages, 13 capped at 40), so it was not re-run.

## Probes (entity with a 38-page bundle, the same one that failed in r687a1)

| Step | Model | Wall | Outcome | USD |
| --- | --- | ---: | --- | ---: |
| 1 | deepseek-v4-flash | 600 s | timeout (`DM_LLM_TIMEOUT_S` 600), 0 tokens | 0 |
| 2a | `kimi-k2.6` (no provider prefix) | 8 ms | HTTP 404: the name does not reach the kimi provider | 0 |
| 2b | `kimi/kimi-k2.6` | 195 s | answered, 35,348 in / 12,317 out, but `model output is not valid JSON`; 0 items | 0.1939 |

Step 2a fixed how the model name was given, not the model choice. The output (12,317 tokens) was
below the 16,000 extract limit, so the model was not cut off. The output was malformed.
Judge MiniMax-M3.1-Flash (family minimax), extractor family kimi, so the families differ. The kimi
rate 2/10 USD per M tokens is fitted exactly from the store's own 133 priced kimi-k2.6 rows.

## Cost gate (dry-run, 22 entities)

| Extractor | Input cap | Estimate (USD) |
| --- | ---: | ---: |
| deepseek-v4-flash (r687a1) | 100,000 | 3.02 |
| kimi-k2.6 | 100,000 | 6.97 |
| kimi-k2.6 | 80,000 | 6.93 |
| kimi-k2.6 | 60,000 | 6.89 |

At every cap the kimi estimate is above 5.5 USD, so the full run must stop before live calls
anyway. A lower input cap barely changes the estimate, because the reserved output and judge
calls dominate it.

## llm_call rows and spend (store copy)

Before: 3,762 rows, 39.7958 USD. After: 3,765 rows, 39.9897 USD (+3 rows, all `status=error`;
+0.1939 USD). Wall time of the probes: 13 min 46 s (20:59:22 to 21:13:08 UTC).

## Fill

Not measured. Nothing was extracted, so the PDFFILL-670 / CAPMAP-678 baseline stands: 54 columns,
20.4% (253/1242). Services 18.8%, sectors 14.9%, company facts 45.2%, accreditation 50.0%. No
max_pages or `--page-cap` proposal, because there is no fill change to base it on.

## Options for the planner / operator

1. Retry deepseek-v4-flash later (r687a1 and r689 together: 4 long calls failed, short calls answer),
   or raise `DM_LLM_TIMEOUT_S` above 600 s for this run only. The r687a1 HTTP 500 came at 1192 s.
2. Lower `--page-cap` / smaller bundles for deepseek, so calls are shorter. This trades away the
   deeper crawl that the experiment is testing.
3. kimi-k2.6 as extractor needs a cap above 6 USD (operator) and a fix or retry for its invalid JSON.
