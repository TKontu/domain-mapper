# ASSESS-717: stored answers asked again where later pages bring evidence (round 719 / A2)

Base fa22d43. Aggregates only (D-003). Readings are by an LLM (the executor), not an expert.
**Result: 76 answers were given again on a copy of the store. 33 unanswered questions got an answer; 23 of these are right (70%, 95% interval 53-83%). No map cell changes: the map does not read these answers.**
**The money cap was broken: 1.016 USD of 1.00,** by an operating error of mine (see Cost).

## What is out of date
324 latest answers of 22 map providers (the 23rd has none). 15 belong to a question the pack no longer has; 309 were compared with what retrieval and packing select today.

| Main cause of new evidence | Pairs | Bears on the question | Asked | Gained | Lost |
| --- | ---: | ---: | ---: | ---: | ---: |
| Page fetched after the answer | 249 | 93 | 76 | 33 | 1 |
| Changed page text only | 12 | 0 | 0 | | |
| Corrected packing only | 4 | 0 | 0 | | |
| Only the ranking moved | 18 | not new | 0 | | |
| None | 26 | 0 | 0 | | |

4 of the 91 askable pairs also have changed page text.

- **Packing hardly matters now:** of the 36 pairs of PACK-717, 30 were compared; later pages push the added piece out again in 26, and none of the other 4 gains a search word.
- **Ranking:** rebuilt by keyword search, as stored; the store has no embeddings, so no local model was needed. On the pages of the answer's time it gives the stored order for 250 of 285 answers and the same pieces for 4 more. It does not for 31, 14 of them of one provider, and 24 store no order.
- **Rule, fixed before any paid answer** (sha256 `228eb0bc...`, 12:58 UTC): new text holds a search word of the question. 91 pairs could be asked; expected 0.86 USD, upper 1.66 without the judge. So questions with a map column went first and answering stopped at 0.74 USD.
- **Not asked: 14 pairs** for money (3 unanswered, 11 already answered), 1 failed on an unusable model reply, and 2 cannot be asked: that provider has pages now but no profile.

## Outcome
| | Pairs | Right |
| --- | ---: | ---: |
| Gained | 33 | 23 |
| Changed level | 0 | |
| Lost | 1 | 0 |
| Unchanged | 42 | not read |

- **6 of the 10 wrong ones have one cause:** questions that the pack reserves for providers with one kind of product were answered for providers without it. Later pages make the stored profile stale, and a stale profile switches off the check that keeps these questions closed. With a fresh profile all 6 would stay closed or be capped. Without them 23 of 27 are right.
- The other 4: level too high (1), a slogan taken as a claim (1), a group page that does not name the unit on the map (2).
- **The lost answer is an error of the new run:** its old quote still stands on a current page. The earlier answer stays.
- **Map questions first:** 7 of 9 gained answers right. Both claims of CERT-714 were found again.
- **Judge of another family (MiniMax-M3.1-Flash):** money for 26 of 67 quotes; 7 gave no usable verdict. It accepted 3 of the answers I read as wrong and refused one quote of an answer I read as right.

## The map
Rendered from the store before and the copy after, with the round 716 inputs: identical, file for file. Comparable 303 value or listed, 15 checked, 832 blank; whole 344, 134, 1,063. The map takes services from the item file and register results from the export. With a new export from each store all 1,541 cells are again the same; only details behind accreditation cells differ.
The answers show in `export`, `mosaic`, `compare` and the provider pages. There answered questions go from 58 to 81 of 324, and those that pass the publish gate from 35 to 41; 14 new ones wait for a judge, 2 for a second one.

## Use the new store
`store-new.sqlite` (sha256 `50a340be...`) is the raw run without the 10 wrong answers and the lost one, so that the earlier answer is the latest again. Against my rule I also put back 5 unchanged answers, because the new ones have no verdict and would have left the publish gate. Every row of the earlier store is still there, unchanged; 281 latest answers are the old ones, 60 are new. Register checks were run again.

```sh
A=/work/domain-mapper/.agent-runs/719/live/assess
export SITE=/work/domain-mapper/.agent-runs/715/live/grid/run-v2/statements.jsonl COLS=/work/domain-mapper/.agent-runs/716/live/page/columns-v2-checked.json
STORE=$A/store-new.sqlite bash $A/env.sh export --scope /work/domain-mapper/scopes/fa --format json --publish-gate --out $A/export-publish.jsonl
bash /work/domain-mapper/.agent-runs/716/live/grid/render.sh "$PWD" $A/map-new $A/store-new.sqlite
```

## Settings and cost
- The stored settings reproduce the input hash of 272 of 309 answers. The option that keeps group companies apart reproduces none, so it was used only for pairs that an earlier round had asked with it (2 of those asked now). Pairs were reopened on the copy; a rerun of a finished pair with changed packing was skipped in 7 of 7 trials.
- **Cost:** 0.743 answers, 0.192 judge, 0.081 by mistake. To repeat the one failed pair I started the script without its resume option, and it began again from the first pair; I stopped it after 7 pairs. Those answers are not used (same status in 7 of 7). One interrupted run wrote no ledger line; I added it by hand.

## Open
- Keep the reserved questions closed also when the profile is stale, or rebuild the profiles of the providers with later pages, before more questions are asked.
- 48 of 67 quotes without a verdict, the 15 pairs not answered, the provider without a profile.

Private, in `.agent-runs/719/live/assess/`: `pairs.csv`, `selection-rule.md`, `chosen.csv`, `outcomes.csv`, `reading.csv`, `INCIDENT.md`, the stores.
