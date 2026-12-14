# ASSESS-725: the judge is shown the definition of the service (round 726 / A3)

Base 604bfba. Aggregates only (D-003). Readings are by an LLM (the executor), not an expert.
**Result: PASS against the rule fixed before the first call. The definition is adopted in the judge's prompt.**
**This is no independent test: the proposal was written from the same 14 answers.**

## Trial
14 published answers that round 725 had read strictly, 39 quotes, same judge model as their stored verdicts. 13 answers (35 quotes) belong to questions with `requires` and were asked again; 1 has none, its prompt does not change and it counts as unchanged.

| Confirmed by the judge | Before | After |
| --- | ---: | ---: |
| right (7) | 7 | 7 |
| unclear (6) | 6 | 2 |
| wrong (1) | 1 | 1 |

| Rule | Needed | Seen |
| --- | --- | --- |
| right answers that lose their confirmation | 0 | 0 |
| of the 4 answers expected to be withheld, no longer confirmed | at least 3 | 4 |

- The 4 are now `unsure` on every quote. The 2 unclear ones that stay are those the proposal expected to fit the definition.
- **The wrong answer is still confirmed.** Its fault is whose service it is, not what the service is; only the unit rule (ASSESS-724) withholds it.
- **Technical:** the run stopped once because a connection probe to the judge failed before any quote of that answer was sent; it was resumed. No quote of the trial was asked twice.

## Effect on the same 324 pairs
The other 6 published answers of questions with `requires` (15 quotes) were judged too. All 6 stay confirmed; they were not read. One reply was cut off at the length limit and asked once more.

| Export with `--publish-gate` | Before | After |
| --- | ---: | ---: |
| with `--unit-rows`: published | 64 | 60 |
| without it: published | 68 | 64 |

- Publication changes for the 4 answers above and no other. I read all 4 against quote and page: each lacks a part of the definition (damage or failure in 3, a written opinion on a failure in 1), so withholding is right.
- 3 answers that were withheld before (1 refuted, 2 with judges that disagree) are withheld as `unchecked` now, because their verdicts are old.
- **Cost:** 0.31 USD trial (stop 0.42), 0.19 USD for the rest (cap 0.30), 0.50 USD in all.

## The change
- **Prompt:** for a criterion with `requires`, the definition and exclusions of each required offering, and: yes only with every part, `unsure` when a part is missing or only implied. Other criteria keep their prompt byte for byte, their version and their verdicts.
- **Old and new verdicts:** two new prompt versions (capped and uncapped). The database does not know which criteria have `requires`, so the readers get the ids from the pack (`defined_criteria`) and read such an answer at the new version only. With only old verdicts it is `unchecked`.
- **Readers with the ids:** `export`, `support-check`, `support-review`. `entity-merge` does not load the pack: it reads the new verdicts of an answer when there are any, else the old ones, never both.

## Open
- **Judge again when deploying:** with this code and a store without new verdicts, all 18 answers are withheld (64 published become 46) until `support-check` has run on them.
- `entity-merge` still ranks an answer with only old verdicts by them. It needs the ids passed in (`core/entity_merge.py`, outside this assignment).
- The 2 answers with disagreeing judges need both judges again; one judge alone could publish them.
- The version does not follow the pack: if a definition is reworded, stored verdicts stay valid, as with the question's wording today.

Private: `.agent-runs/726/live/judge/` (`plan.md`, `frozen.sha256`, `score.out`, `exp/`, `store-new.sqlite`).
