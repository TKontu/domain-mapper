# CAPMAP-678: PDFFILL-670 store re-rendered with `--entity-names-db` (round 678 / A1)

Follow-up for CAPMAP-582 (HANDOFF r677; ACCRED-675 residual). Base 6455490. Offline, 0 USD, no LLM
calls. Aggregates only (D-003).

## Inputs (private, gitignored `.agent-runs/678/a1/`)

Copies of the PDFFILL-670 lane run dir: the "after" store (`m1.sqlite`, sha256 checked unchanged after
the run), its pack copy, the merged items (`items-merged.jsonl`) and the after taxonomy
(`after/taxonomy.json`, 20 services, 45 sectors). The source store, served review root, scopes/fa and
other worktrees were not written.

## Commands (base code, `DM_DATABASE_URL` at the store copy)

| Step | Command | rc | Result |
| --- | --- | ---: | --- |
| export | `landscape export --scope <pack copy> --format json` | 0 | 340 assessments; byte-identical to the PDFFILL-670 after export |
| render without ids | `capability-map --items <merged> --taxonomy <after> --export <export>` | 0 | 51 columns, 18.6% (218/1173): reproduces PDFFILL-670 after exactly; prints the ACCRED-675 warning |
| render with ids | same + `--entity-names-db <store copy>` | 0 | 54 columns, 20.4% (253/1242) |

## Fill (23 providers)

| Grid | PDFFILL-670 after (no ids) | This run (with ids) |
| --- | ---: | ---: |
| Overall | 51 col, 18.6% (218/1173) | 54 col, 20.4% (253/1242) |
| Services | 19 col, 18.8% (82/437) | 19 col, 18.8% (82/437) |
| Sectors | 28 col, 14.9% (96/644) | 28 col, 14.9% (96/644) |
| Company facts | 4 col, 43.5% (40/92) | 5 col, 45.2% (52/115) |
| Accreditation | 0 | 2 col, 50.0% (23/46) |

Columns excluded with ids: services 1, sectors 17, facts 0, accreditation 0 (72 considered).
The country fact column and both accreditation columns return, as ACCRED-675 predicted.

Comparison: FACTS-604 20.0% (235/1173, 51 columns) -> this 20.4% (253/1242, 54 columns).
Against PDFFILL-670's reported 18.6% the true post-PDFFILL fill with identifiers is 20.4%. The
gain over FACTS-604 is the PDFFILL-670 taxonomy re-run (services +1, sectors +2 columns, +18
filled cells; LLM-built); facts and accreditation are identical to FACTS-604 (5 columns / 2 columns
50.0%).

## RESCREEN-674 verdicts

Not applied. They sit in a different store lineage (the VERIFY-671 store copy), not in the
PDFFILL-670 store, and `capability-map` has no screen-verdict filter; applying them would need a
cross-store join or a new flag (a design question, not done here).

## Residuals

- Render private, not published (no scope-fa PR, per assignment).
- RESCREEN-674 verdicts not reflected in the map's provider set (above).
