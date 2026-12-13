# SCOPE-715: candidate D with reasoning switched off (round 715 / A3, reissued as A6)

Base 9786d09. Aggregates only (D-003). All verdicts are LLM-built, no expert. Candidate letters as in [SCOPE-713](SCOPE-713.md).
**Result: candidate D (kimi-k2.6, reasoning off) does not qualify; it misses every threshold on the 125 controls. The sample of 300 links was not judged. The matter is closed with one judge: SCOPE-713
does not pass under its own rule, and by the standing decision (planner, round 714) its links count as checked by one judge. No further candidate or setting is tried.**

**Premises, both true:** the sha256 of controls, choice input and second sample equal the frozen ones of 714; D is configured and answers.

## The switch, and an amended precondition
- Documented: `"thinking": {"type": "disabled"}` in the request (https://platform.kimi.ai/docs/api/models-overview, read 2026-12-13). Sent from a private script.
- A3 had to see exactly 0 reasoning tokens. Its one minimal call reported 1, with no reasoning text, so it stopped.
- The planner amended this on 2026-12-13 (received 08:04 UTC), before any control or link was judged in this setting: no reasoning text and at most 5 reasoning tokens a call. Reason: the condition was only meant to keep the cost of reasoning out.
  Nothing else was loosened. The amended rule was stored with sha256 before the first control, beside the first one.
- All 22 calls met it: 1 reasoning token each, no reasoning text. All 21 control calls gave a valid answer at the first try, none in a code fence, at most 5.1 s.
- Settings: 20 pairs a call and time-out 240 s as in 713; output limit 2,000. Question, controls, thresholds and combination rule unchanged. Forecast after the 2-call probe: 0.41 USD for everything (cap 1.00).

## Controls (three passes, both of passes 1 and 2 yes; majority of three gave no reason to change)
| | Not circular | All | Limit |
| --- | ---: | ---: | --- |
| Known-wrong accepted | 3 / 58 (5.2%) | 4 / 70 (5.7%) | 5%: missed |
| Known-right refused | 2 / 35 (5.7%) | 4 / 55 (7.3%) | 5%: missed |
| Three passes unanimous | 79 / 93 (84.9%) | 99 / 125 (79.2%) | 95%: missed |

- The error counts are one or two over the limit; the unanimity is far below it. Majority of three refuses fewer right ones (1 of 55) but accepts more wrong ones (9 of 70), so it does not qualify either.
- This was the seventh candidate on the same controls. Repeated tries make a lucky pass likelier, so a narrow pass would have been weak evidence; there was none. Like candidate B, the other model without reasoning, D is unsteady between passes.
- This says nothing new about the links: the first judge's result stands, 1 of 834 not supported.

## The sentence that statements about these links must carry
> The links between accredited scope lines and columns were checked by one LLM judge only (1 of 834 not supported, 0.1%, 95% interval 0.0-0.7); no qualified second judge confirmed them, and no expert has read them.

Tracked places that need it (lines at the base; none edited here):
- `todo.md`: 153 (41 accredited cells rest on these links), 167 (833 of 834 supported), 172 and 173 (outcome of the second check).
- `docs/runs/SCOPE-713.md`: 4-6 (result), 53 (accredited cells), 57 (recommendation). `docs/runs/SCOPE-714.md`: 28 and 33 (option 3, now in force). `docs/runs/SCOPE-707.md`: 16 (accredited columns).
- `core/review_site.py`: 579-581, the page text on how lines are linked to columns; product code, so a follow-up row.
- `docs/decisions.md` 329-330 asks for links that pass the check; it is append-only, so the outcome belongs in a new entry.

Cost: 0.1175 USD of 1.00 (minimal call 0.0001, probe 0.0114, controls 0.1060), all in the spend log, at the project's configured rates. No product code changed.
