# CV-10-QV2: quote-vote tie order independent of sample order for unvalued statuses

Status and dependencies live in the canonical backlog, not duplicated here.

- Origin: residual nit of PR #588 (todo.md CV-10 row, round 290): `vote()` in
  `core/assess_staged.py` ranked every unvalued non-silent status equally, so a tie between two
  distinct unvalued statuses went to the first sample.
- Target references: ARCHITECTURE.md assess section; D-003 (neutral fixtures, inline or
  `scopes/_example/`).
- Objective: among unvalued non-silent statuses, break a tie by position in
  `rubric.status_scale` (earlier = lower). Silent and valued ranking unchanged.
  `QUOTE_VOTE_VERSION` bumps to `cv10-qv-v2` because stored `--quote-vote` results can differ.
- Acceptance: a test in `tests/test_assess_staged.py` with two unvalued statuses tied 1-1 picks
  the same status in both sample orders; fails on base, passes at head; full local gate green.
- Non-goals: prompts, schemas, CLI, decisions, ARCHITECTURE.md, live calls.
- Connections / scale: no new public symbol; `vote` is called by the opt-in `--quote-vote` path;
  O(statuses) extra map per call.
