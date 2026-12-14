# RETR-735: carrying the last quoted passage (offline check)

Round 735/A1, offline, no model calls, no network, no GPU. Measured on read-only copies of the
round-728 refresh stores (before and final SQLite copies, private scope pack, 353 pairs, 224
asked again in the refresh). Raw outputs stay in `.agent-runs/735/a1/`; only neutral aggregates
are recorded here. **No model was asked, so regained answers are not shown** — this run measures
only whether carried passages reach the prompt and which pairs `--carry-evidence` would re-ask.

## Evidence coverage on pairs asked again in the refresh

| Slice (asked again, old quote on a current page) | Pairs | Gated | Shown | Miss a carried text (off -> on) | Miss every carried text (off) | Old quotes missing (off -> on) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Quoted answer right before refresh | 58 | 1 | 57 | 37 -> 2 | 27 | 58 -> 11 (of 127) |
| Any earlier quoted answer | 74 | 7 | 67 | 47 -> 2 | 37 | 72 -> 11 (of 141) |
| Quoted answer before, silent now | 7 | 1 | 6 | 6 -> 1 | 6 | 12 -> 2 (of 12) |

- Every pair in all three slices had at least one old quote still on a current page (right before
  refresh: 29 carried 1 chunk, 29 carried 2; any earlier: 42 carried 1, 32 carried 2).
- With the flag off, recomputed evidence matched the stored evidence on all 67 shown pairs.
- With the flag on, 2 of the 57 shown pairs (1 of the 6 silent regressions) still miss one carried
  chunk because the gated items' chunks plus the carried chunks hit the 12,000-character prompt
  evidence limit. The remaining 11 missing old quotes (down from 58/72) are due to that character
  limit and the 2-chunk carry cap (`CARRIED_MAX = 2`).
- Adding carried chunks ahead of retrieval pushed out 43 retrieved chunks (54 across all 67 pairs)
  at the 12,000-character limit.
- The 1 silent regression closed by the inventory gate is out of scope and remains closed.

## Pairs `--carry-evidence` would re-ask on the final store

| Final store outcome (353 pairs total) | Count | Notes |
| --- | ---: | --- |
| Done off -> done on | 223 | Answered pairs are not re-asked |
| Done off -> owed on (re-asked) | 13 | All 13 asked in last refresh; 6 answered right before |
| Owed off -> owed on | 79 | Already owed without the flag |
| Deferred off -> deferred on | 4 | Stale brief |
| No brief or criterion removed | 34 | Skipped |

- None of the 13 re-asked pairs had been shown an old quote in another chunk during the silent run.
- All 6 shown pairs that went from a quoted answer before the refresh to silent now are re-asked.
- Runtime on the final store: slowest pair 0.53 s; full pass 118 s.
- Next step: a paid run with `--staged --carry-evidence` and judge confirmation is needed to show
  whether re-asked pairs regain answers before deciding whether the flag becomes the default.
