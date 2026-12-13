# ASSESS-721: a reserved question is closed where the profile does not list the offering (round 722 / A2)

Base 4746c04. Aggregates only (D-003). Readings are by an LLM (the executor), not an expert.
**Result: with the default flags none of the 6 wrong answers of ASSESS-717 is asked again. Of 324 pairs, 78 are answered (79 before) and 55 publishable (53 before).**
3 of the 4 standing capped answers are retired; the fourth waits for its profile and is still published. 4 of 6 stale profiles are rebuilt. Cost 0.451 USD of 0.60.

## Part 1: the rule (0 USD, committed before any paid call)
- `gate_ceiling` gives `not_in_inventory` no ceiling: the question abstains with that reason, without a call. An offering that is listed but weak or only mentioned keeps its cap. Presence questions and the deferred state of a stale profile are as before.
- **Reopened by their own hash.** A closed pair carries its own version in the input hash (`as721-closed-v1`), so a finished capped answer no longer counts as done. No pair had to be reopened by hand. The old answer stays in the store as history.
- **Nothing else reopens.** Hashes of all 357 profile x question pairs of the real store, against the base, single and batch: 56 changed, exactly the closed ones; 301 the same. With `--no-gate-ceiling` all 357 are the same. Fixed values of the base are in `tests/test_assess_gate_closed.py`.
- Replay of the 6 wrong answers (fresh profile, same offerings, default flags): 0 asked, 6 silent as `not_in_inventory`.

## Part 2: paid part, on a copy of the restored store
| Step | Wanted | Done | USD |
| --- | ---: | ---: | ---: |
| Standing capped answers retired | 4 | 3, no call | 0 |
| Stale profiles (4 left over, 2 of restored providers) | 6 | 4 | 0.240 |
| Second verdict | 1 | 1 | 0.107 |
| Pairs whose newer answers were lost | 3 | 3 | 0.050 |
| First verdicts on the 2 gained answers | 2 | 2 | 0.054 |
| Deferred pair | 1 | 0 | 0 |

- **The standing capped answers number 4** in the restored store; the fifth of ASSESS-720 was closed in that run.
- **2 profiles do not fit.** The tool refuses a run whose worst case (0.37 USD) is above what is left to the stop of 0.55. They came last because the order was cheapest first. One of them decides the deferred pair, which is also the fourth capped answer.
- No profile answer was cut: the longest used 10,845 of 16,384 tokens. One second-judge call was cut at 4,096 (0.043 USD, counted above) and repeated with 8,192.
- The first verdicts were not in the order list. Without them the gained answers could not be published.
- Reserved graded questions: 16 pairs go from deferred to closed, none opened. Their earlier answers are untouched; a later run closes them without a call.

| Changes on the same 324 pairs | Pairs | Right |
| --- | ---: | ---: |
| Gained | 2 | 2 of 2; 95% interval (Wilson) 0.34 to 1.00 |
| Retired by the new rule | 3 | the retired answers were read as wrong in ASSESS-720 |
| Asked, unchanged | 1 | not read |

- Publishable: 2 gained and 1 by its second verdict, minus 1 retired. The other 2 retired answers were already withheld.
- Two readings say little about the share of right answers. No gained answer was read as wrong, so none was taken out.

## The store
`.agent-runs/722/live/assess/store-new.sqlite`, sha256 `b45a3d50f1d0a41c966cefde7df3eba60a03035e35c1e891cf2f9438fb4a98d4`. Every row of the restored store is in it unchanged. The map was not rendered. Reserved questions can run on it with the default flags.

## Open
- 2 stale profiles; with one of them the deferred pair and the last capped answer, which is publishable and was read as wrong. About 0.15 USD expected, but the tool asks for 0.37 free per profile.

Private, same folder: `plan.md`, `hashes.py`, `replay.py`, `rebuild.py`, `judge.py`, `pairs.py`, `gates.py`, `money.py`, `reading-722.csv`, logs.
