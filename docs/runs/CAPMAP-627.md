# CAPMAP-627: mosaic --review-root with --entity-names-db on real data (round 627 / A1)

Item: CAPMAP-582. Checks PR #1161 (`mosaic --review-root` keeps existing entity pages) on real data.
Base d290e25 (origin/main, contains #1161). Spend: 0 USD (offline, no LLM, no fetch). Aggregates
only (D-003).

## Inputs and commands (private, not tracked)

- Store: fresh copy of the FACTS-604 `m1.sqlite` in the round-627 run dir. Original sha256
  `2558775e…2465a66` before and after the run. The copy was unchanged as well.
- Scope pack and output root: fresh clone of scope-fa at 634c4d8 (current main, includes the r621
  mosaic publication a2faf9b). Output starts from a copy of the served `review/m1`.
- Export: FACTS-604 `export-after.jsonl` (as CAPMAP-620).

```sh
export DM_DATABASE_URL=sqlite:///<store copy>
landscape scores-export --scope <scope-fa> --out scores.jsonl   # 39 entities, 2 skipped (no screen)
landscape mosaic --scope <scope-fa> --scores scores.jsonl --export <export-after.jsonl> \
  --review-root <copy of review/m1> --entity-names-db <store copy>
# kept 39 existing entity pages, wrote 0; registered 40 pages
```

## Result

| Measure | Served (before) | After mosaic |
| --- | --- | --- |
| pages.json entries | 44 | 44 (byte-identical) |
| Real title / fallback `entity <id>` | 27 / 17 | 27 / 17 |
| Files in `pages/` | 45 | 45 |
| Existing entity pages changed | - | 0 |
| Files differing from served | - | 1 (`mosaic.html`, 341.9 KB to 345.4 KB) |
| Files only in render | - | 0 |

## Finding

PR #1161 works on real data: all 39 entity pages that mosaic would write were kept byte-identical,
and no served title was lost. The served `review/m1` already contains the r621 render (scope-fa
a2faf9b), so the 17 new pages already exist there with fallback titles.

`--entity-names-db` changes only the mosaic cells. Pages that are kept are not re-titled, so the
17 fallback titles stay. The render adds no pages with real titles. **No scope-fa PR was opened**
because the packet's publish condition (new pages with real titles) is not met. A mosaic-only
change would be the only difference.

## Residuals

- The 17 fallback `entity <id>` titles in served pages.json need a title refresh for kept pages
  (for example, `--entity-names-db` updating titles of kept entries) before they can be fixed
  without overwriting pages. This is a planner decision.
