# CAPMAP-621: mosaic --review-root keeps existing entity pages (round 621 / A1, CAPMAP-582)

Residual fixed: CAPMAP-620 "`mosaic --review-root` overwrites existing richer capability-map
entity pages". Base e602079. Spend: 0 USD (offline, no LLM, no fetch). Aggregates only (D-003).
The original FACTS-604 store was not modified (sha256 checked after the run).

## Change

In `--review-root` mode the mosaic no longer writes an entity page whose file already exists under
`review_root/pages/`. The existing file is kept byte-for-byte. Its `pages.json` title is kept when it
is non-empty, and `mosaic.html` still links to it. Pages are written only for entities that have no
page yet. This is the default; there is no new flag. Stdout reports
`kept N existing entity pages, wrote M`. `mosaic.html` is always rewritten.
Test: `tests/test_mosaic_review_root.py::test_review_root_keeps_existing_entity_pages` failed
before the fix (page overwritten) and passes after it.

## Real-data render (private, not tracked)

Same inputs and commands as CAPMAP-620: a fresh copy of the FACTS-604 store, a fresh clone of
scope-fa at 3c43c0b, and output into a copy of `review/m1`. scores-export: 39 entities, 2 skipped.
Mosaic stdout: `kept 22 existing entity pages, wrote 17`.

| Measure | Served (before) | After mosaic |
| --- | --- | --- |
| pages.json entries | 27 | 44 |
| Real title / fallback `entity <id>` | 27 / 0 | 27 / 17 |
| Served titles changed | - | 0 |
| `mosaic` key present | yes | yes |
| Existing files in `pages/` byte-identical (excl. mosaic.html) | - | 27 / 27 |
| New entity pages | - | 17 |
| Files removed | - | 0 |
| Files changed | - | 2 (mosaic.html, pages.json) |

## Publication

The render only adds pages, adds index entries and updates the mosaic. No existing entity page gets
smaller. A scope-fa proposal (`review/m1` only) was opened as scope-fa PR #25. The loop manager
merges it after the open note.

## Residuals

- The 17 new entries use fallback titles; real titles need `--entity-names-db` in a private render.
- Mosaic entity pages written by an earlier mosaic run are now also kept, not refreshed. To refresh
  one, delete it before re-rendering.
