# EXPORT-705: stored register facts of an entity without assessments (round 705 / A2)

Follow-up of UNIT-703. Base 0bd1af9. Aggregates only (D-003), 0 USD, offline, no model call, no register
lookup. **Result: the private map shows 320 of 1,150 cells instead of 316: 4 gained, 0 lost. The 4 cells are
the stored register facts of the one in-scope row without assessments, each with its receipt. No cell of
another row changes, and `export` is unchanged.** Nothing was published.

## What changed

`capability-map` reads the current facts from the store given with `--entity-names-db`, with the reader that
`export` uses (`_entity_facts`), and adds those of providers whose export rows carry none.

Why the store and not a facts file: the objects of `attributes-export` have value, basis, unit and evidence, but
no fact tier and no receipt. A cell needs the receipt and the unit-row rule needs the tier, so a file would
need a new output. The store is already an input of the map.

| Case | Behaviour |
| --- | --- |
| Facts in the export | Exactly those are shown. If the store has other values, units or basis, a warning gives the number of providers; nothing is merged, also not a fact that only the store has |
| No facts in the export | All current stored facts are added; a line on stderr gives the counts |
| Facts, but neither items nor export rows | No new row. As before, the rows are the entities of the export and of the verified items, after `--screen-db` if given; facts are read for these ids only |
| Declared unit row | Only facts of tier `registry` are added. The rule is the existing one, called through `filter_assessments` |
| Store without facts or without the fact table | Same files, byte for byte |
| Fact table cannot be read (for example an older schema) | Exit 2 |

## Map before and after

Same items, taxonomy, export, unit rows and store (the store of round 704 after its load); base and head code.

| Cells | Before | After |
| --- | ---: | ---: |
| All | 316 of 1,150 | 320 of 1,150 |
| Company facts | 63 of 115 | 67 of 115 |
| Services, sectors, accreditation | 253 | 253 |

- Against the what-if of round 704 (a hand-made export row, 4 gained): the same 4 cells with the same values. The
  only difference is in their details, which now carry run, stage, source id, read time and sha256.
- Files: the two grids, the cards, compare and `fill.json` change in the concerned row and in totals. The embedded
  cell data differ in these 4 cells only. The method page has no provider row; its two totals (filled and
  not stated) change with them. `pages.json` is identical.
- With the round 704 store from before its load (no facts for this row), base and head write identical files.
- The render had no `--entity-pages`, so no entity page was compared.

## Unit rows

All facts of the three declared rows (12, 4 each) have tier `registry`. For each row the company number in the
receipt equals the stored identifier, whose legal name is a declared name of the unit. So the facts already
shown do not break the rule. `--unit-rows` in `capability-map` still does not check facts that come from the
export; with these inputs nothing depends on it.

The concerned row is not a declared unit row.

## Residuals

- The receipt of the 4 facts names the saved source, not a URL, so these cells have no link (known from UNIT-703).
- `mosaic` and `compare` still read facts from the export only (not in this assignment).
- Facts of the export are not filtered for declared unit rows in `capability-map` (see above).
- Read for tens of entities in one query batch; a map of many thousands of rows is untested.
