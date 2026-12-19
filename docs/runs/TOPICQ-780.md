# TOPICQ-780: judging published cells by the conditions of their rule (`TOPICQ-779` a and b)

Round 780, 2026-12-19, code at `3fb846e` (PR #1595). Paid: **4.3436 USD** (development half 2.1400, held-out half 2.2036, each capped at 2.60); local judge 0 USD. Aggregates only (D-003); conditions, stores, driver and logs stay under `.agent-runs/780/trial/` (gitignored).
Reference: the 185 published cells on 18 topics that were read in round 779 (docs/runs/M2-779.md, section 4). **Reference, conditions and judges are all LLM-built; no domain expert has checked them.**

## Result

**The pass rule was not met, so nothing is judged again at scale.** Judging by conditions raises the share of confirmed cells that meet their rule from 33% (26 of 78) to 51% (23 of 45) on the held-out half; the bar was 70%.

## Method

- `landscape support-check` now asks the judge for one answer per condition of a criterion (`conditions` in the rubric); code combines them. One to three conditions per topic were written from the rules.
- Cells split by organisation: even entity ids for development (107 cells, 258 quotes), odd ones held out (78 cells, 198 quotes). The pass rule was written down before the first call; the wording was frozen (digest recorded) before the held-out run, which was made once with the paid judge.
- Two wordings were tried on the development half. The second asks that the quote itself, not the text around it, meets the condition.
- Judges: `MiniMax-M3.1-Flash` (the one that decides what is published) and the local `gemma-26b`.

| Half, wording, judge | Meets: confirmed | Partly: confirmed | Fails: confirmed | Confirmed cells that meet the rule |
| --- | ---: | ---: | ---: | ---: |
| Development, first, local | 63 of 64 | 11 of 18 | 10 of 25 | 75% |
| Development, second, local | 62 of 64 | 6 of 18 | 10 of 25 | 79% |
| Development, second, paid | 56 of 64 (8 not judged) | 6 of 18 (2 not judged) | 3 of 25 (1 not judged) | 86% |
| **Held out, second, paid** | **23 of 26** | **17 of 26** | **5 of 26** | **51%** |
| Held out, second, local (exploratory) | 23 of 26 | 20 of 26 | 7 of 26 | 46% |

| Pass rule, held-out half, paid judge | Bar | Result | |
| --- | ---: | ---: | --- |
| Failing cells not confirmed | 80% | 81% (21 of 26) | met |
| Right cells kept | 80% | 88% (23 of 26) | met |
| Confirmed cells that meet the rule | 70% | 51% (23 of 45) | **not met** |

All cells were confirmed before, so the share without the conditions is 60% on the development half and 33% on the held-out half: the halves are not alike. 11 of the 27 organisations in the held-out half have no cell that meets its rule, against 9 of 24 in the development half.

## Why

- **17 of the 22 wrongly confirmed cells are "partly" cells.** The judge says yes to a condition that is only suggested, although the prompt excludes that: a heading, a definition from a glossary, a service on site without failed equipment, a test named instead of an investigation.
- **It reads the page text around the quote.** Single words such as a bare time unit were confirmed because the text around them made sense of them. A reader of the map sees only the quote. The second wording reduced this; it did not stop it.
- **A second vote does not help.** Cells confirmed by both judges: 22 of 42 meet the rule on the held-out half (52%). Both make the same mistake. This was looked at afterwards and decides nothing.

## Limits

- The held-out half is used up: the next attempt needs cells that nobody has read yet.
- The planner had read the audit's reasons for some topics in both halves before writing the conditions. Without those topics the held-out result is 59% (20 of 34), also below the bar.
- "Partly" against "meets" is the finest line in the reference, drawn by one LLM reading. Part of the gap may be the reference.
- Each quote is judged alone; a rule met by two quotes together is not confirmed. Of the 3 right cells lost in the held-out half, one is of this kind (one quote names the damage, another the service); in the other two the judge took the quotes to be about somebody else.
- 12 of 444 paid calls failed (0.52 USD of the cost) and were asked again where the cap allowed.
- The trial ran on SQLite. PostgreSQL was not run.

## Next

`QUOTE-780`: the judge must copy, for each condition, the words of the quote that meet it, and code checks that they stand in the quote. A condition without such words is not met. It is tested on cells that have not been read before, under the same pass rule.
