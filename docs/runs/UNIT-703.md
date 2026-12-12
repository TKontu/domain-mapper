# UNIT-703 part 1: register facts of the corrected row (round 704 / A3)

Follow-up of UNIT-702 ("Identifiers"). Base c5f3d6b. Aggregates only (D-003), 0 USD, no model call, no
register lookup. No code change. **Result: 4 register facts of the right company are stored for the corrected
row, in a private copy of the store. The export and the map do not change: 316 of 1,150 cells before and
after, 0 gained, 0 lost. The row has no assessment, and the export carries facts only on assessment rows.**

## Load

The company number and the sha256 of the saved response equal the stored identifier (confidence high) and its
receipt. Existing commands only, on a copy of the pack with one added `business_csv` source:

```sh
python -m adapters.ytj_json <pack>/registers/<dir>/business.csv <saved response>.json   # rows 1 empty 0
landscape attributes-from-register --scope <pack> --source <saved source>               # dry run, then --apply twice
```

Each count line: entities 41, matched 1 (by identifier), unmatched 40, ambiguous 0, empty 2. Dry run: would store
4. Apply: stored 4, unchanged 0. Rerun: stored 0, unchanged 4.

- Stored: founded, register status, business line, sites. Empty: employees band and owner, which the response
  does not state. "Founded" is the registration date of the company number, as for the other rows.
- Store diff over all tables: 4 added `attribute_value` rows, all of the corrected row, and 2 run rows.
- Each value has source id, read time and file sha256 (REGTIER-02). They are those of the converted file; the
  saved response's own URL, retrieval time and sha256 are in the identifier receipt and the receipts file. The
  other rows were loaded live, so their facts name the response itself.

## Export and map

| Output | Before | After |
| --- | ---: | ---: |
| `attributes-export`, entities | 12 | 13 (the corrected row added, the others identical) |
| `export`, rows | 340 | 340 (byte-identical) |
| Map, filled cells | 316 of 1,150 | 316 of 1,150 (rendered files identical) |

- **Why no cell appears:** `capability-map` reads facts from the export, and `export` writes one object per
  assessment. The corrected row is in scope but has 0 assessments, so no object can carry its facts. It is the
  only in-scope entity in this state. Its country cell comes from the identifier and was already there.
- **Check of the cause, not a result:** with one hand-made export row that carries the 4 stored facts, the same
  map shows 320 of 1,150: 4 gained, all facts of the corrected row, 0 lost.
- The round 702 export is an export of the round 698 store, not of the round 702 store (reproduced
  byte-identical from the former). Exported from the latter, 20 search receipts of 2 other rows differ, because
  their pages were crawled in between. Before and after are both fresh exports here; the map is the same.

## Same gap elsewhere

15 identifiers have high or medium confidence; 12 had register facts before this run, 13 have them now.
**Other rows with a saved response whose facts are not stored: 0.** The 2 rows left have only saved
responses without a company. Looked at: the pack's saved register responses and those of round 702 (15 files).

## Residuals

- The 4 facts reach the map only when `export` also writes the facts of an entity without assessments, or
  `capability-map` reads them from the store (`app/cli.py`, not in this assignment), or the row is assessed.
- `attributes-from-register` cannot take a saved response with its own receipt; it needs the conversion above.
- Parts 2 and 3 of UNIT-703 are open.
