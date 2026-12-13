# GRID-708: stated turnaround and service price as map columns, three counts (round 715 / A1)

Base 9786d09. Aggregates only (D-003). Population: the 23 map rows and their stored own pages (861 pages, 6.05 million characters). Extraction, verdicts and readings are LLM-built, no expert.

**Result: price passes the 70% bar, 4 of 4 cells clear (95% interval 51-100%). Turnaround failed it first, 4 of 7 (57%, 25-84%), and passes after one change of the rule texts, 5 of 6 (83%, 44-97%).**
**That change was made after the errors were seen, so 5 of 6 is not an independent test.** It does describe the map: every shown cell was read. With 4 and 6 cells, neither interval lies above 70%.
Keeping turnaround on the second reading is a decision for the review; without it the map gains the 4 price cells only.

## The three counts, with both columns

| Map | Cells | Value or listed | Checked, not listed | Blank | Earlier figure (non-blank) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Comparable, before | 1,104 | 294 | 15 | 795 | 309 (28.0%) |
| Comparable, after | 1,150 | 304 | 15 | 831 | 319 (27.7%) |
| Whole, before | 1,495 | 335 | 134 | 1,026 | 469 (31.4%) |
| Whole, after | 1,541 | 345 | 134 | 1,062 | 479 (31.1%) |

Ten more cells (6 expected), a lower percentage. All 469 earlier cells are unchanged.

## Reading
Reading rule written and hashed (`41b9721d...`) before the first paid call; one cell = one provider and column, and the shown value decides.

| Run | Statements proposed / grounded / accepted | Turnaround clear | Price clear |
| --- | ---: | ---: | ---: |
| v1 | 47 / 41 / 41 | 4 of 7 | 4 of 4 |
| v2, the only revision | 43 / 40 / 39 | 5 of 6 | 4 of 4 |

- **v1 errors:** a time from one customer case, advice on how soon a sample should be analysed, and a certificate that another body issues. v2 excludes these three kinds in general words and keeps "about" and "usually" in the value; three of the four clear v1 times had lost such a word.
- **v2 error:** software that cuts a customer's waiting time to some minutes. The check accepts it because the quote also names weeks. Not corrected, since v2 was declared the last revision.
- **The judge is lenient:** it accepted all 41 grounded statements of v1. It rejected 13 of 13 hand-built false ones (liability, funding, pay, postage, goods), but still accepted 2 of the 4 statements behind the v1 errors. The extractor's rule removed those two. It also rejected 1 of 10 true ones.

## Against the cells known from GRID-707
- **Turnaround, 3 known:** all 3 found. New: 2 clear cells, whose pages were stored but whose times the r708 pattern search missed (it needed a cue word), and the v2 error.
- **Price, 3 or 4 known:** all 4 found, none new. The fifth provider has prices only on a page that the unit rule leaves out; they were extracted and then left out again.

## What was built
- `landscape site-columns`: a dry run unless `--live`. It asks about every passage with a number and a unit of time or currency (231 of 3,221), without cue words. Checks in code: the quote is in the stored text, it states a time or amount, and it has every number of the value. `--resume` keeps paid answers.
- `capability-map --site-columns FILE`: two columns among the company facts, under the 2-provider rule, the unit rule and the document rule.
- Without the option the cells are identical. These texts change: one sentence with the three counts on the served map page and on the method page, and three new fields per group in `fill.json`. `filled` and `pct` keep their earlier meaning.

## Cost, and a full search for "not disclosed" (estimate, not run)
Spent: 0.51 USD of 1.00 (v1 0.22, judge check 0.06, v2 0.23).
A full search puts all 6.05 million characters to the extractor (264 calls, about 1.4 to 1.8 USD) and has a second model read the pages of every provider with an empty cell (250 calls, about 5.7 to 7.7 USD): **about 7 to 9.5 USD, not the 1 to 3 USD of GRID-707**, and above the 6 USD limit for a paid step. Four fifths is the second model's rate, so a cheaper one decides the cost.
In code it needs: an option to ask all passages, a prompt for the confirming model, a stored record per provider and column (pages, dates, both empty answers, unit rule), and the cell state "not disclosed", counted among the blank cells.

## Left open
- Stored dossier and rubric answers were not reused: they carry no value field and were judged on another question.
- The shared grounding does not fold no-break spaces; the new code does so before calling it. Other callers may lose quotes with amounts.
- A value can stay in the page's language (1 of 10 cells). Vague times ("a few weeks") are refused by design.

Private, in `.agent-runs/715/live/grid/`: `reading-rule.md`, `reading-v1.md`, `reading-v2.md`, `run-v2/`, `map-before/`, `map-after-v2/`.
