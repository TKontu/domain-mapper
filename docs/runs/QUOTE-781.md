# QUOTE-781: the judge must copy the words that meet each condition (`QUOTE-780`), and the borderline entities read in full (`TRIAGE-779`)

Round 781, 2026-12-19, trial code at `dedca3a` (PR #1598). Paid: **6.0597 USD** (probe 1.1588, the one deciding run 4.8745 with a cap of 5.70, screening 0.0264); local judge 0 USD. Aggregates only (D-003); cells, readings, stores, recorded replies, drivers and logs stay under `.agent-runs/781/` (gitignored).
**Reference, conditions and judges are all LLM-built; no domain expert has checked them.**

## Result

**The pass rule was not met.** The judge now confirms almost nothing that is wrong, but it also turns away too many right cells, and a third of what it confirms meets the rule only partly. As fixed beforehand, the wording is not tuned further.

| Pass rule, 120 unread cells, paid judge | Bar | Result | |
| --- | ---: | ---: | --- |
| Failing cells not confirmed | 80% | 98% (58 of 59) | met |
| Right cells kept | 80% | 59% (16 of 27) | **not met** |
| Confirmed cells that meet the rule | 70% | 67% (16 of 24) | **not met** |

## Method

- For every condition of a rule the judge copies the words of the quote that meet it, then answers. Code counts a "yes" only if the words stand in the quote.
- **New reference:** the 120 withheld cells on 18 topics (41 entities, 312 quotes) that nobody had read; the 185 cells of round 779 were all published ones. Two LLM readers in separate contexts read all 120 against the rules, from the quotes alone, without the judge's earlier answers. They agreed on 115 (kappa 0.93); in the other 5 the lower verdict was taken, as the reading guide says. 27 meet their rule, 34 partly, 59 fail.
- "Partly" was defined with examples, and the pass rule written down, before the reading. The reference was frozen before any judge call, code and conditions before the deciding run. The conditions are those of round 780, not reworded.
- Judge: `MiniMax-M3.1-Flash`, one run in 3 shards. All 185 cells of round 779 served as development set.

| Cells, judge | Meets: confirmed | Partly: confirmed | Fails: confirmed |
| --- | ---: | ---: | ---: |
| Development, 185, local `gemma-26b` | 67 of 90 | 16 of 44 | 14 of 51 |
| Development, 30 of 185, paid (probe) | 14 of 19 | 1 of 4 | 0 of 7 |
| **Unread, 120, paid** | **16 of 27** (2 without a verdict) | **7 of 34** (3 without a verdict) | **1 of 59** |
| of these: never judged before, 33 | 10 of 13 | 6 of 16 | 0 of 4 |
| of these: refuted or unsure before, 74 | 1 of 8 | 0 of 13 | 1 of 53 |
| of these: held back for another reason, 13 | 5 of 6 | 1 of 5 | 0 of 2 |

## What it shows

- **Copying works.** Of 181 "yes" answers to a condition, 1 had words that do not stand in the quote. The gain comes from the question asked, not from the check in code: bare headings are refused now.
- **What is left is the line between "meets" and "partly".** 23 of the 24 confirmed cells are at least partly right. In 6 of the 7 partly right ones both readers had said "partly" independently.
- **The 11 right cells lost:** 2 had no verdict because the reply was cut off, 2 need several quotes together, 7 were refused on a quote that the readers found enough.
- **Combining conditions across the quotes of a cell** (secondary analysis, fixed before the run) does not help enough: 18 of 27 kept, 18 of 28 confirmed ones right (64%).
- **"Some conditions met" is not the same as "partly".** 26 cells have some but not all conditions met by one quote: 5 meet their rule, 10 partly, 11 fail. Such cells cannot simply be shown as "partly"; the reader of the map has to see which condition is shown, and by which words.
- **The local judge is not a substitute:** on the development set it confirms 14 of 51 failing cells.

## Limits

- The unread cells were all withheld before, so fewer of them meet their rule than on the map. This makes the third rule harder here. In the group that had never been judged it is 10 of 16 (63%), also below the bar.
- The unread cells are from the same 61 entities as the development set. They are used up as a test now.
- The readers found that 4 of the 27 right cells need several quotes together, which the code cannot combine. The judge confirmed 2 of them on one quote all the same.
- 25 of 335 paid judge calls of the deciding run ended at the output limit of 4,096 tokens without an answer: 1.06 USD, 22% of its cost.
- Everything ran on SQLite. PostgreSQL was not run.

## The 12 borderline entities of the round-779 search

| Step | Result | Cost |
| --- | --- | ---: |
| HTML-only crawl (lane `m2triage781`, exit 0) | 12 of 12 entities, 12 -> 108 snapshots, no PDFs | 0 |
| Screened again on the full text (lane `m2screen781`, exit 0) | 2 `in_scope`, 6 `borderline`, 4 `out_of_scope`, 0 errors | 0.0264 USD |

Reading more pages settled 6 of the 12, and only 2 need an assessment instead of 12. The verdicts are LLM-built. They stand in a store copy (`.agent-runs/781/triage/screen.sqlite`), where the 12 were set back to `unscreened` first.

## Unloading the local model (`LLMUNLOAD-780`)

With a plain model name the model server picks the card, and the gateway unloads only the exact card id; the plain name gets HTTP 404. The model of round 780 was still loaded 30 minutes later (not gone, as first recorded) and was unloaded by its exact id. With the first version of PR #1597 the development run above ended with `unloaded c0.gemma-26b` after a claim on the plain name. The review then found that another project's copy could be unloaded when the model is on both cards; the merged version fixes this. The merged version has passed its tests (with fakes) but has not been seen live yet: lane `unload781` is queued for a card. The model on both cards and another holder have not been seen live at all.

## What carries over to another scope pack

- **Carries over (engine and method):** `conditions` as an optional field of any criterion, one answer and the proving words per condition, the check in code, the prompt text (it names no domain), and the way of testing: two blind readers, "partly" defined beforehand, pass rule and wording frozen before one paid run.
- **Tuned to this pack:** the text of the conditions, worded and reworded on this pack's cells in round 780. A new pack has to write its own.
- **Not known:** whether the percentages hold elsewhere. They come from one pack and one paid judge. `GP-04` measures the same figures on `scopes/_example`.

## Next

The operator asked on 2026-12-19 not to dig into one case if the work does not generalise. So:

1. `GP-04`: a small end-to-end run of `scopes/_example` without any change to `core/`.
2. `PARTLY-781`, engine part only: keep the answer and the words per condition, and show on the map which conditions are proven and by which words, instead of one "confirmed".
3. Judging the private scope's cells again, its 2 new `in_scope` entities and the older `borderline` ones wait until `GP-04` has been read.
