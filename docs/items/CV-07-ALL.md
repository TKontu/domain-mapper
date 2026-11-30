# CV-07-ALL: `assess --staged --batch --all` streaming

Status and dependencies live in the canonical backlog, not duplicated here.

- Origin: CV-07 residual (todo.md CV-07 row, round 253): "`--all` streaming". `assess --staged
  --batch` needed `--entity`, so a full pass took one invocation (and one run row) per entity.
- Target references: ARCHITECTURE.md assess section; D-003 (neutral fixtures).
- Objective: `landscape assess --scope S --staged --batch --all [--limit N]` runs the existing
  per-entity batch path (`_run_assess_batch`, same flags and gates) for every entity with a
  current brief, in entity-id order, inside one `assess` run. Per entity it prints `entity ID
  criteria N failed F adjudicated A` (or `entity ID skipped no-chunks` when the entity has a
  brief but no stored chunk); at the end `entities N failed F adjudicated A`. Exit 1 after all
  entities when any unit failed (run FAILED) or any outcome is adjudicated (run FINISHED), else
  0. `--limit` caps the entities processed. Unit hashes unchanged, so reruns skip done units.
- Validation (exit 2, no run row): `--all` with `--entity` or `--criterion`; `--all` without
  `--staged --batch`; `--limit` without `--all` or below 1. Existing messages unchanged.
- Acceptance: `tests/test_assess_batch_all.py` (two entities with chunks and briefs, one with
  chunks but no brief, one with a brief but no chunks; adjudicate and failed-unit exits; limit;
  validation) fails on base, passes at head; full local gate green.
- Non-goals: prompt text, `BATCH_PROMPT_VERSION`, schemas, unit hashes, parallelism,
  decisions, ARCHITECTURE.md, live calls.
- Connections / scale: new private helpers only (`_run_assess_all`, `_iter_brief_pages`,
  `_has_chunks`), production caller `run_assess`. Entity ids are paged 500 at a time and each
  page's briefs come from `core.brief_store.current_briefs`, consumed before any write so no
  read cursor stays open; only one entity's chunks are read at a time (as in the single-entity
  batch path). Entities run sequentially; LLM spend is bounded only by `--limit`.
- Residuals: entities with chunks but no brief are skipped silently (not listed); not yet seen
  in a live run.
