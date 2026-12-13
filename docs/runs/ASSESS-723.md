# ASSESS-723: the map with an export of the newest store, and verdicts for the unchecked answers (round 724 / A1)

Base ea54094. Aggregates only (D-003). Readings are by an LLM (the executor), not an expert.
**Result: the map can be rendered with an export of the newest store and loses no cell: no value or state differs in 1,541 cells, provided `verify-claims` runs before the export.**
**Of the same 324 pairs, 77 are answered, as before, and 67 are publishable (54 before).** Cost 0.397 USD of 1.00. No code changed.

## Part (a): the map (offline, 0 USD)
| Render | Against the current map |
| --- | --- |
| Old inputs | all 7 files identical |
| Same inputs, the store of ASSESS-722 | all 7 files identical |
| That store after `verify-claims`, with its own export in place of the one of round 702 | 24 of 1,541 cells differ, none in value or state |
| The handed-over store and its export | the same 24 cells; the files equal those of the row above |

All 24 are register checks with a new check date, because `verify-claims` stamps the day it runs.
In 21 that is all. In 3 the question was asked again after round 702, so the run number differs; in 2 of these the model too, and in 1 the verdict shown (unchecked before, confirmed now). The HTML files, compared as text without the dates, differ only in these 3 cells.

## Part (b): the unchecked answers, on a copy
Withheld before: 16 unchecked, 4 refuted, 3 where the judges disagree. Refuted and disputed ones were not asked again.

| Step | Wanted | Done | USD |
| --- | ---: | ---: | ---: |
| First verdict (MiniMax-M3.1-Flash; another family than both extractors) | 16 answers | 15 answers, 40 quotes | 0.352 |
| Second verdict (kimi-k2.6), where the rule asks for two | 1 answer | 1 answer, 4 quotes | 0.045 |

- **One answer cannot be asked:** its question is no longer in the pack, so the tool has no prompt for it. It stays unchecked.
- Dry run: 0.39 expected, 1.16 at most, so the tool's own limit guarded each answer. No call failed or was cut.
- 14 answers were confirmed and became publishable, 1 was refuted. I read the 14 against quote and page: **12 right** (86%; 95% interval, Wilson, 60 to 96%), **1 wrong, 1 unclear.**
- **7 of the 12 right ones are borderline:** the service is stated, but one condition of the question is only implied or not named.
- **The wrong one** rests on group pages that do not name the unit on the map (rule of ASSESS-717, same provider). The judge accepted both quotes. This run's verdicts on it are taken out of the handed-over store, so it is withheld again as unchecked; the answer row stays, and the run store keeps the verdicts.
- **The unclear one** stays publishable: the quoted pages list the methods, but not where the work is done or on what.
- Withheld now, 10: 5 refuted, 3 disputed, 2 unchecked (the wrong one and the one of the retired question).

## The store
In `.agent-runs/724/live/assess/`, with `verify-claims` run on it. Every row of the earlier store is still there, unchanged (all tables compared); no answer row was added.

- `store-new.sqlite`, sha256 `e8009bc8e8fec1722997f1ecb79c98716372888baabe45cc3437ea427b2b02ea`
- `export-store-new.jsonl`, sha256 `7ed67e41545f7426ff0926054cb54d2fc7a1f69e1771af1011544efd66676cc0`; its map is `maps/final`, not deployed

## Open
- A later judge run over all unchecked answers would probably confirm the wrong one again: the judge is given the name of the unit, and still accepted pages that speak only of the group.

Private, same folder: `plan.md`, `judge.py`, `build.py`, `diffcells.py`, `reading-724.csv`, `store-run.sqlite`, `maps/`, logs.
