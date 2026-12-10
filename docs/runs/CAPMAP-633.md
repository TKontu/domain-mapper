# CAPMAP-633: real titles for the 17 fallback-title entity pages (round 633 / A1)

Item: CAPMAP-582. Fixes the CAPMAP-627/r628 residual: 17 served entity pages had the fallback
title `entity <id>` and predate the generator marker, so `--refresh-own` kept them. Base 789ab2b
(contains #1173 `mosaic --refresh-own`). Spend: 0 USD (offline, no LLM, no fetch). Aggregates only
(D-003).

## Inputs and commands (private, not tracked)

- Store: fresh copy of the FACTS-604 `m1.sqlite` in the round-633 run dir. Original sha256
  `2558775e…2465a66` before and after. The copy was unchanged as well.
- Scope pack and output root: fresh clone of scope-fa at 634c4d8 (current main). Output starts
  from a copy of the served `review/m1`.
- Export: FACTS-604 `export-after.jsonl` (same as CAPMAP-627).

Telling the 17 apart from the capability-map pages: of the 44 pages.json entries, the 17 fallback
entries are exactly the pages that have no review-site styling and a placeholder `<title>`. All 26
real-title entity pages have the styling. The remaining real entry is `capability-map`. None of the
44 carried the generator marker. Only the 17 fallback page files were deleted in the copy. pages.json
was left as it was: mosaic re-titles entries for named ids.

```sh
export DM_DATABASE_URL=sqlite:///<store copy>
landscape scores-export --scope <scope-fa> --out scores.jsonl   # 39 entities, 2 skipped (no screen)
landscape mosaic --scope <scope-fa> --scores scores.jsonl --export <export-after.jsonl> \
  --review-root <copy of review/m1> --entity-names-db <store copy> --refresh-own
# kept 22 existing entity pages, refreshed 0, wrote 17; registered 40 pages
```

## Result

| Measure | Served (before) | After mosaic |
| --- | --- | --- |
| pages.json entries | 44 | 44 (same keys) |
| Real title / fallback `entity <id>` | 27 / 17 | 44 / 0 |
| Real-title entries or pages changed | - | 0 |
| New pages with generator marker | - | 17 / 17 |
| Files differing from served | - | 19 (17 entity pages, `mosaic.html` 341.9 KB to 345.4 KB, `pages.json`) |
| Files added / removed | - | 0 / 0 |

## Publication

All 27 real-title pages are byte-identical to served, and the fallback count dropped to 0. That
meets the publish condition, so scope-fa proposal branch `proposal/r633-capmap-titles` (only
`review/m1` changed) is open as scope-fa PR #26. An open note was posted for the loop manager to
merge it (LM r563).

## Residuals

- None for the titles. Pages written from now on carry the marker, so `--refresh-own` can refresh them.
