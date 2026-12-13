# GRID-715: second reading of the turnaround and price cells (round 716 / A1)

Base 11d6337. Aggregates only (D-003). Population: every turnaround and price cell shown on the 23-provider map, 9 cells. Readings, verdicts and controls are LLM-built, no expert.

**Result: by the rule fixed beforehand both columns are accepted: turnaround 5 of 5 clear in the second reading, price 3 of 4 (75%), bar 70%.**
**The turnaround figure is weak evidence.** Of seven false times the second reader refused four and passed three: two controls and the cell removed below. Those three are the very ones the judge had accepted in GRID-708, so it adds little against that kind of error. The reading was valid at the limit: 2 of 12 false controls passed, and more than 2 would have made it invalid. Counting the removed cell as a control would give 3 of 13.

| Column | First reading (Claude) | Same, without the removed cell | Second reading (kimi-k2.6) |
| --- | ---: | ---: | ---: |
| Turnaround | 5 of 6 (83%, 44-97%) | 5 of 5 (100%, 57-100%) | 5 of 5 (100%, 57-100%) |
| Price | 4 of 4 (100%, 51-100%) | 4 of 4 | 3 of 4 (75%, 30-95%) |

95% Wilson intervals. Both readings are of the same few cells, so they are not two samples and must not be added up.

## Disagreements
- **One price cell:** the value says "from"; the page has "starting at:" above a list of amounts. The second reader missed "from" beside the amount itself. It counts as not clear, by the rule.
- **The removed turnaround cell:** the first reader called it wrong, the second clear. It is not on the map and not in the totals; with it the second reading is 6 of 6.

## The wrong cell and the general rule
The cell showed minutes, the time in which a product answers instead of weeks. It passed because the quote also named weeks. Now the shown value itself must state hours, days or weeks (`states_time` in `core/site_columns.py`). The check runs before the judge and again when the map loads a stored file. The rule texts are unchanged, so no stored answer was asked again.

| Tested on | False ones removed | True ones lost |
| --- | ---: | ---: |
| Stored turnaround statements, both runs of GRID-708 (24 grounded) | 1, the known cell | 0 |
| Invented, written before the rule was coded (8 false, 13 true) | 7, one of them by an older check | 3 |

- **Lost:** values without a usable unit: "within a week", an abbreviation that is not listed, and a bare number range.
- **Not covered by the code:** a product that shortens a customer's own wait to hours or days. That is left to the judge, which rejected 6 of 6 invented ones and accepted 2 of 2 true ones (one call, unchanged prompt).

## The map to be served
| Map | Cells | Value or listed | Checked, not listed | Blank | Earlier figure |
| --- | ---: | ---: | ---: | ---: | ---: |
| Comparable | 1,150 | 303 | 15 | 832 | 318 (27.7%) |
| Whole | 1,541 | 344 | 134 | 1,063 | 478 (31.0%) |

That is nine cells more than without the two columns. All 1,495 earlier cells, the 469 non-blank ones included, are unchanged, and without the option the output is byte-identical. Nothing was deployed.

## Method and cost
- **Reader:** one blind call per entry, 32 entries in mixed order: 9 cells, the removed cell, 12 false and 10 true controls. All 10 true controls were read as clear. No call failed or was repeated. Reasoning was off for cost; in that mode the model had failed as a judge of another task (SCOPE-715).
- **Order:** the decision rule was hashed before the code and before any paid answer, the controls before the first call.
- **Cost:** 0.088 USD of 0.30 (reading 0.078, judge check 0.010), in the spend ledger.

## Left open
- A reader that catches another body's time and advice on timing is still missing; the second reader passed both, as the judge did in GRID-708.
- One turnaround value is shown in the page's language.

Private, in `.agent-runs/716/live/grid/`: `decision-rule.md`, `controls.jsonl`, `reading2.jsonl`, `judge_check.jsonl`, `map-served/`.
