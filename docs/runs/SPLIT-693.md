# SPLIT-693: call splitting against pages (round 695 / A1)

Follow-up of RECRAWL-691. Base 48fba29. Aggregates only (D-003); every item, verdict and label is
LLM-built. **Result: partial. The item counts separate the two effects; the fill does not exist.
On the same baseline pages, 8 pages per call gave 1,399 verified items against 375 in one call per
provider (+1,024). The re-crawled pages added 164 more. Both allowed taxonomy calls were refused by
the validator, so no shared labels, no map and no fill figure were produced.** Spend 4.8805 USD
(cap 6).

## Input (private, gitignored `.agent-runs/695/a1/`)

Copies of the RECRAWL-691 store, pack, env and item files and of the baseline bundles; all sha256
matched, and the source store and source bundles were unchanged after the run. Extractor family
deepseek, judge family minimax, direct provider routes. No GPU work.

| Set | Pages | Extractor calls | Source |
| --- | --- | --- | --- |
| (a) | baseline, 692 | one per provider | existing (375 verified) |
| (b) | baseline, 692 | at most 8 pages each, 86 calls | **new, this run** |
| (c) | re-crawl, 758 | at most 8 pages each | existing, RECRAWL-691 (1,563 verified) |

Of the 692 and 758 pages, 49 and 57 are duplicates stored without text, which the extractor skips.

## Runs

| Step | llm_call rows (errors) | USD | Wall | Outcome |
| --- | ---: | ---: | ---: | --- |
| dry run | 0 | 0 | - | estimate 5.0839 USD |
| extract (b), 22 providers | 345 (20) | 4.6001 | 70 min 52 s | rc 0, no provider error |
| taxonomy 1, union of 3,272 items | 1 (0) | 0.1396 | 2 min 59 s | refused: 1 item under two service labels |
| taxonomy 2, same input | 1 (0) | 0.1408 | 2 min 56 s | refused: 2 items under two service labels |

`llm_call`: 4,165 rows / 45.7132 USD before, 4,512 rows / 50.5937 USD after (+347 rows, +4.8805 USD).
Extraction cost per set: (a) 1.7622 USD, (b) 4.6001 USD, (c) 5.2697 USD.

- **Failed groups:** 0 of 86. **Pages dropped:** 2, one provider over the input cap.
- **Judge failures:** 20 judge calls truncated at 4,000 output tokens (0.8332 USD). The built-in
  split retry recovered them; 0 grounded items left unjudged.

## Verified items

| 22 providers with a dossier | (a) | (b) | (c) |
| --- | ---: | ---: | ---: |
| Total | 375 | 1,399 | 1,563 |
| Min / median / max per provider | 7 / 16 / 23 | 3 / 72 / 102 | 6 / 79 / 106 |
| Service items | 225 | 908 | 994 |
| Business-model items | 150 | 491 | 569 |
| Accepted share of grounded items | 75.2% | 84.4% | 82.4% |
| Distinct pages cited | 186 | 409 | 455 |

| Difference | Items | Providers up / down / same | Min / median / max |
| --- | ---: | ---: | ---: |
| (b)-(a) call splitting, plus run variance | +1,024 | 21 / 1 / 0 | -4 / 56.5 / 86 |
| (c)-(b) pages, plus run variance | +164 | 14 / 8 / 0 | -43 / 4.5 / 60 |
| (c)-(a) both | +1,188 | 21 / 1 / 0 | -1 / 60.5 / 90 |

Without the provider re-extracted in PDFFILL-670: 359, 1,326 and 1,485 items; (b)-(a) is +967
(20 up, 1 down) and (c)-(b) is +159 (13 up, 8 down). The picture is the same.

So 86% of the extra items in (c) over (a) come with call splitting and 14% with the new pages. The
page effect is small and mixed: 8 of 22 providers have fewer items on the re-crawled pages. One run
per provider cannot tell it from run variance.

## Likely reason: the item limit is per call

The extractor prompt asks for at most 15 items per list **per call** (`MAX_ITEMS`). In (a), 19 of 22
service lists hold exactly 15 proposed items and one holds 16. In (b), 21 of 22 hold more than 15.
One call per provider was therefore cut by the limit, and splitting raises that limit along with
shortening the input. This run cannot say which of the two matters more. A higher limit in a single
call was not tested.

## Fill: not measured

`--max-tokens` was 200,000; the two answers used 55,058 and 55,658, so neither was truncated. Both
are saved. The validator allows a service item under one label only. The answers broke that for 1 of
1,932 and 2 of 1,945 assigned service items. Nothing else was found wrong with either answer beyond
a few references to items of another kind (4 and 1), which TAX-693 drops. `--from-raw` applies the
same rule, so it would refuse them again. The assignment allows two calls and then a report without labels, so
the answers were not repaired by hand and no fill was computed from them.

Not available for this reason: fill per group and overall, fill on a fixed column set, cells gained
and lost per provider, the validated unassigned share per set, and cost per extra filled cell.

A warning for the later comparison, read from the refused answers only: on identical input the two
calls returned 33 and 29 sector labels with 464 and 213 sector references. Sector labelling varies
a lot between calls, so sector fill from a single taxonomy will be uncertain.

## Recommendation

**Should `--pages-per-call 8` become the default? No, not yet.** It clearly yields more verified
items, but the question was fill, and that is unmeasured. Cost per extra filled cell: not available.
Cost per extra verified item: 0.0028 USD for splitting ((b)-(a), 2.8379 USD more per run of 22
providers, 2.6 times the cost) and 0.0041 USD for the re-crawled pages ((c)-(b), 0.6696 USD more).
RECRAWL-691 saw items grow 4.2 times and filled service and sector cells only 1.25 times, so items
must not be read as fill. No default was changed.

Proposed next steps for the planner:

1. Decide how the validator treats an item under two labels when very few are affected (for example
   drop and count them up to a small limit, as TAX-693 does for wrong-kind references). Then
   `--from-raw` on the two saved answers gives the fill comparison for **0 USD**; the two answers
   also show how much the labels alone move it.
2. If splitting is then worth its cost, test a higher item limit in one call as a cheaper option.

## Confounds and residuals

- One run per provider and set; run-to-run variance is not measured.
- (a) is older: it was judged with a limit of 8,000 output tokens (4,000 in (b) and (c)), has one
  failed judge batch (8 grounded items unjudged) and one provider re-extracted on other bundles.
- Duplicates: rows with the same provider, kind and text but another URL are 0, 12 and 5 in (a), (b)
  and (c). Near-duplicates with other wording were not measured; part of the gain may be repetition.
- The saved answers, item files and the analysis scripts are only in the private run directory of
  this worktree. They must be kept until step 1 is done.
- No assessment, no capability-map render, nothing published.
