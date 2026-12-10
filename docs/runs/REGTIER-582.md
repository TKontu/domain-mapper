# REGTIER-582: first live `ytj_api` register run (round 582 / A2)

Item REGTIER-02. Base 4006ba2. Spend: 0 USD (no LLM). Aggregates only (D-003).

## Source and terms

Public PRH open-data YTJ v3 API (basic company data), one GET per business id, no auth,
identified user agent, 2 s between requests (`adapters/ytj_api.py`). API reachable (HTTP 200,
2026-12-09). Terms as recorded in PRH-567: cite the original source, no PRH/YTJ logos; CC BY 4.0.

## Setup (private, not tracked)

- Store: a copy of the round-581 store (`.agent-runs/581/a7/m1.sqlite`) in `.agent-runs/582/a2/`.
  The primary and served stores were not touched.
- Pack: a copy of the private pack in `.agent-runs/582/a2/pack` with one added source
  (adapter `ytj_api`) and `business_line` / `sites` attributes (`register_field`, as FILL2-577).
  The tracked pack on main is unchanged.

## Commands

```sh
DM_DATABASE_URL=sqlite:///<copy> landscape attributes-from-register --scope <pack copy> --source <ytj_api source>
DM_DATABASE_URL=sqlite:///<copy> landscape attributes-from-register --scope <pack copy> --source <ytj_api source> --apply   # then rerun
```

| Step | Count line |
| --- | --- |
| dry run | entities 41 matched 0 unmatched 41 ambiguous 0 values would_store 0 unchanged 0 empty 0 by_identifier 0 would_fetch 12 |
| apply (live) | entities 41 matched 10 unmatched 31 ambiguous 0 values stored 40 unchanged 0 empty 20 by_identifier 10 |
| rerun | stored 0 unchanged 40 (idempotent) |

Fetched: 12 ids looked up live in about 28 s; fetch_errors 0. 10 of 12 matched; the other 2 as in
PRH-567 (one id names no company, one entity has only a low-confidence identifier, which is not
used). The 20 empty values are employees band and owner, which this API does not publish.

## Values stored per attribute and fill (store copy, 41 entities in scope)

| Attribute | Before | After | Receipts (URL / fetch UTC / sha256) |
| --- | --- | --- | --- |
| founded | 0 | 10 | 10/10/10 |
| register status | 0 | 10 | 10/10/10 |
| business line | 0 | 10 | 10/10/10 |
| sites | 0 | 10 | 10/10/10 |
| employees band | 0 | 0 | not published |
| owner | 0 | 0 | not published |

Fill against the 11 FI entities with a checkable identifier: 0/11 to 10/11 for each of the four
filled attributes. Every stored value has `source_tier` `registry`, a `register_source` that is the
API request URL, a fetch UTC and a 64-hex sha256; 10 distinct sha256 per attribute (one per response).

## Bug fixes

None needed: the live run matched the offline tests.

## Residuals

- The private pack on main does not yet declare a `ytj_api` source or `business_line` / `sites`
  (scope-fa#17 pending); a private pack PR is needed to make this run repeatable from the pack.
- The store copy was not served.
