# UK01-APPLY-660: entity-names --apply on a copy, then one live ch_api run (round 660 / A2)

Item UK-01 (todo.md REGIONS-EST). Base 941bc4e. Spend: 0 USD (no LLM). Aggregates only (D-003).
One live `ch_api` process (DELAY_S 0.6), profile and company search only; no officers, PSC or
filing history. The primary and served stores, scopes/fa and the r657 source copy were not touched.

## Setup (private, not tracked)

Store and pack copied from the UK01-NAME-657 copy (`.agent-runs/657/a2/`, store `m1.sqlite`) into
`.agent-runs/660/a2/`. The Companies House key was loaded from the coordinator `.env` into the
process environment only (never printed).

```sh
export DM_DATABASE_URL=sqlite:///<store copy>
landscape entity-names --scope <pack copy> --apply
landscape attributes-from-register --scope <pack copy> --source ch_live            # dry run
landscape attributes-from-register --scope <pack copy> --source ch_live --apply    # live, once
```

| Step | Count line |
| --- | --- |
| entity-names --apply | entities 41 title_form 17 renamed 13 flagged 4 missing_raw 345 |
| dry run | entities 41 matched 0 unmatched 41 ambiguous 0 values would_store 0 unchanged 0 empty 0 by_identifier 0 would_fetch 4 |
| apply (live) | entities 41 matched 1 unmatched 40 ambiguous 0 values stored 3 unchanged 0 empty 3 by_identifier 0 requests 4 |

Both register runs printed the notice line:
`Contains public sector information licensed under the Open Government Licence v3.0.`
would_fetch 4 was within the abort limit of 10.

## Aggregates

| Measure | Count |
| --- | ---: |
| entities renamed / flagged (entity-names) | 13 / 4 |
| GB name queries (would_fetch) | 4 |
| Companies House requests made | 4 |
| matched / unmatched / ambiguous | 1 / 40 / 0 |
| values stored / empty | 3 / 3 |
| fetch errors | 0 (exit 0, no RegisterError) |

First non-zero UK fill: after the rename, 1 of the 4 GB name queries found an exact Companies House
match (was 0 of 4 in UK01-LIVE-653). The 40 unmatched include 37 entities with no GB presence.

## Residuals

- 3 GB names still unmatched; UK01-DIAG-655 attributed 2 of the 4 original misses to non-UK
  companies, so at most 1 is a real GB miss. Not diagnosed per name here (no names in tracked files).
- 3 register-declared values came back empty for the matched entity (the register had no value).
- Fill is on a private store copy only; the primary store is unchanged. No code change.
