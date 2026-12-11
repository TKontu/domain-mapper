# RECALL-665: third discovery channel (llm_recall) and a 3-channel recall estimate

Round 665/A1, item CAPMAP-582 (DS-03 + RC-01), base `7e881a4`. Follows `docs/runs/RC-636.md`.
Input: a copy of the round-660 store and pack in the gitignored `.agent-runs/665/a1/`; primary and
served stores, the scope checkout and the source copy were not touched. Aggregates only (D-003).
Every figure below is computed by the CLI from LLM-built (unverified) recall candidates plus the
existing list/search channels; nothing is expert-judged.

## 1. Baseline (before recall)

| Command | rc | Pooled line |
| --- | --- | --- |
| `landscape recall-estimate --key entity` (text, json) | 0, 0 | list/search n1 25 n2 18 m 2 N-hat 163.7 sd 71.1, observed 41, recall 0.251 |
| `landscape recall-estimate` (domain key) | 0 | list/search m 0, no estimate, observed 43 |

## 2. Recall calls

`landscape recall --scope <pack copy> --segment S --country FI --limit 30 --save`, one call per
segment (5 segments, labelled S1-S5 here; ids are private). `.env` was loaded into the process env only.

| Segment | Model | rc | Saved |
| --- | --- | --- | --- |
| S1 | cloud (Anthropic, `--cloud`) | 0 | 21 |
| S2-S5 | cloud (Anthropic, `--cloud`) | 1 each | 0 (answer truncated at DM_CLOUD_MAX_TOKENS 1024) |
| S2 | deepseek-v4-flash via the LLM gateway | 1 | 0 (gateway timeout 600 s, 0 tokens) |
| S2-S5 | deepseek-v4-flash, DeepSeek endpoint (gateway URL overridden in process env) | 0 each | 20, 21, 28, 30 |

Spend (`landscape cost-report --since <run start>`): 10 calls, 5 ok, 0.101 USD total
(Anthropic 0.0556, 1 ok 4 truncated; deepseek 0.0455 at 0.5/2 USD per Mtok). Cap 0.50 USD, not
reached; per-run cap DM_LLM_BUDGET_USD 0.10.

Deviation: `--cloud` routes only to the Anthropic backend (`DM_CLOUD_LLM_MODEL`), not to
deepseek, so the first pass ran on the configured Anthropic model. The rest used deepseek
through the local (OpenAI-compatible) path. Segment S1 comes from the Anthropic model.

`landscape resolve --apply`: rc 0, 95 domains / 120 candidates, created 79 entities, linked 120,
skipped 0. The channel stays `llm_recall` (unverified).

## 3. After recall: pooled stratum `<all> x <all>`

Entity key (`--key entity`, skipped 0), observed 121:

| Pair | n1 | n2 | m | N-hat | sd | pair recall |
| --- | --- | --- | --- | --- | --- | --- |
| list/llm_recall | 25 | 95 | 10 | 225.9 | 46.8 | 0.487 |
| list/search | 25 | 18 | 2 | 163.7 | 71.1 | 0.251 |
| llm_recall/search | 95 | 18 | 7 | 227.0 | 55.4 | 0.467 |

Observed / N-hat: 0.536, 0.739, 0.533 respectively.

Domain key (default), observed 122: list/llm_recall m 10, N-hat 225.9; list/search m 0, no
estimate; llm_recall/search m 6, N-hat 259.6, sd 70.5.

llm_recall entities: 95. In list 10, in search 7, in both 2. **New (in neither list nor search):
80.** These are candidate missing providers. 17 entities were recalled under more than one
segment.

## Residuals

- The 80 new entities are unverified LLM output. They are not screened for relevance or
  existence and must not enter the capability map until they are screened and verified.
- Chapman assumes independent channels. LLM recall likely favors well-known providers, as list
  and search do (positive dependence), so the ~226 N-hat is probably a lower bound.
- Per-segment strata (`<segment> x FI`) have only llm_recall: list hints `* x FI` and search
  hints none. Only the pooled stratum pairs.
- `--cloud` cannot route to a named provider. Deepseek recall needs the gateway URL overridden,
  and the gateway's deepseek route timed out during this run.
- The default DM_CLOUD_MAX_TOKENS 1024 is too small for `--limit 30` recall answers.
- No code changes.

## Next step

Screen and verify the 80 new llm_recall entities (existing screen/verify stages) on the copy.
Then re-estimate with only verified entities per channel, before any of them enter the map.
