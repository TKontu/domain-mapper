# ES-01 acceptance: re-assess of the 4 affected M1 cells with --entity-identity (round 529/A2)

- Item: ES-01. Base 715f8d5. Store: copy of the round 528/A1 M1 store at
  `.agent-runs/529/a2/m1.sqlite` (gitignored; original not edited). Additive migration runs on
  export (`create_all`). Models: extractor/verifier deepseek-v4-flash; judges kimi-k2.6 and
  MiniMax-M3.1-Flash (cloud). No local GPU model, no server touched.
- Spend: 0.137 USD in total (deepseek-v4-flash 0.0824, kimi-k2.6 0.0432, MiniMax-M3.1-Flash
  0.0113; includes preflights). Cap 6 USD; worst case before running 4 x 0.5 USD budget.

## Cells (from docs/runs/M1-11.md, cause "other organisation of the same group")

| Audit cell | Entity, criterion | Before (id, answer, basis, gate) | After (id, answer, basis, actor, gate) |
| --- | --- | --- | --- |
| 533 -> 977 | 21, ai_validation | 977, weak (capped from standard), stated, withheld `judge_disagreement` | 1057, strong, stated, unit, **published** (both judges confirm) |
| 948 | 33, iso17020 | 948, standard, stated, withheld `refuted` | 1054, silent (`not_addressed`), n/a |
| 949 | 33, iso17025 | 949, standard, stated, withheld `refuted` | 1055, silent (`not_addressed`), n/a |
| 950 | 33, iso9001 | 950, strong, stated, withheld `refuted` | 1056, silent (`not_addressed`), n/a |

- Cells of entity 33: the extractor itself answered silent; its rationale names the other
  national sites of the group as the holders of the documents. No quote was kept, so no actor is
  stored and the abstain reason is `not_addressed`, not `other_organisation`.
- Cell of entity 21 (after the M1-10 merge the kept entity is the organisation itself): new quotes
  are the entity's own case study and customer list; stored `stated` (actor unit). Kimi first
  returned errors on both quotes (status error); one re-run judged 1 of 2 quotes (yes/yes), the
  second quote stayed an error. MiniMax: 2 of 2 yes/yes.

## Publish gate (LLM-built, judges MiniMax-M3.1-Flash and kimi-k2.6)

| | Before | After |
| --- | --- | --- |
| published | 40 | 41 |
| withheld refuted / unsure / unchecked / judge_disagreement | 5 / 3 / 1 / 5 | 2 / 3 / 1 / 4 |
| n/a (silent) | 303 | 306 |
| entities with a published cell | 17 | 18 |
| precision (confirmed / (confirmed + refuted)) | 0.889 | 0.954 |

## R528 review note (parent/sister case studies: group or other)

- Not observable here: the extractor raw output (per-quote actor) is not stored in `llm_call`,
  and none of the 4 cells kept a group or other quote. For sister-site documents the extractor
  went silent itself (the outcome ES-01 wants). The 977/1057 parent case is gone since the merge.
  Residual: no run has yet stored an `inferred` group cell (`es01_group_to_unit`).

## Commands

```sh
. .agent-runs/529/a2/env.sh   # DM_DATABASE_URL -> store copy, models as above
landscape export --scope <pack> --format json --out $R/gate-before.json --publish-gate
DM_LLM_BUDGET_USD=0.5 landscape assess --scope <pack> --entity E --criterion K --staged \
  --gate-ceiling --subject-match --conjunct-cap --quote-vote 3 --entity-identity
  # (33, iso17020) (33, iso17025) (33, iso9001) (21, ai_validation)
landscape support-check --scope <pack> --judge model  --cell 1057 --max-usd 0.5 --out $R/j1.json  # re-run: j1b.json
landscape support-check --scope <pack> --judge model2 --cell 1057 --max-usd 0.5 --out $R/j2.json
landscape export --scope <pack> --format json --out $R/gate-after.json --publish-gate
```
