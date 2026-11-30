# CV-07-BC: batch size cap counts criterion heads

Status and dependencies live in the canonical backlog, not duplicated here.

- Origin: CV-07 residual (todo.md CV-07 row, round 263): "size cap counts evidence chars only".
  `core.assess_staged.plan_batches` sized each unit by its formatted evidence, while
  `build_batch_prompt` also emits per criterion a head (question and status lines) and an
  evidence section header, so long questions or status scales could push a batch over the cap.
- Target references: ARCHITECTURE.md assess section; D-003 (neutral fixtures).
- Objective: per-unit batch cost = criterion head + evidence section header + formatted
  evidence, built by the same private helpers (`_criterion_head`, `_evidence_section`) that
  `build_batch_prompt` uses, so cost and prompt cannot drift. `plan_batches` gains keyword
  `rubric` (None keeps evidence-only cost); `assess_staged_batch` passes it. Prompt text,
  `BATCH_PROMPT_VERSION` and `MAX_BATCH_EVIDENCE_CHARS` value unchanged (comment updated).
- Acceptance: `tests/test_assess_staged_batch.py::test_size_cap_counts_criterion_heads_when_rubric_given`
  (two units whose evidence fits the cap but whose heads push it over are split when the rubric
  is passed) fails on base, passes at head; full local gate green.
- Non-goals: prompt text, schemas, CLI output, unit hashes, decisions, ARCHITECTURE.md, live calls.
- Connections / scale: no new public symbol; production caller is `assess_staged_batch`. Cost is
  a few string builds per criterion.
- Residual: the shared context block (entity profile and gated items) and the fixed instruction
  text are not counted against the cap.
