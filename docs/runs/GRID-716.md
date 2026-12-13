# GRID-716: 'not disclosed' after a full search (second test and build, round 718 / A1)

Base 9d4d1b1. Aggregates only (D-003). Test statements, answers and readings are LLM-built, no expert.

**Result: the free local qwen model passed a clean second test, at the limit. The recorded search and the state 'not disclosed' are built and shown on one provider. The full search has not run, so the served map is unchanged.**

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
- **Counts:** 'not disclosed' is inside blank and named there, with the search date in the cell. Without the option the map is identical file for file to the round 716 one.

## Shown on one provider
@PROOF@

## The full search (not started)
18 providers, 4.24 million characters, 239 extractor and 444 confirming calls. Expected 1.25 USD, judge included; about 2 to 2.5 hours on one leased card.
With twice the measured output and 8 judge calls per provider the cost would be 3.0 USD. The script therefore stops at 2.90 USD for GRID-716 as a whole, round 717 included; finished providers then count and the others stay blank.

## Left open
- The full search, the reading of new values and the sample of 10 cells (`search.sh`, `after.md`).
- The state for a whole column (point 4 of the ruling) is not built: no column is empty for every provider.
- Stated times without a number ("a few weeks") are no value by rule, but they do stop the state, since the code cannot check them.

Cost of round 718: @COST@ USD, in the spend ledger. Private, in `.agent-runs/718/live/grid/`: `decision-rule.md`, `testset.jsonl`, `test-qwen.jsonl`, `reading-test.md`, `search/`.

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
- **Not searched:** 5 of the 23 providers. Two have no empty cell; of three the cells would stay blank in any case (two have stored pages without stored text, 18 and 2 pages; one states prices only on a page that the unit rule excludes).
- **Cost:** 0.506 USD, in the spend ledger. Private: `.agent-runs/717/live/grid/`.
