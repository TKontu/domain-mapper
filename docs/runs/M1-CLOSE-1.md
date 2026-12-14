# M1-CLOSE-1: the refresh after the crawl, prepared, rehearsed and run

## Result of the paid run (round 730, 2026-12-14)
Lane refresh728 ended with exit code 0 after 2 h 10 min. **5.1035 of 5.80 USD**: profiles 1.26, answers 1.30, limited search 0.94, judge 1.61. Figures are LLM-built, no expert.

| | Before | After |
| --- | ---: | ---: |
| Comparable map, cells filled of 1,150 | 320 (27.8%) | 321 (27.9%) |
| Whole map, cells filled of 1,541 | 480 (31.1%) | 481 (31.2%) |
| 'Not disclosed' (never counted as filled) | 12 | 0 |
| Publishable answers of the same 324 pairs | 60 | 61 |

- **Cells:** none lost, 1 new, 7 show another quote of the same provider. The 12 'not disclosed' went blank or got a value, as foreseen for the limited search.
- **A fault was found and repaired, 0 USD.** The first final map lacked 8 cells and the whole price column. The search runs one provider at a time, and each run rewrote the statements file with its own provider only, so 16 of 17 were missing. All paid results were in the outcomes file; the map was rebuilt from it. The rehearsal did not show this. Engine follow-up: SITE-730.
- **Three new cells were left blank by reading:** their quotes are true, but they are not the mapped unit's service (room hire and tuition; training of the wider group in another country).
- **Answers:** 11 gained, 10 lost. Of the lost, 5 wait for a judge whose call failed twice, and 5 turned silent in the new reading. At least one of those facts is still on the provider's pages, so silence here is a miss, not proof (ANSWER-730).
- **Still old:** the profile and 17 answers of one provider (its profile failed three times), and the items behind services and sectors of 17 providers, which this run never renews.

The rest of this note is the state before the run.

Round 728 / A3, base 8c99a6c1. 0 USD: no paid call, no local model, no page fetch. Aggregates only (D-003). The answers are LLM-built, no expert.

**Result: one restartable private script takes the finished crawl store to the refreshed map under a hard stop of 5.80 USD. It ran from start to end against a local fake. Not run for real. The cap does not reach everything: the planner chooses what the price and time search may take (below).**

## Steps
1. Refuses unless the crawl lane ended with exit code 0 and its citation check passed; then copies the store. It refused while the lane ran; it accepts the ended lane (1,728 citations, 0 lost).
2. Brings over judge answers the crawl store lacks, matched by provider, question, value, quote, context, chunk text, judge model and prompt version: 50 quotes on 19 answers (100 rows). Two quotes (4 rows) are left out and listed: an older prompt version that nothing reads.
3. Profiles, then answers with a changed input, price and time search, answer judge. Items and labels are only priced, not run: the script has no paid path for them.
4. Export with the publish gate and unit rows, draft map, then it **stops**: every 'not disclosed' cell made by this run must be read first. `final` renders without a model.
5. Before and after by one script, with the reason for each lost cell and answer, and a list of what is still old.

The packet's order is kept, but the search may not touch the money the judge is expected to need (`JUDGE_RESERVE=0` turns that off).

## Expected cost on the final crawl store, USD
| Step | Amount | Expected | Upper |
| --- | --- | ---: | ---: |
| Profiles | 16 stale of 21 | 0.91 | 4.98 |
| Answers | 241 asked again, about 200 with a call | 1.90 | 7.47 |
| Answer judge | 61 answers, 138 quotes, if the new answers look like the old | 2.15 | 9.5 |
| Search, all text | 17 providers, 766 paid and 1,491 local calls | 2.81 (the code says 5.11) | 287 |
| Search, limited | 103 paid calls, none local | 0.39 to 0.70 | 21 |
| Map items, without labels | 17 providers | 4.69 | 16.35 |

2.81 and 0.39 are the code's figure times 0.55, the share that earlier searches paid. The crawl's own dry run has 0.85, 2.05 and 0.56 for the first three; its judge figure counts 68 quotes.

## What the planner decides
- **Strict order loses answers.** 48 of the 60 publishable answers are asked again, and a new answer is withheld until it is judged. After profiles and answers about 2.84 is left; a full search would take about 2.2 of it (16 of 17 providers) and leave 0.7, while judging those 48 again costs about 1.75. So roughly 19 of them could be judged and publishable answers could fall to about 30. With the reserve the judge comes first in effect, all needed answers can be judged, and about 10 of 17 providers get the full search.
- **Limited search** (`SEARCH_MODE=limited`): only passages with a time or an amount; all 45 statements accepted so far hold one. Everything up to the judge then costs about 5.35 to 5.66 of the 5.65 usable, so it just fits. It gives no 'not disclosed'; all 12 such cells are at changed providers and would go blank (they are not counted as filled). Limiting the full search to new text saves little (4.52 instead of 5.11 by the code).
- **The map will hardly fill up.** Only the search can change map cells here; services and sectors come from the items, which the cap does not reach.

## The cap
- Before each command the script reads what was logged (store and ledger, the higher) and gives the rest, less 0.15, to the command as its own limit. The high upper figures do not matter for this: no call starts once the limit is reached.
- A call's price is known only afterwards. The search makes three calls at a time (0.11 at full length); the dearest judge call so far was 0.11. Hence the 0.15.
- Each killed command counts 0.12 for calls that may have been paid but not logged. A call that times out and is billed anyway is not seen.

## Rehearsal
| Run | Result |
| --- | --- |
| Start to end, full search | 5.27 of 5.80 fake USD; 15 of 17 providers searched |
| Same, killed in profiles, answers, search and judge | Finished; 4 requests sent twice, those under way at a kill (1 paid, 3 local); same answers and verdicts |
| Cap 1.30 | Stopped at 1.08; 28 of 241 answers renewed, the rest listed as old; store consistent |
| Limited search | 3.97 fake USD, all 17 providers |
| Same, killed in the search | Finished; 1 request sent twice; same statements |
| Reading | No final map while a cell is unread; `final` sent 0 requests |

- No command went over its own limit. The "before" side gives the round 726 figures: 320 of 1,150 cells on the comparable map, 480 of 1,541 on the whole map, 60 publishable answers.
- The rehearsal found and fixed three faults: a database lock under load, a search that could not be resumed, and a journal left by a kill in the middle of a write. The last fix came after the full-search runs; the limited run killed in the search has it.
- Map and answer figures after a rehearsal mean nothing: the fake invents them.
- Not rehearsed: the real endpoints, and the GPU lease with its probe call (full search only; plan 2 to 4 hours of GPU 0).

## Start, check, resume
The script and its private README are in `.agent-runs/728/live/refresh/` of the main checkout.

```
bash /work/domain-mapper/.agent-runs/728/live/refresh/refresh.sh check
python3 scripts/lanes.py start refresh728 --cwd /home/dev/wt/domain-mapper-r728a3 --cmd /work/domain-mapper/.agent-runs/728/live/refresh/refresh.sh
bash /work/domain-mapper/.agent-runs/728/live/refresh/refresh.sh status
```

For the limited search use `refresh-limited.sh` in all three. Resume: the same start command. Exit 0 is `DONE` or `WAITING FOR READING`, 2 is `REFUSED` or `FAILED`. Keep the worktree until the lane has ended.
