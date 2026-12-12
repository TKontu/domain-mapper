# RECRAWL-691: facts-only re-run with short extractor calls (round 691 / A1)

RECRAWL-681 step (3), facts-only, using DX-690 `--pages-per-call 8`. Base b6e5536. Aggregates only
(D-003); every item, verdict and label is LLM-built. **Result: the run completed. Map fill went from
20.4% (253/1242) to 25.9% (298/1150). The gain cannot be credited to crawl depth: the dossiers held
almost as many pages before (692) as after (758), and splitting the extractor calls multiplied the
items on identical pages.** Spend 5.7235 USD (cap 6).

## Packet error: the earlier timeouts were a routing fault

The packet (and RECRAWL-689) named the extractor `deepseek-v4-flash`. A name without a provider
prefix goes to the local gateway (`core/model_routing.py`), which hangs; the planner saw the same
hang on a tiny request. It was not long generations. The planner corrected the packet during the run:
`DM_EXTRACTOR_MODEL=deepseek/deepseek-v4-flash`, `DM_JUDGE_MODEL=minimax/MiniMax-M3.1-Flash`, as in
PDFFILL-670. On the direct route 98 of 99 extractor calls answered, the slowest in 50 s, including a
38-page single call in 23 s. So the RECRAWL-689 options based on "long calls fail" no longer apply.

## Input (private, gitignored `.agent-runs/691/a1/`)

Copy of the r689a1 `m1.sqlite`, `pack/`, `bundles/` (22 entities, 758 pages) and `env.sh`; all sha256
matched. The source store's hash was unchanged after the run. Extractor family deepseek, judge
family minimax. No GPU work.

## Runs

| Step | Entities | llm_call rows (errors) | USD | Wall | Outcome |
| --- | ---: | ---: | ---: | ---: | --- |
| probe, gateway route | 1 | 1 (1) | 0 | 600 s | timeout on group 1; stopped |
| probe, direct, 8 pages per call | 1 | 16 (1) | 0.1530 | 2 min 54 s | 4 of 5 groups ok; group 4 `URLError`; 74 accepted |
| control, direct, all 38 pages in one call | 1 | 4 (0) | 0.0840 | 1 min 15 s | 21 accepted |
| main, 8 pages per call | 21 | 359 (18) | 5.0218 | 72 min 2 s | all 88 extractor calls ok; 1,476 accepted |
| retry of the probe entity | 1 | 18 (0) | 0.2479 | 4 min 9 s | all 5 groups ok; 87 accepted |
| taxonomy 1 | - | 1 (0) | 0.0894 | 2 min 10 s | rejected by the validator |
| taxonomy 2 | - | 1 (0) | 0.1273 | 3 min 24 s | rejected by the validator; used after a repair (below) |
| export, capability-map | - | 0 | 0 | under 1 min | rc 0 |

Direct probe calls: extractor 3.8, 15.0, 33.5 and 22.3 s ok, 4.0 s failed; 11 judge calls ok, 2 to 29 s.
`llm_call`: 3,765 rows / 39.9897 USD before, 4,165 rows / 45.7132 USD after (+400 rows, +5.7235 USD).
Dry-run estimates: 5.3620 USD for 22 entities, 5.0900 USD for the 21 of the main run.

- **Failed groups:** none in the merged set. It holds the main run for 21 entities and the retry for
  the probe entity, never two runs of one entity.
- **Judge failures:** 18 judge calls failed in the main run, over 10 entities (17 truncated at 4,000
  tokens, 1 invalid JSON). The built-in split retry recovered them: 0 grounded items left unjudged.
- **Pages dropped:** 5, all from one entity over the 100,000-token input cap.
- **Duplicates (same entity, kind and text):** 5 extra accepted rows in 4 entities, out of 1,563.
  Near-duplicates with other wording were not measured.

## Deviation: the taxonomy was repaired by hand

The validator rejects the whole answer if one reference is not allowed. Both answers put a few
business-model items under service labels. Answer 1 was not kept. Answer 2 was saved by a private
wrapper around the same command; 3 of its 972 service references were such items. Those 3 were
removed and the rest passed the unchanged validator. The removal changed no grid cell. A third paid call
was not made. `--max-tokens` was 150,000 then 100,000 (30k output was needed for 375 items before,
38k and 57k now for 1,563). No families call; it does not affect fill.

## Fill (23 providers, CAPMAP-678 flags with `--entity-names-db`)

CAPMAP-678 was re-rendered with this code and reproduced exactly.

| Grid | CAPMAP-678 | This run |
| --- | ---: | ---: |
| Overall | 54 col, 20.4% (253/1242) | 50 col, 25.9% (298/1150) |
| Services | 19 col, 18.8% (82/437) | 17 col, 28.1% (110/391) |
| Sectors | 28 col, 14.9% (96/644) | 26 col, 18.9% (113/598) |
| Company facts | 5 col, 45.2% (52/115) | 5 col, 45.2% (52/115) |
| Accreditation | 2 col, 50.0% (23/46) | 2 col, 50.0% (23/46) |

| Per provider (22 with a dossier) | Before | After |
| --- | ---: | ---: |
| Accepted items, total | 375 | 1,563 |
| Accepted items, min / median / max | 7 / 16 / 23 | 6 / 79 / 106 |
| Providers with a filled service cell | 21 | 21 |
| Providers with a filled sector cell | 21 | 19 |
| Providers with either | 22 | 21 |

Facts and accreditation come from the store export, not from dossier items, so they could not move.
Items grew 4.2 times but filled service and sector cells only 1.25 times (178 to 223).

## What caused the change

1. **Fewer columns (taxonomy re-run): about 1.6 points.** The old 253 cells over the new 1,150 would
   be 22.0%. The other 3.9 points are the 45 extra filled cells.
2. **Call splitting: large effect on items.** Same entity, same 38 pages: 21 accepted in one call,
   87 in 8-page calls (one entity, one run each). Another provider has the same 13 URLs before and
   after (11 with identical text): 22 to 41.
3. **Pages: small change, effect not isolated.** The baseline dossiers came from a live sitemap run
   with the same 40-page cap. They held 692 pages against 758 now (+66), with 385 URLs in both. The
   crawl deepened the store, but mostly swapped which pages reach the dossier.
   Of the accepted items, 58% (899 of 1,563) cite a URL that the baseline dossier also had. Keeping only those and
   the new labels gives 22.6% (249/1104). On the fixed new columns, the URLs new to the dossier
   account for 47 of the 223 service and sector cells. That is not a net page gain, because 307
   baseline pages are no longer read.
4. **Taxonomy noise.** The labels were rebuilt, so cells are not comparable one to one. In PDFFILL-670
   a new taxonomy alone gave most of 18 extra cells. The old taxonomy cannot label the new items.

So the split between pages, call splitting and labels is not identified by this run. The evidence
points to call splitting, not crawl depth, as the main source of the extra items.

## Proposal for the operator

- **`crawl.max_pages` and `--page-cap`: no new values proposed.** Fill moved 5.5 points, but this run does
  not show that pages caused it, and the 40-page cap was already in force in the baseline.
- **`--pages-per-call 8` is the setting worth testing next.** The missing control is the baseline
  bundles extracted with 8 pages per call, then one taxonomy over both item sets. Expect about the
  same cost as this run (5 to 6 USD). No default was changed.
- More items cost more: 5.27 USD for the 22 merged extractions, of which judge calls are most.

## Residuals

- One run per entity, so run-to-run variance is not measured.
- `capability-taxonomy` discards a paid answer over a single disallowed reference. With about 1,000
  service items this happened in 2 of 2 calls. Candidate follow-up: drop such references and report the count.
- Judge output limit of 4,000 tokens truncated 17 calls (part of 0.72 USD spent on failed judge calls).
- The render is private and not published. No assessment was run.
