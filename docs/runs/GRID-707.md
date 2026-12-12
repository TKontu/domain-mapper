# GRID-707: grid redesign, options for the operator (round 708 / A4)

Base 4dd9da3. PROPOSAL ONLY: nothing is decided, built or rendered. Aggregates only (D-003), offline, 0 USD, no model call. Population everywhere: the
23 map rows. Readings of page text are LLM-read, no expert.

**Result: the ruling's two examples do not hold. Turnaround and price are both stated on providers' own sites, and neither is a column of the
capability map. As written, the ruling changes the fill by zero: 309 of 1,104 stays 309 of 1,104. No column was found that is shown to be unfillable
from public sources. Recommendation: add the two as columns (c), and mark a cell "not disclosed" only after a real search of that provider (b).**

## Fill today
"Filled" in the map means any non-blank cell. It includes three states: a value, "listed" or "accredited" in a register, and "checked, not listed".
The last one says that the provider does *not* have something, so it is split out here.

| Column group | Columns | Cells | Value or listed | Checked, not listed | Blank | Filled, map rule |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Service | 18 | 414 | 112 (27.1%) | 0 | 302 | 112 (27.1%) |
| Sector | 23 | 529 | 106 (20.0%) | 0 | 423 | 106 (20.0%) |
| Fact | 5 | 115 | 67 (58.3%) | 0 | 48 | 67 (58.3%) |
| Accreditation | 2 | 46 | 9 (19.6%) | 15 | 22 | 24 (52.2%) |
| **Comparable map** | 48 | 1,104 | **294 (26.6%)** | 15 | 795 | 309 (28.0%) |
| Accredited capability | 17 | 391 | 41 (10.5%) | 119 | 231 | 160 (40.9%) |
| **Whole map** | 65 | 1,495 | **335 (22.4%)** | 134 | 1,026 | 469 (31.4%) |

## Which columns public sources can fill
Rule: *fillable* = at least one of the 23 providers is evidenced; *not fillable* = a named search that covers the public sources found nothing;
*unknown* = nothing found, but the search was too thin to say so.

| Columns | Number | Class | Evidence |
| --- | ---: | --- | --- |
| On the map: service, sector | 41 | fillable | own sites (one service cell: accreditation register) |
| On the map: fact, accreditation, accredited capability | 24 | fillable | public registers |
| Considered, not shown on the map (under 2 providers) | 10 | fillable | own sites, one provider each |
| Criteria only in the mosaic, one is turnaround | 14 | fillable | own sites, 1 to 6 providers each |
| One mosaic criterion and one declared fact column, both empty | 2 | unknown | 11 providers assessed; the registers tried gave no value |
| Price, revenue (no column anywhere); employees (declared, empty) | 3 | fillable | own sites, below |
| **No public source can fill** | **0** | | no search so far shows this for any column |

- **Turnaround:** 5 of 21 assessed providers are evidenced; 3 state a time, 2 only claim speed. One of those 2 quotes is from a group page that does
  not name the legal unit in the row, so under LM r697 it would probably not count.
- **Price:** accepted statements of 3 of 23 give service amounts. A pattern search of all stored page text adds one (4 of 23). A fifth has prices only
  on a page that the unit rule leaves out. Most are "from" prices or hourly rates, not comparable.
- **Employees:** own headcount in the page text of 5 of 23 (one is the parent institution's); 2 more count only specialists. Group figures were not
  counted. **Revenue:** 2 of 23. The open register API has 0 of 15 ids, which rules out that source only. Other registers with size classes or tagged
  accounts are recorded as possible ([REGIONS-582](REGIONS-582.md)), none has filled a cell.
  All these counts are lower bounds: patterns in a few languages over stored pages, not judged.

## How "not disclosed" fits Op r545
- r545 hides a column only when *no* provider is evidenced, in the mosaic, entity pages, export and disclosure n/N. Turnaround has evidence, so r545
  already shows it. Today it would hide 1 criterion and 2 fact columns, employees among them.
- Showing hidden columns as "not disclosed" (a) would amend r545 for those surfaces; they stay out of n/N, so n/N does not change. The capability map
  has its own rule: 2 providers for service and sector, 30% (7 of 23) for fact and accreditation.
- A "not disclosed" cell in a shown column (b) does not touch r545. It splits the state "not stated" of D-017 in two, searched and not searched, and
  is new on the capability map, where such cells are blank. n stays; N stays too if the cell remains in it.

## Options

| Option | Comparable map: value or listed | Filled, map rule | Whole map: value or listed | Filled, map rule |
| --- | ---: | ---: | ---: | ---: |
| Today, (a) as written, and (b) kept in the denominator | 294 / 1,104 (26.6%) | 309 (28.0%) | 335 / 1,495 (22.4%) | 469 (31.4%) |
| (c) Two more columns, 3 + 3 cells | 300 / 1,150 (26.1%) | 315 (27.4%) | 341 / 1,541 (22.1%) | 475 (30.8%) |

- **(a) As written.** Gain zero; no map column is in the class. Cost: a small change to the mosaic, 0 USD. It would state "not disclosed" for things
  that some providers do disclose.
- **(b) Per provider.** "Searched" must mean: the provider's own pages are stored and dated; the question for that column was put to *all* their text,
  in the site's languages; a second model confirmed the empty answer; and the unit rule was applied. No cell meets this today. For turnaround, 16
  providers have the answer "not stated", but each from at most 6 passages of up to 326. GAP-706 found support for 4 of 60 blank cells, so a blank is
  not a finding. Cost: one code item, then about 5.5 million characters per full read, roughly 1 to 3 USD (estimate from earlier spend; dry run
  first). *If* all 725 blank service and sector cells got the state and left the denominator, 309 of 379 would read 81.5% without one new fact. **That
  is a smaller denominator, not a gain in knowledge**, so the cell should stay in it.
- **(c) Two columns from own sites.** 6 new facts, 7 with the page search, and yet the percentage falls: fill is a poor measure of knowledge. 3 or 4
  of 23 (13 to 17%) miss the 30% rule for facts and meet the 2-provider rule, so the operator must allow the latter for them. Employees (5) and
  revenue (2) are in the same position. Cost: one code item; turnaround is stored, 2 providers are not assessed; price needs a new criterion and a
  judge; under 1 USD (estimate).

**Recommendation: (c), then (b) for these two columns only,** with "not disclosed" kept in the denominator. Show three counts instead of one
percentage: value or listed; checked, not listed; blank. Keep (a) as a rule for later: it applies when a full search of a column finds nothing.

**Limits:** the map was re-rendered from the r707 inputs and is identical file for file. Which quote states a time or an own headcount is one reading.
Column lists, scripts and the decision draft are private: `.agent-runs/708/live/grid/` (`figures.py` recomputes every fill figure).
