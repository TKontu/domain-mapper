# GRID-716: 'not disclosed' after a full search

Rounds 717 to 720; this reading: round 720 / A3, base 928ba8c. Aggregates only (D-003). Statements, answers and readings are LLM-built, no expert.

**Result: the search has run and is read. 21 empty cells of 14 providers can now say 'not disclosed' (13 price, 8 turnaround). It found no value for any empty cell. All 21 cells were read by hand against the stored text and none is wrong.**
**The map is rendered on copies without the sites barred by SITE-719. The originals were purged afterwards and give the same map. It is not deployed.**

## The search
18 of 18 providers finished, 36 records, about 1.3 hours on one leased card, 0.8425 USD. The run store agrees: 1.415 USD for the whole item, rounds 717 and 718 included. No call was made in round 720.

- **61 statements proposed, 36 accepted, 0 new values:** all 36 are in 4 cells that already show a value. So nothing had to be read against the reading rule.
- **One of the 18 is now a barred site:** its 2 records, 1 outcome and 12 stored answers (all empty) were dropped from the copies before anything was read. Its text had gone to the models in the hour of the ruling, before the private pack had the entry.

| Columns searched | Cells |
| --- | ---: |
| 'Not disclosed' | 21 |
| Blank: a stated time or price that the code cannot check (months, minutes, "next working day") | 7 |
| Value already shown | 4 |
| Blank: thin crawl, see below | 2 |
| Dropped: barred site | 2 |
| Sum | 36 |

**The thin crawl.** One provider with 5 stored pages: every linked page is stored, but the parser kept only the cookie notice of the start page and the contact page. So its site was not fully read, and both cells stay blank (planner decision r718). The record alone would have allowed the state.

## The reading by hand
- **Sample of 10 cells: 0 wrong** (95% Wilson interval 0-28%). The other 11 were read too, though the rule did not ask for it: 0 of 21 (0-15%).
- **Two cells were close calls,** read as not clear by the rule "unsure = not clear": a hedged time that depends on the customer's problem, and advice on how soon a sample should be analysed.
- **What the parser had not stored** was checked as well, because of the thin crawl: the visible text of the stored HTML of all 14 providers gave 28 more pattern hits, none a price or time of the provider. Not covered: 29 pages without a raw file in the shared store, and PDFs.
- The reading finds only what a wide word pattern finds.

## The map, before and after
Counts: value or listed / checked, not listed / blank, and the sum. 'Not disclosed' is inside blank.

| | Comparable map | Whole map | 'Not disclosed' | Rows |
| --- | --- | --- | ---: | ---: |
| Round 716 | 303 / 15 / 832 of 1,150 | 344 / 134 / 1,063 of 1,541 | 0 | 23 |
| After the purge alone | 290 / 15 / 773 of 1,078 | 331 / 134 / 987 of 1,452 | 0 | 22 |
| After purge and search | 290 / 15 / 773 of 1,078 | 331 / 134 / 987 of 1,452 | 21 | 22 |

- **Purge:** 13 cells lost, 5 changed from "offers" to "accredited", one sector column gone. The same as CRAWL-718 measured, file for file.
- **Search:** 21 blank cells get the state; no other cell changes.
- **One row is missing:** the second barred provider has no fact left, and the map drops a provider without any. See SITE-719.

## Left open
- **The state trusted the parser;** closed by GRID-720: each page's stored text is now compared with its raw file. With that check 13 of the 21 cells keep the state and the thin crawl is refused by rule, see `GRID-720.md`.
- Seven cells stay blank because a stated time or price cannot be checked by code; some are real answers, such as "next working day".
- The state for a whole column (point 4 of the ruling) is not built: no column is empty for every provider.
- Deployment is a separate decision, after the purge.

Private, in `.agent-runs/720/live/grid/`: `sample.md`, `rawcheck.txt`, `map-purged`, `map-search`.

# Round 718 / A1, base 9d4d1b1: the second model test and the build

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

## The plan of the full search
18 providers, 4.14 million characters, 234 extractor and 437 confirming calls, expected 1.23 USD, with a stop at 2.90 USD for the whole item.
Five map providers stayed out: two have no empty cell, one has no stored page of its own site, one states prices only on a page that the unit rule excludes, and one site answered 39 addresses with its start page, so it was never fully read.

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
