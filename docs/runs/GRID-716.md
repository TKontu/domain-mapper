# GRID-716: 'not disclosed' after a full search (second test and build, round 718 / A1)

Base 9d4d1b1. Aggregates only (D-003). Test statements, answers and readings are LLM-built, no expert.

**Result: the free local qwen model passed a clean second test, at the limit. The recorded search and the state 'not disclosed' are built. The full search has not run, so no cell says 'not disclosed' and the served map is unchanged.**

## Second test of the local model
A new set and a corrected rule, both hashed before the first answer; one run, no prompt change. 56 calls in the call size of the search (6 passages, 12,000 characters).
The correction: a real provider-column pair counts as found if any listed entry of that column is true for the provider and is in the passage sent. All other limits stayed as strict. When the rule was written, the totals of the first test and its answers to the real passages were known, but not which invented statements the model had got wrong.

| Measure | Second test | Needed |
| --- | ---: | ---: |
| Real pairs found | 10 of 10 | 10 |
| True statements found | 38 of 40 (95%, 83-99%) | 38 |
| False statements listed | 0 of 22 (0-15%) | at most 7 |
| Plain calls with a false entry | 1 of 10 | at most 2 |
| Unusable answers | 0 | at most 2 |

95% Wilson intervals. True: 12 real passages and 28 invented (6 languages). False: 16 invented, of which 6 another body's time and 6 advice on timing, and 6 real.
- **Both misses are prices:** 2 of 11 invented prices were not listed, 0 of 17 times. One more miss would have failed the test. A price that both models miss becomes a false 'not disclosed', which is why the search ends with a sample read by hand.
- **Overlap with the first set:** the same 7 providers for the real pairs, since the map has no other filled cells; 7 of 12 true passages are the same and 5 are others, all in other surroundings. No invented statement is reused.

## What was built
- `site-columns --search`: puts the question to all distinct stored text, first to the extractor, then to the confirming model (`DM_VERIFIER_MODEL`, a family of its own), with the same checks and judge. Dry run by default, with a money cap. `--resume` keeps every single answer, also after a stop in the middle of a provider.
- **The record,** per provider and column: pages with date and digest, size and digest of the text, calls asked and answered, the three models, what became of each entry, the unit rule.
- `capability-map --site-search FILE`: the state is derived from the record by code. It is refused, and the cell stays blank, when any part is missing, a stored page was not read or is newer, the stored text has changed, a statement was accepted or could not be checked, or the unit declaration is another one. A value always wins.
- **Pages without stored text block the state.** One exception, per provider and declared (`--repeat-pages`): the raw file is parsed again and every paragraph is in text that was searched. It must be declared because a site that answers other addresses with its start page passes the same check.
- **At least one page must be on the provider's own domain,** and for a declared unit row one that names the unit. The trial below made this necessary.
- **Counts:** 'not disclosed' is inside blank and named there, with the search date in the cell. Without the option the map is identical file for file to the round 716 one.

## Trial on one provider, and the fault it showed
18 extractor and 34 confirming calls, 0.066 USD, 6.6 minutes: both models answered empty for all 363,132 characters, and the map showed two 'not disclosed' cells, inside an unchanged blank count, with all 478 earlier cells unchanged.
**Both cells were wrong in principle.** The reading of the sample showed that all 10 stored pages are documents on other sites, mostly an accreditation register; the provider's own site was never stored. The code now refuses the state there. The stored answers were run through the final code again (no new call): both cells are blank, with that reason.
So the final code has shown a refusal on real data, and the positive state only in tests and before this change. The first provider of the full search should be looked at before the rest is trusted.

## The full search (not started)
18 providers, 4.14 million characters, 234 extractor and 437 confirming calls, on the store of TEXT-717. Expected 1.23 USD, judge included; about 1.5 to 2.5 hours on one leased card.
TEXT-717 adds one provider to those of the first dry run: its 2 pages without text only repeat searched text. Five stay out: two have no empty cell, the one of the trial has no stored page of its own site, one states prices only on a page that the unit rule excludes, and one site answered 39 addresses with its start page, so it was never fully read and must not get the state before a new crawl.
With twice the measured output and 8 judge calls per provider the cost would be 2.96 USD. The script therefore stops at 2.90 USD for GRID-716 as a whole, round 717 included; finished providers then count and the others stay blank.

## Left open
- The full search, the reading of new values and the sample of 10 cells (`search.sh`, `after.md`).
- **Thin crawls:** the rule asks for all stored text, not for a complete crawl. Two of the 18 providers have fewer than 10 stored pages.
- The state for a whole column (point 4 of the ruling) is not built: no column is empty for every provider.
- Stated times without a number ("a few weeks") are no value by rule, but they do stop the state, since the code cannot check them.

Cost of round 718: 0.066 USD, in the spend ledger. Private, in `.agent-runs/718/live/grid/`: `decision-rule.md`, `testset.jsonl`, `test-qwen.jsonl`, `reading-test.md`, the trial and its replay.

## First result (round 717 / A1, base 38f6a30), unchanged: negative
No model passed for an affordable price: the full search with the only passing one had an upper cost of 7.0 to 12.0 USD, limit 6.00. Nothing was built then.
53 calls, 38 true statements (12 stored passages of 10 provider-column pairs, 26 invented) and 17 false ones; rule and set hashed before the first answer.

| Confirming model | Real pairs found (needs 10 of 10) | True found (needs 36 of 38) | False listed (at most 6 of 17) | Cost USD | Passed |
| --- | ---: | ---: | ---: | ---: | --- |
| qwen3.8-27b, local | 9 | 36 (95%, 83-99%) | 2 | 0 | no |
| gemma-26b, local | 9 | 36 (95%, 83-99%) | 9 | 0 | no |
| MiniMax-M3.1-Flash, reasoning low | 10 | 37 (97%, 87-100%) | 4 | 0.51 | yes |

- **The fault of that test:** the prompt allows six entries per column, one real call had more prices, and the test looked for one given price. Qwen had listed six others. This was seen after the answers, so it did not count.
- **Gemma** fails on false statements either way: all four pieces of advice on timing and three of five other-body times.
- **Cost:** 0.506 USD, in the spend ledger. Private: `.agent-runs/717/live/grid/`.
