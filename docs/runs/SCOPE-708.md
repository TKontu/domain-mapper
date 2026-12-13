# SCOPE-708: the 25 word rules of the accredited-scope columns, judged by another model family (round 709 / A1)

Base dde1db3. Aggregates only (D-003); every verdict and reading is LLM-built, no expert. Rules are numbered by their place in the private rule file.
**Result: the rule for success does not hold, on either side. The judge does not support 145 of 904 links (16.0%, limit 5%), and an estimated 75.8% of the 528 unlinked
lines support an existing column (limit 10%). One rule is clearly wrong (rule 7, 52 of 77). Most other rejections are judge noise: the passes disagree on them, and a second judge
accepts 38 of 38 of those sampled outside rule 7. A corrected copy lowers both errors on held-out lines (15.5% to 10.2%, 74.7% to 55.4%) but still fails. No map cell is gained or lost.**

## Set before any paid call
Rules, questions, samples and seeds are stored with sha256. Question: does this accredited line support this column label (yes / no / unclear)?

- **Judge:** deepseek-v4-flash, reasoning off, two shuffled passes; supported = yes in both. The rules' author is an Anthropic model. This judge was chosen because all pairs fit the cap.
- **Population:** all 904 distinct (line text, column) pairs of the 627 linked lines; of the unlinked lines 200 of the 523 of the main provider (seeded) and all 5 others, against all 25 labels.
- **Success, both needed:** wrong links at most 5%, upper end at most 10% (without the main provider 10% and 15%); missed lines at most 10%, upper end at most 20%. A rule or provider
  with 20 pairs or more fails above 10%; a rule with fewer gets no percentage and is flagged at 2 wrong pairs or a quarter of them.
- **Judge check, passed:** 49 of 50 known-wrong controls refused (limit 45); 20 of 22 known links found again in the list question (limit 80%).
- One change before the first call: the first start stopped with 0 calls, since this model has no low effort; reasoning off was set instead.

## Wrong links (95% Wilson; the pairs are a census, so the interval is not a sampling error)
| | Not supported by both passes | Verdict |
| --- | ---: | --- |
| All pairs | 145 / 904, 16.0% (13.8-18.6) | fails |
| Without the main provider | 61 / 326, 18.7% (14.9-23.3) | fails |
| Rule 7 | 52 / 77, 67.5% (56.5-76.9) | fails |
| Rule 8 | 9 / 29, 31.0% (17.3-49.2) | fails |
| Rule 1 | 8 / 31, 25.8% (13.7-43.2) | fails |
| Rule 4 | 21 / 93, 22.6% (15.3-32.1) | fails |
| Rule 3 | 36 / 293, 12.3% (9.0-16.5) | fails |
| Rules 2, 5, 25 | 2 / 31, 1 / 21, 8 / 222 | pass |
| Rules 6, 16, 18, 23 (4 to 11 pairs) | 2 / 9, 1 / 4, 2 / 11, 2 / 6 | too few, flagged |
| The other 13 rules (2 to 14 pairs) | 1 / 77 together | too few for a figure |

- Providers: main one 84 of 578 (14.5%); the others 45 of 216, 11 of 49, 4 of 26, 1 of 22, 2 of 10 and 0 of 11. Four fail, one passes, two have fewer than 20 pairs.
- Only 34 of the 145 were refused twice (21 of them by rule 7); 111 got a yes in one pass. The passes agree on 788 of 904 pairs (87.2%).
- **Second judge** (MiniMax-M3.1-Flash, low effort, a comment only): supports 58 of 60 accepted pairs and 43 of 60 refused ones. All 17 that it refuses too belong to rule 7 (17 of 22).
- **My reading** (Claude Opus 5.5, same family as the rules' author, so not independent) of 60 refused pairs: 8 wrong, all rule 7; 3 debatable; 49 right, many of them plain instances of the label.

Rule 7 links lines of one kind of service to a label that names another kind. The share for the other rules, 93 of 827 (11.2%), is best read as an upper bound.

## Missed lines
Sample of the main provider 152 of 200 (76.0%, 69.6-81.4), others 3 of 5; estimate for all 528 lines 75.8% (69.5-81.2). 111 of the 200 support the broad testing column of rule 1
(about 290 lines), 23 the column of rule 25, 13 that of rule 7; the rest is scattered. Some are generous: lines count for the broad column
though another kind of service fits them better. The second judge did not see this part.

## Correction (a copy; the rule file in use is unchanged)
Written from the development half of the texts only, one attempt: rule 7 loses its test term (70 links, of which the judge supports 18), rule 1 gets five fields, rule 8 one, rules 9 and 12 one more
object group. Unlinked lines go from 528 to 315.

| Held-out half | Before | After |
| --- | ---: | ---: |
| Wrong links | 66 / 427, 15.5% (12.3-19.2) | 53 / 519, 10.2% (7.9-13.1) |
| Without the main provider | 30 / 155, 19.4% | 30 / 155, 19.4% |
| Missed, share of unlinked lines | 74.7% (65.7-81.9) of 248 | 55.4% (44.2-65.2) of 153 |

- Added links on held-out texts: 115 of 121 supported (wrong 5.0%, 2.3-10.4). Rule 1: 110 of 113. Rule 8: 2 of 4, so that term is doubtful.
- Rules 3 and 4 still fail and were not changed: their refusals have no word in common that accepted lines lack.
- **Map before and after:** 469 filled cells in both, 0 gained, 0 lost, no value changed. Four cells of the main provider change in their evidence: one loses its register receipt (rule 7), three get more lines.

## Recommendation
The condition set beforehand for adopting the copy (held-out wrong links within the limit) is not met. As a judgment outside that rule: the copy is better on both errors and costs no cell, and
rule 7 should lose its test term in any case. Planner decision (round 709): only that term is removed (rule file v2; map again 469 filled cells, 0 gained, 0 lost, one register receipt less); the rest of the copy is not used, since its condition was not met. Only 1 of the 58 provider-column cells has no line that the judge supports (one line, split; the second judge supports it).

## Limits
1. The cheap judge without reasoning is noisy; counting every split as wrong makes that noise a rule failure. A better judge on all pairs would cost about 0.95 USD.
2. The correction's author had seen per-rule totals of both halves, but no held-out text with its verdict. The missed share after the correction uses 49 held-out sample lines.
3. Missing second columns of already linked lines were not measured. One country's register, status of 2026-12-08.

Cost: 168 calls (2 repeated), 0.3150 USD of 1.00: 0.0415, 0.1325, 0.0155 and 0.1255, all in the spend log. No defect in the code that applies the rules; no code changed.
