# CV-10-SG: per-criterion subject-gate opt-out (`subject_gate: false`)

Status and dependencies live in the canonical backlog, not duplicated here.

- Origin: docs/reviews/cv10-overclaim-287.md proposal 1; operator approved cv10-subject-optout
  (HANDOFF rulings): pack flag `subject_gate: false`, decision entry D-011 (owed operator, separate PR).
- Objective: a rubric criterion may set `subject_gate: false`; under `assess --staged --subject-match`
  such a criterion is never stored silent with `subject_not_direct` (its extraction goes on to the
  verifier as without the gate). Default `true`; unset leaves `canonical_json` unchanged.
- Acceptance: tests in `tests/test_assess_staged.py` (and scope-pack test) — criterion with
  `subject_gate: false` and subject `adjacent` reaches the verifier; default still gated;
  canonical JSON of a criterion without the field unchanged. Fail on base, pass at head; full gate green.
- Non-goals: decisions.md, ARCHITECTURE.md, prompts, live calls, private pack edits.
- Connections / scale: field read only by the existing `--subject-match` path; no new public symbol
  beyond the model field.
- Evidence: live attempt round 345 (docs/runs/SG-345.md): real `assess --staged --subject-match --cloud` on a scratch `_example` copy, two seeds; extractor returned silent for both criteria, gate not exercised — not seen (0.0213 USD).
