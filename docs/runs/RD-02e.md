# RD-02e: publish-gate export on the two-judge database (round 503, D-017)

**Input:** a copy of the RD-02c database (round 502 A2), with judge 1 `deepseek-v4-flash` and
judge 2 `MiniMax-M3.1-Flash` at prompt version `rd02-v1`. The original file was not opened for
writing. Command: `landscape export --publish-gate`, JSON and CSV. Both formats give the same
counts. No cloud or LLM call was made and no USD was spent. The tables below give counts only
(D-003).

## Export counts

200 current assessments were exported.

| publish | reason | rows |
| --- | --- | --- |
| published | | 11 |
| unverified | refuted | 4 |
| unverified | judge_disagreement | 2 |
| unverified | unchecked | 1 |
| unverified | unsure, interim_judge, same_family_judge, judge_unknown, needs_second_judge, not_grounded, no_origin | 0 each |
| n/a (silent) | | 182 |

The export reports **model-judged precision 0.733 = confirmed 11 / (confirmed 11 + refuted 4)**
(basis: LLM-built, judges MiniMax-M3.1-Flash and deepseek-v4-flash). Silent cells count as n/a
and do not enter this figure, even when judges answered them.

## The 14 cells both judges confirm

Each judge's own verdict was recomputed per cell with `cell_supports` and `cell_verdict`. The
result matches RD-02c and RD-02d: 14 confirmed by both, 4 refuted by both, 5 split
confirmed/refuted and 1 with judge 1 unsure and judge 2 confirmed.

| stored status | cells | published | two-judge rule applies |
| --- | --- | --- | --- |
| strong | 1 | 1 | yes, met (2 independent judges) |
| red_flag | 0 | 0 | yes |
| standard | 5 | 5 | no |
| weak | 4 | 4 | no |
| silent | 4 | n/a | no |
| **Total** | **14** | **10** | |

The strong cell publishes under D-017 because both judges come from families other than the
extractor's. No red_flag cell is among the 14.

## Other cells

- Unsure/confirmed (1): the export counts this cell as `confirmed`, because the pooled verdict
  has one quote that judge 2 fully supports and the per-judge disagreement check looks only at
  refuted. Its status is standard, so a single independent judge is enough to publish it. It is
  the 11th published row. This follows the D-017 rule as written, but it is the only published
  cell that the two judges did not both confirm.
- Split (5): 2 non-silent cells are withheld as `judge_disagreement` and 3 silent cells are n/a.
- Refuted by both (4): all withheld as `refuted`.
- Unchecked (1): a grounded cell that neither judge answered, withheld as `unchecked`.

## Result

The export ran cleanly and its counts agree with RD-02c/RD-02d, so the engine was not changed.
Withholding by `no_origin` and `interim_judge` is 0 on this database.
