# ASSESS-720: what the gate ceiling does to reserved questions, and 14 rebuilt profiles (round 721 / A5)

Base c95c55c. Aggregates only (D-003). Readings are by an LLM (the executor), not an expert.
**Result: after a rebuild the default ceiling asks every reserved question again that the profile has just closed. In the replay, all 6 wrong answers of ASSESS-717 come back at the lowest level; without the ceiling, none does.**
**14 of 18 stale profiles are rebuilt; no gate of a reserved question opened. Publishable answers go from 49 to 52 of 300, answered ones from 75 to 74.** Cost 1.038 USD of 1.20.

## Part 1: the gate ceiling (offline, 0 USD, written before any paid call)
A question with `requires` is reserved for providers with a certain offering. The pack has 8. For 4 of them, presence questions, the gate never closes, so the ceiling only touches the 4 graded ones.

| Pairs: 19 profiles x 8 questions | Before | All profiles fresh, same offerings | After part 2 |
| --- | ---: | ---: | ---: |
| Presence question, always open | 76 | 76 | 76 |
| Graded, open | 4 | 4 | 4 |
| Graded, deferred (stale profile) | 68 | 0 | 16 |
| Closed softly, offering not listed: asked, capped at the lowest level | 4 | 72 | 56 |
| Closed softly, offering listed but weak or only mentioned | 0 | 0 | 0 |
| Closed hard | 0 | 0 | 0 |

- **Stored answers at the capped level: 5.** No earlier round read them as right or wrong. The first judge confirms all 5; the second saw 3 and confirms 1; 3 are publishable. I read them now: 0 of 5 right. They quote ordinary customers, reports or measurements of providers without the kind of product asked about.
- **Replay of the 6 wrong answers** (`assess`, a fresh profile with the same offerings, the stored answer as the model's reply): with the ceiling 6 of 6 asked and stored at the lowest positive level; without it 0 asked, 6 silent as `not_in_inventory`.
- **Certain from code:** the question is asked, the level cannot pass the lowest positive one, and one judge is enough to publish it. **Depends on the model:** whether the new profile lists the offering, whether the answer comes back, and what the judge says.

### Options for the operator (no default is changed here)
| Option | Graded pairs asked, all profiles fresh | Standing capped answers (right) | The 6 wrong ones |
| --- | ---: | ---: | --- |
| A. Keep the ceiling | 76, of them 72 capped | 5 (0) | can come back |
| B. Only where the offering is listed but weak | 4, none capped today | 0 | stay closed |
| C. Off for reserved questions | 4 | 0 | stay closed |

**Recommended: B.** B and C give the same result on this data. B keeps a second look where the profile found a trace of the offering; that case does not occur here, so its value is untested. The price of B and C: an offering that the profile missed is no longer found by asking. No right answer of that kind is in the store. The gain measured for the ceiling in CV-10 (misses from 0.297 to about 0.2 on 37 LLM-built labels) is older than the presence questions, which no longer need it.
**How:** inside the rule, not by making `--no-gate-ceiling` the default. The flag is in the input hash of every question, so switching it reopens all pairs. Standing capped answers stay until their pair is run again.

## Part 2: paid part, on a copy of the r720 store
| Step | Wanted | Done | USD |
| --- | ---: | ---: | ---: |
| Stale profiles | 18 | 14 | 0.818 |
| First judge, missing quote | 1 | 1 | 0.007 |
| Waiting pairs | 9 | 7 asked, 1 closed by its fresh profile, 1 still deferred | 0.062 |
| Second verdicts, answers | 5 | 4 | 0.151 |

- **18 profiles were stale, not 17;** the number in ASSESS-719 and todo.md is a miscount. The other 4 did not fit the money.
- **No answer was cut.** With both output limits at 16,384 the longest used 15,840 tokens, close to the limit; the old 4,000 would have cut 22 of the 28 calls.
- **Offerings, new profile against old:** 13 same, 27 changed in relation or confidence, 19 gained, 2 lost. The old profiles come partly from another model, so not all of this is new evidence.
- **Gates of the reserved graded questions: 0 of 56 flipped.** 52 stay closed, 4 stay open.
- One pair was run with `--no-gate-ceiling`, a setting of this run on a copy, not a new default.

| Pairs run to an answer row: 8 | Pairs | Right |
| --- | ---: | ---: |
| Gained | 0 | no share, no interval |
| Lost | 2 | 1 |
| Unchanged | 6 | not read |

- The right loss is the pair closed by its fresh profile; its old answer was publishable and wrong. The other loss is an error of the new run: the old quote still stands on a current page. It is taken out.
- 4 unchanged answers are also taken out, because the earlier ones have verdicts and the new ones have none.
- **The population is 300, not 324:** SITE-719 removed the answers read from barred sites, so ASSESS-719's 81 and 50 read 75 and 49 today. 4 answers became publishable, 1 was closed.

## The store
`.agent-runs/721/live/assess/store-new.sqlite`, sha256 `97de8255fab399d50c6248db3380f26afe9641ee360e7d0455393832a736462d`. Every earlier answer, quote and verdict is still there, unchanged. The map was not rendered. **Until the operator decides, run reserved questions on it with `--no-gate-ceiling`: 56 pairs would be asked under the default.**

## Open
- The ceiling was ruled on after this run: option B (docs/decisions.md, PR #1394), to be built by ASSESS-721.
- 4 stale profiles; 1 deferred pair; 1 second verdict; the 4 capped answers that still stand, 2 of them publishable.

Private, same folder: `part1.py`, `replay.py`, `flips.py`, `rebuild.py`, `pairs.py`, `money.py`, `reading-721.csv`, logs.
