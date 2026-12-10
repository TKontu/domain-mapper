# UK01-LIVE-653: live Companies House name path on a store copy (round 653 / A3)

Item UK01-LIVE-653 (todo.md REGIONS-EST, UK-01). Base b677360. Spend: 0 USD (no LLM). Aggregates
only (D-003). One live `ch_api` process (DELAY_S 0.6), profile and company search only; no
officers, PSC or filing history. The primary and served stores and scopes/fa were not touched.

## Setup (private, not tracked)

Store and pack copied from `.agent-runs/650/a1/` (the UK01-GB-650 copy: 4 GB site presences, source
`ch_live` with adapter `ch_api` and countries [GB]) into `.agent-runs/653/a3/`. The key was loaded
from the coordinator `.env` into the process environment only (never printed).

```sh
export DM_DATABASE_URL=sqlite:///<store copy>
landscape attributes-from-register --scope <pack copy> --source ch_live            # dry run
landscape attributes-from-register --scope <pack copy> --source ch_live --apply    # live, once
```

| Step | Count line |
| --- | --- |
| dry run | entities 41 matched 0 unmatched 41 ambiguous 0 values would_store 0 unchanged 0 empty 0 by_identifier 0 would_fetch 4 |
| apply (live) | entities 41 matched 0 unmatched 41 ambiguous 0 values stored 0 unchanged 0 empty 0 by_identifier 0 |

Both runs printed the notice line:
`Contains public sector information licensed under the Open Government Licence v3.0.`

## Aggregates

| Measure | Count |
| --- | ---: |
| matched / unmatched / ambiguous | 0 / 41 / 0 |
| values stored | 0 |
| fetch errors | 0 |
| Companies House requests made | not measured (at least 4, see below) |

The dry run counted 4 distinct GB name queries, within the abort limit of 6. The live run
finished with exit 0 and no `RegisterError`, so every search call got a response and none had an
exact normalized-name match (no match and no ambiguity). The run did not print a request count. A
counting wrapper around `adapters.ch_api._http_get` saw 0 calls because `ChApiRegister` binds
`_http_get` as a default argument when the class is defined. So the actual request count was not
observed. It is at least 4 (one per distinct query); entities that share a query are not
deduplicated live. Not rerun live (one run allowed).

## Fix

The defect this run exposed: a live run could not report the requests it made. `ChApiRegister`
now counts its HTTP requests (`requests`, profile and search), and live `attributes-from-register`
output on a `ch_api` source ends its count line with `requests N`. The dry-run output is unchanged.
Test: `test_ch_api_apply_reports_requests_made` (offline fake register).

## Residuals

- 0 matches from 4 GB names. Possible causes: the name sent is not the registered name (no exact
  match after LTD/PLC/LLP stripping), the names belong to non-UK companies whose text only mentions
  the UK, or the UK entity has a different name. Not inspected per entity (no names in tracked docs).
- Request count for this run is unknown; the next live run will print it.
