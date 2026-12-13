# SCOPE-715: candidate D with reasoning switched off (round 715 / A3)

Base 9786d09. Aggregates only (D-003). All verdicts cited are LLM-built, no expert. Candidate letters as in [SCOPE-713](SCOPE-713.md).
**Result: one judge. Stopped at the precondition: with the documented switch, the one minimal call reported 1 reasoning token, and the assignment asks for 0. No control and no link was judged, so candidate D
(kimi-k2.6) is neither qualified nor refuted. SCOPE-713 still does not pass under its own rule; its links count as checked by one judge.**

**Premises, both true:** the sha256 of controls, choice input and second sample equal the frozen ones of 714; D is configured and answers.

## The switch and the call
- Documented: `"thinking": {"type": "disabled"}` in the request (https://platform.kimi.ai/docs/api/models-overview, read 2026-12-13); the temperature is then fixed by the provider.
- Sent from a private script. The request copy shows the field; the answer was complete.

| Output tokens | of them reasoning | Reasoning text | Time | Cost, USD |
| ---: | ---: | --- | ---: | ---: |
| 4 | **1** | empty | 0.7 s | 0.00007 |

- **Reading:** the switch works in substance: 1 token and no text, against 600 to 1,200 output tokens a pair in SCOPE-714. The 1 may be a closing marker that the provider counts; that is a guess, not checked.
- **Why stopped all the same:** the condition in the assignment and in the rule stored with sha256 before the call was 0 tokens, with a stop otherwise. Loosening it after seeing the figure would be a change of the rule, which is not the executor's to make.

## For the planner: close, or allow this one token
1. **Close with one judge** (what the assignment says; in force unless changed): use the sentence below, no further candidate.
2. **Amend the precondition** before any control is judged, for example "no reasoning text and at most 5 reasoning tokens a call". Rule, scripts and scoring are ready and hashed; nothing about D's verdicts is known from
   this setting. Forecast from prompt sizes: 0.45 to 0.6 USD. D would be the seventh candidate on the same 125 controls, so a pass at the edge of a threshold would be weak evidence.

## The sentence that statements about these links must carry
> The links between accredited scope lines and columns were checked by one LLM judge only (1 of 834 not supported, 0.1%, 95% interval 0.0-0.7); no qualified second judge confirmed them, and no expert has read them.

Tracked places that need it (lines at the base; none edited here):

| File | Lines | Why |
| --- | --- | --- |
| `todo.md` | 167 | SCOPE-713 row: 833 of 834 supported |
| `todo.md` | 172, 173 | SCOPE-714 and SCOPE-715 rows: outcome of the second check |
| `todo.md` | 153 | SCOPE-707 row: 41 accredited cells rest on these links |
| `docs/runs/SCOPE-713.md` | 4-6, 53, 57 | result, accredited cells, recommendation |
| `docs/runs/SCOPE-714.md` | 28, 33 | first judge's result; option 3, now in force |
| `docs/runs/SCOPE-707.md` | 16 | the group of accredited columns |
| `core/review_site.py` | 579-581 | page text on how lines are linked to columns; product code, so a follow-up row |

`docs/decisions.md` 329-330 asks for links that pass the check. It is append-only, so the outcome belongs in a new entry.

## Limits
- One call is all the evidence on the switch; a 20-pair call was not tried. The provider's quickstart page lists the model as deprecated for new users (read the same day), so it may not stay available.

Cost: 0.00007 USD of 1.00, in the spend log. No product code changed.
