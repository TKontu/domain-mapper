# ASSESS-719: a stale profile defers a reserved question; waiting answers partly completed (round 720 / A2)

Base 928ba8c. Aggregates only (D-003). Readings are by an LLM (the executor), not an expert.
**Result: a reserved question is no longer asked when the profile is stale. In the store copy, publishable answers go from 41 to 50 of 324; answered questions stay at 81.**
**The paid part is not complete: no profile was rebuilt, 9 of the 14 left-out pairs are not answered, and no second verdict was given.** Cost 0.262 USD of 0.30.

## The new rule
A question with `requires` whose offering is missing from a stale profile is now deferred. No model call, no answer row and no work unit; the earlier answer stays the latest. The run prints and counts `deferred: profile is stale, rebuild it with landscape understand` and exits 0. It is never stored as `not_in_inventory` (BO-10, BO-15).

- Unchanged: questions without `requires`, presence questions (they have no inventory gate), profiles of unknown staleness, and required offerings that the stale profile lists.
- After a rebuild the pair runs again (test; not seen live, because no rebuild succeeded).
- Offline replay: all 6 wrong answers that ASSESS-717 gave this cause are deferred.
- Seen live: 2 of the 14 left-out pairs were deferred, with no call and no new row.
- **A rebuild does not close these questions by itself.** With the default `--gate-ceiling`, a question closed by a fresh profile is still asked and its level is capped at the lowest positive one. The 6 wrong answers could come back at that level.

## Paid part
| Step | Wanted | Done | USD |
| --- | ---: | ---: | ---: |
| Rebuild stale profiles | 17 | 0 | 0.052 |
| First judge, answers | 13 | 12, and 1 with 2 of 3 quotes | 0.173 |
| Second judge, answers | 2 | 0 | under 0.001 |
| Left-out pairs | 14 | 5 asked, 2 deferred | 0.036 |

- **Profiles:** all 17 would cost about 1 USD. I tried only the two that defer a waiting pair. One failed: its checking step was cut at an output limit in my script, and 0.052 USD bought nothing. I did not repeat it, because it decides one pair. The tool refused the other, planned at 0.337 USD.
- **Judge** (MiniMax-M3.1-Flash; another family than the extractor): 25 of 26 quotes have a verdict, 1 was cut. The 14th waiting answer is of an excluded provider and was not sent. The second judge did not fit the money.
- **Pairs not reached:** 7 for money, 2 deferred. The pair that failed in ASSESS-717 was not repeated.

## Outcome
| | Pairs | Right |
| --- | ---: | ---: |
| Gained | 1 | 0 (95% interval 0-79%) |
| Changed level | 1 | 1, borderline |
| Unchanged | 3 | not read |

The gained answer rests on a group page that does not name the unit on the map; it is taken out.

| Of 324 | Before | After |
| --- | ---: | ---: |
| Answered | 81 | 81 |
| Publishable | 41 | 50 |
| Waiting for a first judge | 29 | 17 |
| Waiting for a second judge | 2 | 5 |

10 answers became publishable. One stopped: its level rose, and the new level needs two judges.

## The store
`.agent-runs/720/live/assess/store-new.sqlite`, sha256 `08d207d27452edbd7a52bab29ac6c956e4a58baf73df4d70afc95da26b1afb3b`. It is the ASSESS-717 store plus this run, without the gained answer and without one unchanged answer whose earlier version is judged and published. Every earlier row is still there, unchanged. Register checks were not run again: no accreditation answer changed. The map was not rendered.

## Open
- 17 stale profiles, 7 pairs not reached, 2 deferred pairs, 5 second verdicts, 1 quote.
- Whether the gate ceiling should apply to reserved questions.

Private, same folder: `plan.md` (written before the first paid call), `money.py` (start point written once, so a restart resumes), logs, `reading-720.csv`.
