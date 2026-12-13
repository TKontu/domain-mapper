# GRID-716: 'not disclosed' after a full search, stopped at the dry run (round 717 / A1)

Base 38f6a30. Aggregates only (D-003). Population: the 23 map rows and their stored own pages. Answers, test statements and readings are LLM-built, no expert.

**Result: negative. No cell says 'not disclosed'. The only confirming model that passed the known-cell test is too expensive: the full search has an upper cost of 7.0 to 12.0 USD, limit 6.00.**
**So the search was not run, nothing was built, and the map is unchanged** (value or listed / checked, not listed / blank: comparable 303 / 15 / 832 of 1,150, whole 344 / 134 / 1,063 of 1,541).
**A free local model failed on one point that looks like a fault of the test, not of the model.** Whether it may be used is left to the planner, because the rule was fixed before the answers.

## Known-cell test
53 calls, each with up to 6 real passages and 12,000 characters, all with the extractor's prompt. True: 12 stored passages (10 provider-column pairs) and 26 invented statements in 6 languages. False: 17, of which 10 are another body's time or advice on timing. Ten calls had nothing planted. Rule and set were hashed before the first answer.

| Confirming model | Real pairs found (needs 10 of 10) | True found (needs 36 of 38) | False listed (at most 6 of 17) | Cost USD | Passed |
| --- | ---: | ---: | ---: | ---: | --- |
| qwen3.8-27b, local | 9 | 36 (95%, 83-99%) | 2 | 0 | no |
| gemma-26b, local | 9 | 36 (95%, 83-99%) | 9 | 0 | no |
| MiniMax-M3.1-Flash, reasoning low | 10 | 37 (97%, 87-100%) | 4 | 0.51 | yes |

95% Wilson intervals. Every answer was usable, and no model listed anything in the ten plain calls.

- **The fault of the test:** the prompt allows six entries per column. One real call has more prices than that, and the test looked for one given price. Qwen gave six other prices from the same call, so it did find that the provider states prices. Counted that way it has 10 of 10 pairs and 37 of 38, and would pass. This was seen after the answers, so it does not count here.
- **Gemma** fails on false statements either way. It listed all four invented pieces of advice on timing and three of the five other-body times.
- **Each model missed one invented true statement,** a different one each time. In a full search such a miss can become a false 'not disclosed' if the extractor misses it too.

## Dry run
Passages repeated within one provider are sent once; nothing is left out by keyword or figure. The judge is not included, so the real sums are higher.

| Providers searched | Characters | Calls, extractor + MiniMax | Expected | Upper, measured output x 2 | Upper, as the rule defines it |
| --- | ---: | ---: | ---: | ---: | ---: |
| 21 with an empty cell | 4.85 million | 271 + 509 | 6.38 | 7.89 | 13.62 |
| 18 that could qualify | 4.24 million | 239 + 444 | 5.65 | 6.97 | 11.97 |

USD, with the 0.51 already spent. The rule takes twice the mean output of round 715 for both models; the column before it uses MiniMax's own output in this test.
The 18 leave out three providers whose empty cells would stay blank in any case: two have stored pages without stored text (18 and 2 pages), so not all their text can be searched, and one has prices only on a page that the unit rule excludes.

## What a follow-up would need
- **Decision:** accept the local qwen model on the corrected count, or test it again on a new set with a corrected rule (0 USD, about 15 minutes). The new set is the cleaner way.
- **Then the search costs** about 1.1 USD, upper 1.5, plus the judge: only the extractor is paid. The local pass is 444 calls, about 2 hours on one leased card.
- **Still to build:** the stored search record, the state derived from it, and its count inside the blank cells.

## Method and cost
- **Premises:** the map rendered at this base is identical file for file to the round 716 one; the ruling reads as assigned; every stored page has a fetch date.
- **Cost:** 0.506 USD of 6.00, in the spend ledger. The local models ran under a `gq` lease.

Private, in `.agent-runs/717/live/grid/`: `decision-rule.md` with addendum, `testset.jsonl`, `test-*.jsonl`, `score.py`, `dryrun.py`.
