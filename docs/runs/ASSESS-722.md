# ASSESS-722: the last standing capped answer is retired (round 723 / A1)

Base f4794ed. Aggregates only (D-003). Readings are by an LLM (the executor), not an expert.
**Result: no capped answer of a closed question is current any more, and no profile is stale. On the same 324 pairs, answered goes from 78 to 77 and publishable from 55 to 54; the one that left was wrong.**
**The map does not change: rendered with the new store it is the current map, file for file. The render does not read assessments from the store.** Cost 0.127 USD of 0.90. No code changed.

## Paid part, on a copy of the store of ASSESS-721
| Step | Wanted | Done | Model calls | USD |
| --- | ---: | ---: | ---: | ---: |
| Stale profiles, the deciding one first | 2 | 2 | 4, and 2 connection checks | 0.127 |
| Deferred pair | 1 | 1, closed | 0 | 0 |
| Reserved graded pairs | 16 | 16, closed | 0 | 0 |
| Verdicts for gained answers | 0 | 0 | 0 | 0 |

- **Profiles.** Both stored with offerings (11 and 4, before 3 and 2), none cut: the longest answer used 6,038 of 16,384 tokens. Neither lists the offering that the reserved graded questions need. One lists a general service in the same field as unmapped; by the definition of the offering that is right.
- The size limit of the digest left out 19 of 49 and 13 of 45 pages. An offering named only on those pages would be missed.
- **The deferred pair** abstains as `not_in_inventory`. I read the old answer against its quote and whole page: an ordinary customer reference, not about the product asked about. It was wrong, as ASSESS-720 also read it.
- **The 16 pairs** made no call. 12 had no answer row before and 4 were already silent, so no answer was lost. The export now has 336 rows; the 12 new ones are all silent and are not in the 324.
- **No answer was gained,** so there is no share of right answers to state, no verdict to ask for and nothing to take out. 23 answers are still withheld, as before (16 unchecked, 4 refuted, 3 where the judges disagree).
- Every row of the earlier store is still there, unchanged (all tables compared).

## The map
| Render | Against the current map |
| --- | --- |
| Old inputs | all 7 files identical |
| Same inputs, the store of ASSESS-721 | all 7 files identical |
| Same inputs, the new store | all 7 files identical; 0 of 1,541 cells changed |

- **What the render reads from the store:** provider names, identifiers, stored pages and company facts (traced by table). Assessments reach the map only through the separate `--export` file, which is from round 702, and only its register checks and facts are used. The level of an answer is on no cell.
- **To bring the new store in,** its own `landscape export` has to replace that file. Tried as a side check, on the existing path: 3 cells change. One "listed" accreditation goes blank, two keep their value and change only run details.
- **Cause of the blank cell:** round 722 asked that question again, and the new answer has no register check yet. The stores of ASSESS-721 and of this run give the same map, so this run did not cause it. After `landscape verify-claims` on a throwaway copy (offline, 0 USD) the cell is back and no value or state differs from the current map.

## The store
`.agent-runs/723/live/assess/store-new.sqlite`, sha256 `aef8851883c20b983db514895e4ee5a3e0ff72097d26fb80ba7b025156c1050b`. `verify-claims` has not been run on it.

## Open
- Before the next export for the map: `landscape verify-claims` on the store, or one "listed" cell is lost.
- 16 answers are not publishable because no judge has checked them; not part of this item.

Private, same folder: `plan.md`, `premise.py`, `rebuild.py`, `retire.sh`, `verify.py`, `cmp324.py`, `render.sh`, `cells.py`, `reading-723.csv`, `maps/`, logs.
