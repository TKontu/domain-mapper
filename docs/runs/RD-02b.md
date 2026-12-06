# RD-02b run: support check with an independent named cloud judge (round 500)

**Judge: `deepseek-v4-flash` (family `deepseek`), named via `DM_JUDGE_MODEL`, on the DeepSeek
provider endpoint.** Its family differs from the extractor's (`claude`, from
`DM_EXTRACTOR_MODEL`), which `support-check --judge model` checks before any call. Answers are stored
with `decided_by='deepseek-v4-flash'` (not `cloud_interim`). All figures below are LLM-built; none
is expert judgment.

- Code: branch `task/r500-named-judges` (PR "RD-00: named model settings and independent cloud
  judge (Op r500)"). The live runs used the uncommitted working tree. The only change after them
  swapped an adapter import for a local Protocol (import-direction ratchet), with no behaviour change.
- Database: a copy of the round 488 RD-02 database (the original was not opened for writing).
- Command: `landscape support-check --scope <pack> --judge model --max-usd 1.5 --out <json>`,
  then the same with `DM_CLOUD_MAX_TOKENS=4096` and `--max-usd 1.4` for the quotes still pending
  (13 replies of the first pass were cut at 1024 output tokens; answered quotes are skipped).
- Prompt version `rd02-v1`; one call per grounded quote answers both questions.
- Rates are the configured `DM_MODEL_RATES` (0.5 / 2.0 USD per Mtok in/out for
  `deepseek-v4-flash`), set at or above list price so the cap stays conservative; costs below
  use those rates.

## Preflight

One tiny call per configured judge endpoint before each run (`purpose='preflight'`, logged to
`llm_call`). Results: DeepSeek endpoint OK; the gateway's `deepseek-v4-flash` timed out (refused,
exit 2, so it was not used); Kimi (`kimi-k2.6`) and MiniMax (`MiniMax-M3.1-Flash`) OK. Two
older Kimi/MiniMax model ids returned HTTP 404 and were refused. 16 preflight calls in total,
0.0016 USD.

## Cost

| Figure | USD |
| --- | --- |
| Estimate, pass 1 (52 calls, worst case, no measured profile) | 0.2132 |
| Estimate, pass 2 (13 calls, measured on pass 1) | 0.0433 |
| Hard cap (`--max-usd`; also the per-run adapter budget) | 1.5000 / 1.4000 |
| Actual, pass 1 (`llm_call` rows of the run) | 0.0837 |
| Actual, pass 2 | 0.0389 |
| Kimi judge 2 attempt (failed, below) | 0.5572 |
| **All round 500 A3 calls (preflights included)** | **0.6811** |

The CS-01 cumulative cap passed at build time each run; the cumulative ledger stands at about 74.5
of 120 USD after this lane.

## Answers, `deepseek-v4-flash` (52 grounded quotes of the current evidenced cells)

| Question | answers stored | yes | no | unsure |
| --- | --- | --- | --- | --- |
| `supports_value` | 51 | 33 | 16 | 2 |
| `about_entity` (presence) | 51 | 39 | 12 | 0 |

1 quote still has no answer (truncated again at 4096 tokens). The run line's `errors` also counts
3 items that were errors in the round 488 run too.

## Cell verdicts (25 evidenced cells)

| Judge | confirmed | refuted | unsure | unchecked |
| --- | --- | --- | --- | --- |
| `deepseek-v4-flash` (this run, independent) | 16 | 7 | 1 | 1 |
| Cloud interim, same family as extractor (round 488) | 14 | 7 | 3 | 1 |
| Local verifier rerun (round 491) | 18 | 5 | 1 | 1 |

Against the round 488 cloud interim judge: 2 more confirmed, the same number refuted, 2 fewer
unsure. On `supports_value` this judge said `no` 16 times (interim 20) and on `about_entity` 12
times (interim 2): it doubts more often that a quote is about the entity itself. The 7 refuted
cells are listed in the run output (kept outside the repo); no assessment was changed. Whether they
are the same 7 as round 488 was not checked.

## Judge 2 (Kimi) — attempted, not completed

`kimi-k2.6` passed preflight and the family checks (`kimi` differs from both `claude` and
`deepseek`). The run at a 1024-token output cap (estimate 0.9593 USD, cap 1.3) made 48 calls:
39 replies cut at the output cap (thinking model), 3 not valid JSON, 6 OK. The lane's time limit
stopped the process before its batch was committed, so **no Kimi answers are stored**. Its run row
was closed `failed` on the copy, and its 0.5572 USD (50 calls with its preflights) was added to the
CS-01 ledger by hand, since the stopped process never wrote its ledger line. A 4096-token cap was
refused before any call: its worst-case estimate (2.56 USD) was over the cap. MiniMax was not run.
So the D-017 two-judge rule for `strong`/`red_flag` cells stays unmet on this database.

## Residuals

- Second judge owed: Kimi needs a larger output cap or a non-thinking model id. MiniMax is untried
  (preflight OK).
- 1 quote is still unanswered by `deepseek-v4-flash`. Thinking-length replies make the 1024-token
  default too small for this model.
- The rates are configured settings, not billed figures. Provider invoices were not reconciled.
