# RD-02c run: second independent cloud judge (MiniMax) on the support check (round 502)

**Judge 1: `deepseek-v4-flash` (family `deepseek`, `DM_JUDGE_MODEL=deepseek/deepseek-v4-flash`).
Judge 2: `MiniMax-M3.1-Flash` (family `minimax`, `DM_JUDGE2_MODEL=minimax/MiniMax-M3.1-Flash`).**
The extractor family is `claude` (`DM_EXTRACTOR_MODEL`). `support-check --judge model2` checks
before any call that judge 2 differs in family from both the extractor and judge 1. All figures
below are LLM-built; none is expert judgment.

- Code: branch `task/r502-judge2-minimax` at `0d766aa` (the round 500 named-judge code, PR
  "RD-00: named model settings and independent cloud judge (Op r500)"). This run needed no code
  change.
- Database: a copy of the RD-02b database (round 500), which already holds the judge 1 answers.
  The original was not opened for writing.
- Command: `landscape support-check --scope <pack> --judge model2 --limit N --max-usd X --out
  <json>`, with `DM_CLOUD_MAX_TOKENS=4096`. It ran in three passes (`--limit 12`, `19`, `21`),
  because the first worst-case estimate for all 52 quotes (2.5568 USD) was over the 1.5 USD
  budget. Each pass skips quotes that already have an answer. Each pass's cap was kept within what
  was left of the 1.5 USD total.
- Prompt version `rd02-v1`; one call per grounded quote answers both questions.
- Rates are the configured `DM_MODEL_RATES` (2 / 10 USD per Mtok in/out for `MiniMax-M3.1-Flash`,
  0.5 / 2 for `deepseek-v4-flash`). These are conservative settings, not billed figures.

## Preflight

Before each pass, one tiny call per judge endpoint (`purpose='preflight'`). On the first try both
judges were named without a provider prefix, so they resolved to the gateway: MiniMax failed at
once and DeepSeek timed out at 120 s. Both were refused (exit 2) and made no judge calls. With the
`deepseek/` and `minimax/` provider prefixes, all three later preflight pairs passed.

## Cost

| Figure | USD |
| --- | --- |
| Estimate, all 52 quotes (worst case; refused, over the cap) | 2.5568 |
| Estimate, pass 1 / 2 / 3 (worst case, worst case, measured on 31 rows) | 0.5720 / 0.9616 / 0.8287 |
| Cap per pass (`--max-usd`) | 0.60 / 1.00 / 1.15 |
| Actual, pass 1 / 2 / 3 (`llm_call` rows of each run) | 0.0720 / 0.2289 / 0.1598 |
| Preflights (8 calls, 2 errors at 0) | 0.0017 |
| **All round 502 A2 calls** | **0.4625** |

52 MiniMax judge calls, all `ok`. The largest reply was 3690 output tokens, under the
4096-token cap, so no reply was cut and none was invalid JSON.

## Answers (52 grounded quotes)

| Judge | question | answers | yes | no | unsure |
| --- | --- | --- | --- | --- | --- |
| `deepseek-v4-flash` (RD-02b) | `supports_value` | 51 | 33 | 16 | 2 |
| `deepseek-v4-flash` (RD-02b) | `about_entity` | 51 | 39 | 12 | 0 |
| `MiniMax-M3.1-Flash` (this run) | `supports_value` | 52 | 37 | 15 | 0 |
| `MiniMax-M3.1-Flash` (this run) | `about_entity` | 52 | 46 | 6 | 0 |

The run line's `errors 3` counts items that were errors in the earlier runs too.

## Cell verdicts (25 evidenced cells)

| Judge | confirmed | refuted | unsure | unchecked |
| --- | --- | --- | --- | --- |
| `MiniMax-M3.1-Flash` (this run, judge 2) | 18 | 6 | 0 | 1 |
| `deepseek-v4-flash` (RD-02b, judge 1) | 16 | 7 | 1 | 1 |
| Cloud interim, same family as extractor (round 488) | 14 | 7 | 3 | 1 |
| Local verifier rerun (round 491) | 18 | 5 | 1 | 1 |

## Agreement between the two judges

Per cell (the 24 cells that have answers from both judges):

| judge 1 \ judge 2 | confirmed | refuted |
| --- | --- | --- |
| confirmed | 14 | 2 |
| refuted | 3 | 4 |
| unsure | 1 | 0 |

The judges agree on 18 of 24 cells (14 confirmed by both, 4 refuted by both). **14 cells now
meet the D-017 two-judge rule (confirmed by two independent non-extractor families)**. Whether each
of them is a `strong`/`red_flag` cell was not tallied here. 6 cells are split. 4 of the 7 cells
judge 1 refuted are also refuted by judge 2.

Per quote (the 51 quotes answered by both):

- `supports_value`: same answer on 40 of 51 (yes/yes 29, no/no 11). Judge 1 said no where
  judge 2 said yes 5 times, yes/no 4 times, and unsure/yes 2 times.
- `about_entity`: same answer on 45 of 51 (yes/yes 39, no/no 6). All 6 splits are judge 1 `no`
  against judge 2 `yes`. As RD-02b noted, DeepSeek doubts more often whether a quote is about the
  entity itself.

Compared with RD-02b, MiniMax confirms 2 more cells, refutes 1 fewer and leaves none unsure. It
also answered the one quote DeepSeek left unanswered. The refuted cell lists are in the run output,
kept outside the repo. No assessment was changed.

## Residuals

- The worst-case estimator refused the 52-quote run in a single pass, so it had to be split into
  passes. Only pass 3 was estimated from measured rows.
- Without a `provider/` prefix a named judge resolves to the gateway, where both models failed
  preflight. Run configs must use the prefix.
- Split cells (6) and the 1 unchecked cell have no tie-break. The D-017 rule only counts
  confirmations.
- Rates are configured settings. Provider invoices were not reconciled.
