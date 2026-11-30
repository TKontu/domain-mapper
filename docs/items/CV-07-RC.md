# CV-07-RC: persist the route confidence label

Status and dependencies live in the canonical backlog, not duplicated here.

- Origin: CV-07 residual (todo.md CV-07 row, round 253): "route confidence not persisted".
  `core.verify.route` returns `Route.confidence` as a label (`high`/`medium`/None) and
  `record_assessment` dropped it. The float column `assessment.confidence` is reserved for later
  stages, so the label cannot go there (planner decision round 297).
- Target references: ARCHITECTURE.md assess section; D-003 (neutral fixtures, inline or
  `scopes/_example/`).
- Objective: nullable `assessment.route_confidence` (String(16)); `record_assessment` stores
  `route.confidence` (NULL when None). Existing databases gain the column through
  `core.migrate.migrate_additive`. `CurrentAssessment.route_confidence` (default None) exposes it
  to readers; no export or CLI format changes.
- Acceptance: tests in `tests/test_assessment_store.py` (label stored for high/medium, NULL for
  None; an old-schema DB gains the column via `migrate_additive`) fail on base, pass at head;
  full local gate green.
- Non-goals: prompts, schemas, CLI output, unit hash versions, the float `confidence` column and
  its readers, new migration code, decisions, ARCHITECTURE.md, live calls.
- Connections / scale: no new public function; the column is written by the existing
  `record_assessment` callers (flat and staged assess). One extra short string per row.
