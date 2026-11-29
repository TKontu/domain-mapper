# CV-04b / CV-08 seen-run on an existing DB

## Round 250 (planner, seen-run)

2026-11-29, main 59faedf, planner: on a copy of the gold v2 run DB (created before round 248, so
without the CV-04/CV-08 schema), offline, no model call, no spend.

- Before: `evidence` lacked `offering_row_id`, `source_tier`, `page_kind`; no `entity_brief` or
  `offering` tables.
- `landscape evidence-audit --sample 40 --seed 1`: rc 0, 40 assessments audited, 36 evidence rows;
  `source_tiers` reported, all 36 `unset` (rows predate CV-08).
- After: the columns and both tables exist (CV-04b `migrate_additive` via `create_all`).
- `landscape assessments`: rc 0 on the migrated copy.

Effect: CV-04b seen on an existing DB. CV-08 tier writing still needs a live `assess` to be seen.
Outputs stay private under `.agent-runs/250/seen/` (local).
