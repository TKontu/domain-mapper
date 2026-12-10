# FACTS-604: register facts on the capability map (round 604 / A1)

Residuals closed: CAPMAP-582 "no size/ownership/sites in store" (partly: business line and sites;
size and ownership are not published by the API) and FILL2-577 / REGTIER-582 "pack still points at
the r567 CSV". Base f90c4ad. Spend: 0 USD (no LLM). Aggregates only (D-003).

## Setup (private, not tracked)

- Store: copy of the newest M1 store (`.agent-runs/597/a2/m1.sqlite`) in `.agent-runs/604/a1/`.
  The primary and served stores were not touched.
- Pack: copy of the private pack with one added source `ytj_live` (adapter `ytj_api`, PRH YTJ v3
  open data, CC BY 4.0). `business_line` / `sites` were already declared in `attributes.yaml`.

## Commands

```sh
export DM_DATABASE_URL=sqlite:///<store copy>
landscape attributes-from-register --scope <pack copy> --source ytj_live            # dry run
landscape attributes-from-register --scope <pack copy> --source ytj_live --apply    # then rerun
landscape export --scope <pack copy> --format json --out <render>/export.jsonl
landscape capability-map --items .agent-runs/571/a7/out/items.jsonl \
  --taxonomy .agent-runs/583/a2/taxonomy.json --export <render>/export.jsonl --out <render> \
  --entity-pages <render>/pages --entity-names-db <store copy>
```

The render starts from a copy of the current scope-fa `review/m1`. The export must be regenerated:
`capability-map` reads facts from the export, not the store.

| Step | Count line |
| --- | --- |
| dry run | entities 41 matched 0 unmatched 41 ambiguous 0 values would_store 0 unchanged 0 empty 0 by_identifier 0 would_fetch 12 |
| apply (live) | entities 41 matched 10 unmatched 31 ambiguous 0 values stored 40 unchanged 0 empty 20 by_identifier 10 |
| rerun | entities 41 matched 10 unmatched 31 ambiguous 0 values stored 0 unchanged 40 empty 20 by_identifier 10 |

Receipts: each of the 4 attributes has 10 values, all `source_tier` registry, PRH API URL, fetch
UTC and a 64-hex sha256 (10 distinct per attribute).

## Fill (23 providers; 30% bar = 7 providers)

| Facts column | Before | After | Passes 30% |
| --- | ---: | ---: | --- |
| country | 12 | 12 | yes |
| founded | 10 | 10 | yes |
| register status | 10 | 10 | yes |
| business line | 0 | 10 | yes (new) |
| sites | 0 | 10 | yes (new) |
| employees band, owner | 0 | 0 | no (not published by the API) |

| Grid | Columns before | Fill % before | Columns after | Fill % after |
| --- | ---: | ---: | ---: | ---: |
| Overall | 49 | 19.1 (215/1127) | 51 | 20.0 (235/1173) |
| Company facts | 3 | 46.4 (32/69) | 5 | 45.2 (52/115) |
| Services / sectors / accreditation | unchanged | | | |

## Bug fixes

None needed.

## Residuals

- Private publication: scope-fa#22 (branch `proposal/r604-facts`), not merged.
- The store-copy export had no facts before the fill. The served `review/m1/export.jsonl` was built
  from an older store that held founded and status. The re-render uses the copy's export.
- The re-rendered pages also pick up renderer script changes merged on main since r597.
- Register fact provenance lines on entity pages show the assessment row's model and run id,
  not the register source. This looks wrong but is cosmetic and was already there for founded.
- Size and ownership remain empty: no public source for them in the pack.
- The store copy is not served.
