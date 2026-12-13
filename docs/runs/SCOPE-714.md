# SCOPE-714: second judge for the links between accredited scope lines and columns (round 714 / A3)

> Note of round 715: the links between accredited scope lines and columns were checked by one LLM judge only (1 of 834 not supported, 0.1%, 95% interval 0.0-0.7); no qualified second judge confirmed them, and no expert has read them ([SCOPE-715](SCOPE-715.md)).

Base c6393ee. Aggregates only (D-003). Every verdict is LLM-built, no expert. Candidate letters as in [SCOPE-713](SCOPE-713.md).
**Result: no qualified second judge, stopped on cost after the probe. Candidate D (kimi-k2.6, default reasoning) can answer with smaller batches and a higher limit, but controls plus sample
would cost about 20 USD by the forecast rule set beforehand, and about 10 USD if every answer were usable (limit 4.00). The 125 controls and the 300 links were not run, so D is neither qualified nor
refuted. None of the configured models qualifies within the limits set. SCOPE-713 still does not pass under its own rule: its third condition stays unchecked.**

**Premises, both true:** the sha256 of controls, choice input and second sample equal the frozen ones; D is configured and answered a minimal call.

## Why D gave no answer in round 713
Four calls of 20 pairs, limit 8,000 output tokens. Three were cut at the limit, with 7,999 tokens spent on reasoning. One ended by itself at 7,138 tokens (6,970 reasoning) and was not valid JSON; its text was not
stored. No call timed out (116 to 178 s of 240 s).

## Rule and probe
Batch size, limit, passes, combination, "no answer" and stop rules were stored with sha256 before the first paid call. Changed from 713: 10 pairs a call (20), limit 16,000 (8,000), and the time-out, 600 s (240 s), because
longer answers need it. Question, controls, thresholds and link limits are unchanged.

| Probe call (10 controls each) | Output tokens, of them reasoning | Time | Cost, USD | Answer |
| --- | ---: | ---: | ---: | --- |
| 1 | 6,020, 5,927 | 168 s | 0.0631 | complete, but inside a Markdown code fence, so the adapter refused it: no answer under the rule |
| 2 | 12,108, 12,036 | 329 s | 0.1240 | valid |

- Halving the batch did not halve the reasoning: 600 and 1,200 output tokens a pair here, against 360 to over 400 in 713.
- Forecast for 375 control and 716 sample verdicts (two passes), with what was spent: 20.41 USD by the rule (cost of both calls over the 10 pairs answered); 10.21 if both answers count; 7.01 if every call were as cheap as call 1. All are over 4.00.
- Read by hand afterwards, both answers together make 1 error on 20 controls in one pass. That is far too few to say anything about qualification.

## Decision for the operator
The first judge's result stands (1 of 834 links not supported, 0.1%, 0.0-0.7). Open is only whether a second family must confirm it.

1. **D with reasoning switched off**, 20 pairs a call, same controls and thresholds. Estimate 0.4 USD for controls and sample, from prompt sizes here and four such calls of an earlier round that all answered. Not tried: the assignment allowed only
   batch size and limit to change. It counts as a seventh candidate on the same controls, so a lucky pass is a little likelier, and candidate B (another model without reasoning) failed them.
2. **D as it is, with a higher cap:** about 10 to 20 USD and, at the speed seen, 5 hours or more of calls one after another; it may still fail the controls.
3. **Accept the first check with this gap named:** 0 USD. The links then count as checked by one judge, not two, and every statement about them has to say so.
4. **Leave the item open** until another model family is configured.

**Recommendation:** option 1 once, with its rule and a cap of 1 USD fixed beforehand; if it does not qualify, option 3 and no further candidates.

## Limits and residual
- Two calls are a small basis for a forecast; the lowest of the three figures is still 1.75 times the limit.
- Costs use the project's configured rates (2 and 10 USD per million tokens in and out), not checked against the provider's current price list.
- Adapter: a correct JSON answer inside a code fence is refused and lost although paid for (`_parse_structured`, `adapters/llm.py`). It may also explain the unreadable answer of 713, which cannot be shown. No code changed here.

Cost: 0.1886 USD of 4.00 (minimal call 0.0016, probe 0.1871), all in the spend log.
