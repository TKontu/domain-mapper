# REGTIER-569: export carries a register fact's tier and receipt; knowable-only shows it

Round 569/A2, item ENRICH-REGTIER. Base e901260. No LLM calls, no spend, no schema migration.

## Premise (checked)

- `attributes-from-register` stores values with `attribute_value.source_tier = 'registry'` and
  `run_id`. It writes no `evidence` rows because a register value has no chunk.
- `app.cli._entity_facts` (export `facts`) did not read `attribute_value.source_tier`.
  `core.knowable._grounded_fact` needs a grounded evidence item, so every register fact was rejected.

## Change

- `core.attribute_store.attribute_value_receipts_many`: for each value with a value-level tier,
  returns `source_tier` and a receipt `{run_id, stage, recorded_utc}` from the run that wrote it.
- The export `facts` entry adds `source_tier` and `receipt` only for those values. Chunk-evidenced
  facts are unchanged, and so are the CSV columns.
- `core.knowable`: a fact is knowable if it has grounded evidence, or if it is `registry`-tier
  and has a receipt. A registry value without a receipt is not knowable, and neither is any
  other tier without grounded evidence. The D-017 publish gate for LLM-extracted values is
  unchanged.

## Commands (store copy)

```sh
cp .agent-runs/567/a1/m1.sqlite .agent-runs/569/a2/m1.sqlite
DM_DATABASE_URL=sqlite:///.agent-runs/569/a2/m1.sqlite landscape export --scope <pack> --format json --out .agent-runs/569/a2/export.jsonl
landscape mosaic --scope <pack> --scores <scores> --export <export> --out <html> --knowable-only --status in_scope
```

Before uses the round-567 export (base code). After uses the export from this branch. Both are
rendered with this branch's mosaic.

## Knowable-only fact columns (22 in-scope entities)

| Column | Before | After |
| --- | --- | --- |
| founded | hidden, 0/22 | shown, 10/22 |
| register status | hidden, 0/22 | shown, 10/22 |
| employees band | hidden | hidden (no values) |
| owner | hidden | hidden (no values) |

Sidecar: `attributes_shown` was 0 and is now 2. Criteria are unchanged (16 shown, 1 excluded).

## Residuals

- The receipt names the writing run (id, stage and start time in UTC). The register file's source
  URL or id and its sha256 are not stored per value. Carrying them needs a column or a sidecar,
  which is a schema change and was not made here.
- `recorded_utc` is when the apply run started, not when the register was fetched.
- The store copy was not served.
