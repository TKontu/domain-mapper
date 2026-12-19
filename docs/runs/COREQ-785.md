# COREQ-785: should the judge also accept words from the passage around the quote? (`COREQ-783` c)

Round 785, 2026-12-19, 4.9693 USD of at most 5.80. Aggregates only (D-003); rule, scripts, stores and replies stay under `.agent-runs/785/judge-c/` (gitignored).
**Answers, judge and reference are all LLM-built; no domain expert has checked them.**

## Result

**Today's wording stays: the judge counts only words of the quote.** By its own rule the comparison decides nothing, because both runs of the new wording stopped early. The missing answers could not have changed that outcome: the new wording had already confirmed more wrong cells than today's, and further answers can only add confirmations.

| Run (all with limited reasoning) | Right cells confirmed (of 40) | Others confirmed (of 52) | Quotes answered (of 231) | USD |
| --- | ---: | ---: | ---: | ---: |
| Today's wording, 1 | 25 | 5 | 231 | 1.1832 |
| Today's wording, 2 | 25 | 7 | 231 | 1.2243 |
| With passage and heading, 1 | 29 | 9 | 219 | 1.3384 |
| With passage and heading, 2 | 24 | 10 | 191 | 1.2234 |

| Condition, fixed before the first call | Measured | Met |
| --- | --- | --- |
| 1. Mean gain in right cells larger than the variation between two runs of one wording, and at least 3 | 1.5, variation 5 (from the incomplete runs) | no |
| 2. No more wrong cells confirmed on average | 9.5 against 6.0 | no |
| 3. At least 224 quotes answered in every run | 219 and 191 | no |

## What it shows (describes, decides nothing)

- **Only the 74 cells that all four runs judged completely** (28 right, 46 others): today's wording confirms 17 and 17 right, 5 and 7 others; the new one 19 and 20 right, 9 and 10 others. So the new wording gains 2 to 3 right cells and adds 2 to 5 wrong ones.
- **Cells that meet their rule only with the passage:** the new wording confirms 6 of 7 in both runs, today's 2 and 3. It does what it was built for, but it lets through more of the rest.
- **Second scope** (6 cells): the new wording confirms 3 of the 4 right ones and 1 of the 2 others in both runs; today's wording 0 and 1 right ones and none of the others. Too few cells for a rate.
- **Example run** (26 cells): here the new wording is worse on both sides: 9 and 10 of 14 right cells instead of 12 and 12, and 8 and 8 of 12 others instead of 5 and 7.
- **Limited reasoning:** no call was cut at the output limit in any of the four runs. Today's wording with `low` confirms 25 of 40 and 5 or 7 of 52; the stored run at the default setting confirmed 24 and 4. The default was not run again beside it, so this does not decide about `low` (`JUDGECUT-781`).
- Calls with a reply that could not be used: 2, 4, 0 and 3. The second pass answered all of them in the complete runs.

## Why two runs stopped early

The planner's script kept the worst-case price (0.046 USD per quote) free for all quotes of the next cell; the real price was about 0.0055 USD. So the runs stopped with 0.11 and 0.23 USD left and 12 and 40 quotes open. This is a fault of the script, not of the judge or the engine. The run was not repeated or extended: the operator halted development in this round, and condition 2 would fail anyway.

## Limits

- 92 cells, 6 of them from the second scope; one judge model; reference by two LLM readers.
- The result holds for limited reasoning.
- The automatic repeat of `JUDGERETRY-783` was not exercised: it does not apply to a run that already uses `low`.

## Next (after the halt)

No further tuning of this wording on these cells. The option `support-check --proof passage` is not used by any default; it is removed unless a new idea needs it (`PROOFFLAG-785`). The second small run of the second scope (`COREQ-783` e) uses today's judge; its cap is still the operator's decision (`second-run-cap-r784`).
