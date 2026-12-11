# SCREENMAP-684: screen verdicts in the capability map's provider set (round 684 / A1)

Follow-up for CAPMAP-582 (CAPMAP-678 residual "RESCREEN-674 verdicts not reflected"). Base 6829475.
Offline, 0 USD, no LLM calls. Aggregates only (D-003).

## Change

`landscape capability-map --screen-db <sqlite>` (optional) keeps only providers whose `entity.status`
in that store is `in_scope`. `record_screen_result` moves the status with every verdict, so the status
is the latest screen verdict. Providers absent from the store are dropped too (no verdict); their
items and export rows leave the column counts. stderr prints
`screen filter: kept K of N providers (not in_scope X, no verdict Y)`.

Join key: entity id. Because the screen store may be another lineage, when `--entity-names-db` is also
given the id join is checked on `primary_domain`; any mismatch exits 2 (stores cannot be joined by
id). Without the flag behaviour is unchanged. Tests: 3 offline CLI tests with a tiny SQLite fixture
(`tests/test_capability_map.py`).

## Inputs (private, gitignored `.agent-runs/684/a1/`)

Copies of the CAPMAP-678 inputs (PDFFILL-670 after store, merged items, after taxonomy, export) and
of the RESCREEN-674 store (`m1.sqlite`, after re-screen). Both store copies sha256-checked unchanged
after the runs. Primary/served stores, scopes/fa and other worktrees were not written (read-only copy).

## Join check

All 23 map providers exist in the RESCREEN-674 store under the same id with the same
`primary_domain` (23/23); the domain check passed in the run (exit 0).

## Commands (`--entity-names-db` = CAPMAP-678 store copy)

| Step | Command | rc | Result |
| --- | --- | ---: | --- |
| before | `capability-map --items <merged> --taxonomy <after> --export <export> --entity-names-db <store>` | 0 | reproduces CAPMAP-678 with ids exactly |
| after | same + `--screen-db <RESCREEN-674 store copy>` | 0 | kept 12 of 23 (not in_scope 11, no verdict 0) |

Latest verdict of the 23 providers in the screen store: in_scope 12, out_of_scope 7, borderline 2,
insufficient_text 2.

## Fill

| Grid | Before (23 providers) | After (12 providers) |
| --- | ---: | ---: |
| Overall | 54 col, 20.4% (253/1242) | 35 col, 28.1% (118/420) |
| Services | 19 col, 18.8% (82/437) | 13 col, 26.9% (42/156) |
| Sectors | 28 col, 14.9% (96/644) | 15 col, 21.1% (38/180) |
| Company facts | 5 col, 45.2% (52/115) | 5 col, 43.3% (26/60) |
| Accreditation | 2 col, 50.0% (23/46) | 2 col, 50.0% (12/24) |

Fill rises mostly because fewer providers make the >= 2 provider service/sector rule drop sparse
columns; it is not new evidence.

## Residuals

- The 2 borderline verdicts predate RESCREEN-674 (not re-screened); borderline is dropped by design.
- Verdicts are one LLM screen each (no second-model check), as RESCREEN-674 notes.
- Render private, not published (no scope-fa PR).
