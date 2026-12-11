# UK01-PRIM-664: incidental filter on the store copy, then one live ch_api run (round 664 / A1)

Item UK-01 (todo.md REGIONS-EST). Base 37c8444. Spend: 0 USD (no LLM). Aggregates only (D-003).
One live `ch_api` process (DELAY_S 0.6), profile and company search only; no officers, PSC or
filing history. The primary and served stores, scopes/fa and the r660 source copy were not touched.

## Setup (private, not tracked)

Store `m1.sqlite` and pack copied from the UK01-APPLY-660 copy (`.agent-runs/660/a2/`, already
renamed by entity-names --apply) into `.agent-runs/664/a1/`. GB terms as in UK01-GB-650:
`GB:United Kingdom`, `GB:Great Britain`, `GB:UK office`, type `site`. The Companies House key was
loaded from the coordinator `.env` into the process environment only (never printed; checked
absent from all logs).

## Step 1: presence-extract on the copy

The CLI exposes no `skip_incidental` switch, so "before" is the copy as-is (the r650 extract,
no filter).

| Measure | Count |
| --- | ---: |
| GB presences before (stored, unfiltered r650 extract) | 4 |
| GB matches, r663 filter (dry run) | 3 (`extracted 56 incidental_skipped 1`) |
| GB matches, r663 filter + this round's fix (dry run and run) | 2 (`extracted 54 incidental_skipped 5`) |
| GB presences stored after the run | 4 (unchanged, see defect 3) |
| entity-names dry run | `entities 41 title_form 4 renamed 0 flagged 4 missing_raw 79`: no --apply |

The r663 filter let 2 of the 3 incidental GB mentions from UK01-DIAG-661 through. Of the 2
remaining matches, 1 is a UK office address. The other is a "sample reception hubs: <city>, United
Kingdom" fact line. It names a physical UK location and is kept.

## Code defects found and fixed (TDD, offline tests first)

1. Data-transfer boilerplate written as "personal information" / "European Economic Area (EEA)"
   had no marker: both added to `INCIDENTAL_MARKERS`.
2. A match on a list item line ("- <city>, United Kingdom") was checked without the list's lead-in
   line ("sample shipping hubs:"): `is_incidental` now also checks the nearest preceding non-item
   line when the match is on a `-`, `*`, `•` or `N.` item.
3. The presence-extract unit hash ignored the filter, so a rerun after the filter change skipped
   every unit (`extracted 0 incidental_skipped 0`, `skipped 41`). The hash now includes
   `INCIDENTAL_MARKERS`. Tests are in `tests/test_presence_incidental.py`.

Not fixed (design change, residual): `record_presence` only adds rows. A rerun never removes a
stored presence the filter no longer supports, so the copy keeps all 4 GB rows.

## Step 2: attributes-from-register --source ch_live

| Step | Count line |
| --- | --- |
| dry run | `entities 41 matched 0 unmatched 41 ambiguous 0 values would_store 0 unchanged 0 empty 0 by_identifier 0 would_fetch 2 skipped_foreign 2` |
| apply (live, once) | `entities 41 matched 1 unmatched 40 ambiguous 0 values stored 0 unchanged 3 empty 3 by_identifier 0 requests 2 skipped_foreign 2` |

Both printed `Contains public sector information licensed under the Open Government Licence v3.0.`
would_fetch 2 is within the 1 to 10 limit. Exit code 0, no errors.

| Measure | Count |
| --- | ---: |
| would_fetch / requests | 2 / 2 (was 4 / 4 in UK01-APPLY-660) |
| skipped_foreign (non-UK legal form, no request) | 2 |
| matched / unmatched / ambiguous | 1 / 40 / 0 |
| values stored / unchanged / empty | 0 / 3 / 3 |
| errors | 0 |

The fill is the same as in r660: the same 1 match, with its 3 values unchanged. Requests went
from 4 to 2 because the r662 foreign-form skip applies to the 2 non-UK names. The incidental
filter saved no requests on this copy, because the stored rows were not removed (defect 3 residual).

## Residuals

- Stale presences: a stated presence that the filter no longer supports stays stored. It needs a
  replace-on-rerun rule for presence-extract (one entity, type and basis), with a recorded
  decision, before the primary-store run.
- 1 GB query is still unmatched (the UK sample-reception-hub entity). UK01-DIAG-661 found it
  absent from Companies House under its name.
- The marker list and the list lead-in rule are heuristics, checked only on this copy's 4 GB
  mentions.
