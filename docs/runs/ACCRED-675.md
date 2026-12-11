# ACCRED-675: why accreditation columns went 2 -> 0 in the capability map (round 675 / A1)

Follow-up for CAPMAP-582 (HANDOFF r674). Base 79439c7. Offline, 0 USD. Aggregates only (D-003).

## Answer

No render after CAPMAP-582 lost accreditation except PDFFILL-670. That run is consistent with calling
`capability-map` **without `--entity-names-db`**. Without it the renderer has no identifier
confidence (`_identifiers` returns `{}`), so:

- the accreditation cell "checked, not listed" (register `not_found`; needs a high/medium identifier, LM r546)
  stays blank, and the two accreditation columns fall under the 30% bar (`MIN_SHARE`);
- the country fact column (also needs a high/medium identifier) falls under the bar too.

The rule (`MIN_SHARE` 0.30, `MIN_PROVIDERS` 2), the export and the store data did not change. Nor
did the accreditation code: since cf8ffd5, `git log` on `core/capability_map.py` shows only
added origin detail. A taxonomy re-run touches only services and sectors.

PDFFILL-670's "before" figure (18.1%, 48 columns) is the same render without identifiers. Its
note that the gap to 20.0% comes from the regenerated export is wrong: the regenerated export has
the same register rows and facts as the FACTS-604 export.

## Accreditation columns per render (23 providers, bar = 7)

| Render | Source | Accreditation columns | Fill |
| --- | --- | ---: | --- |
| CAPMAP-582 (r581 M1) | `.agent-runs/581/a7/m1/fill.json` | 2 | 50.0% (23/46) |
| CAPMAP-583 (r583 M1) | `.agent-runs/583/a2/m1` (docs/runs/CAPMAP-582.md) | 2 | 50.0% (23/46) |
| FACTS-604 | `.agent-runs/604/a1/render/fill.json` | 2 | 50.0% (23/46) |
| CAPMAP-612 | `.agent-runs/612/a1/render/fill.json` | 2 | 50.0% (23/46) |
| CAPMAP-615 | `.agent-runs/615/a1/m1/fill.json` | 2 | 50.0% (23/46) |
| PDFFILL-670 before/after | docs/runs/PDFFILL-670.md (run dir no longer on disk) | 0 | - |

## Reproduction (this round)

Inputs: a copy of the FACTS-604 store (`.agent-runs/604/a1/m1.sqlite`) and its pack copy, the
r571 items and the r583 taxonomy. Code: base 79439c7. The source store was opened read-only;
only the copy was used.

| Step | Result |
| --- | --- |
| `landscape export` (store copy, base code) | 340 rows, 38 with `register` (2 criteria, 21 entities), 4 fact keys; register outcomes identical to the FACTS-604 export |
| `capability-map` without `--entity-names-db` | 48 columns, 18.1% (200/1104); facts 4 (country excluded), accreditation 0 (2 excluded) |
| `capability-map` with `--entity-names-db <store copy>` | 51 columns, 20.0% (235/1173); facts 5, accreditation 2, 50.0% (23/46) |

The run with the flag matches FACTS-604/CAPMAP-612/615 exactly. The run without it matches
the PDFFILL-670 "before" exactly.

Per accreditation column (store copy; 12 entities with a high/medium identifier):

| Column | listed (confirmed) | checked, not listed (high/medium id) | Cells with ids | Cells without ids | Passes 30% without ids |
| --- | ---: | ---: | ---: | ---: | --- |
| criterion 1 | 3 | 7 | 10 | 3 | no |
| criterion 2 | 6 | 7 | 13 | 6 | no |

## Fix

Defect: the renderer dropped these columns without saying why. `capability-map` now prints a
stderr warning when the export has register checks and no identifiers were loaded:
`warning: export has register checks but no identifiers (--entity-names-db); 'checked, not listed' and country cells stay blank`
(`tests/test_capability_map.py::test_cli_map_warns_register_checks_without_identifiers`,
failing first). The rule itself is unchanged. LM r546 is a design choice: "checked, not listed"
needs a high/medium identifier.

## Residuals

- PDFFILL-670's after-render (18.6%, 51 columns) was never re-run with `--entity-names-db`. Its
  run dir is gone. Expect accreditation 2 columns and country back if it is re-rendered with the flag.
- Identifier confidence is read only through `--entity-names-db`, which also requires a
  gitignored output (names). A separate identifiers flag would be a design change and is not made here.
