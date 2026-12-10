# CAPMAP-620: mosaic --review-root on real data (round 620 / A1)

Residual checked: CAPMAP-618 "mosaic re-render needs a read-only scores-export" (PR #1153).
Base f152b3e (origin/main, contains #1153). Spend: 0 USD (offline, no LLM, no fetch). Aggregates
only (D-003). The original FACTS-604 store was not modified (sha256 checked after the run).

## Inputs and commands (private, not tracked)

- Store: fresh copy of the FACTS-604 `m1.sqlite` placed in the round-620 run dir.
- Scope pack and output root: fresh clone of scope-fa at 3c43c0b; output starts from a copy of
  `review/m1`.
- Export: FACTS-604 `export-after.jsonl` (as CAPMAP-615).

```sh
export DM_DATABASE_URL=sqlite:///<store copy>
landscape scores-export --scope <scope-fa> --out scores.jsonl      # 39 entities, 2 skipped (no screen)
landscape mosaic --scope <scope-fa> --scores scores.jsonl \
  --export <export-after.jsonl> --review-root <copy of review/m1>  # registered 40 pages
```

## Result

| Measure | Served (before) | After mosaic |
| --- | --- | --- |
| pages.json entries | 27 | 44 |
| Real title / fallback `entity <id>` | 27 / 0 | 27 / 17 |
| `mosaic` key present | yes | yes |
| Entity pages in `pages/` (excl. mosaic) | 27 | 44 |
| Files differing from served | - | 24 changed (22 entity pages, mosaic.html, pages.json) |
| Files only in render | - | 17 (new entity pages) |

## Finding

PR #1153 works on real data: all 27 existing titles are kept, and no served title falls back to
`entity <id>`. The 17 fallback titles belong only to entities that were not in the served index
before (no `--entity-names-db` was given, per the packet).

The render is **not publishable**. `mosaic --review-root` overwrites the 22 capability-map entity
pages with its own thinner entity pages: about 60 KB down to 17 KB, and the "Capability map
evidence" and profile sections are gone. Proposing it would make the served review worse. **No
scope-fa PR was opened**, although the render differs from the served copy.

## Residuals

- `mosaic --review-root` overwrites existing richer (capability-map) entity pages. It needs either
  a skip-existing/merge mode or a separate mosaic entity dir before a real-data mosaic can be
  published. This is a planner decision.
- The 17 new entries would need `--entity-names-db` to get real titles in a private render.
