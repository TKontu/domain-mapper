# RECRAWL-682: deeper re-crawl experiment, Step 0 estimate (round 682 / A6)

RECRAWL-681 (Op ruling 2026-12-11). Base 6455490 (worktree at main 2d7831e, records-only merges on
top). Aggregates only (D-003). **Outcome: the estimate is above the 6 USD per-run cap, so the run
stopped after Step 0.** No LLM call was made: the store copy has 3759 `llm_call` rows before and after.
Spend 0 USD.

## Setup (private, not tracked)

- Store and pack: copies of the PDFFILL-670 "after" `m1.sqlite` (sha256 checked against the source)
  and `pack/`, as CAPMAP-678 and SHAREDPDF-679 used, in `.agent-runs/682/a6/`. The source store,
  served stores, scopes and other worktrees were not written.
- Knob for depth: `crawl.max_pages` in the pack copy (currently 8). No code change is needed.
  Sitemap ranking already exists in `dossier-sources --live` (`core.dossier.rank_sitemap_urls`, priority-link
  terms first, robots respected, one request at a time per host).
- Step 0 used a private script (in the run dir) that calls the production `LiveWeb`, `sitemap_urls`
  and `rank_sitemap_urls`, with the child-sitemap limit raised from 5 to 200 so that totals are
  uncapped (one index level). Sitemaps only, no page bodies were fetched. No MinerU, no gq lease needed.
  Wall time 3 min (17:34 to 17:37 UTC).

## Step 0a: sitemap URLs and pages a 40-page crawl would fetch (22 in-scope providers)

| Measure | Sum | Min | Median | Max | Providers with 0 |
| --- | ---: | ---: | ---: | ---: | ---: |
| sitemap URLs, raw (uncapped requirement 2) | 38,671 | 0 | 170 | 26,137 | 4 |
| own-host, deduplicated, not deferred | 30,784 | 0 | 113.5 | 25,256 | 5 |
| of which match a priority-link term | 10,132 | 0 | 6.5 | 8,828 | 8 |
| pages now stored (latest snapshot with chunks) | 267 | 1 | 13 | 25 | 0 |
| sitemap URLs not yet stored | 30,631 | 0 | 109.5 | 25,246 | 6 |
| of which term matches | 10,100 | 0 | 3.5 | 8,825 | 9 |
| **new pages a 40-page ranked crawl would fetch** | **599** | 0 | 40 | 40 | 6 |

- 15 of 22 providers have at least 40 sitemap URLs; 14 would fill all 40 new slots. 6 have no
  usable sitemap: for them a sitemap-ranked crawl adds nothing, and only link discovery at a larger
  `max_pages` could add pages.
- The sitemap totals are very skewed: one provider holds about 80% of all URLs.
- A 40-page crawl about triples the stored pages per provider (267 to about 866).

## Step 0b: LLM cost of re-running facts, assessment and the capability map

Basis: `llm_call` history in the store copy (rates as recorded there: deepseek-v4-flash 0.5/2, MiniMax
2/10 USD per Mtok). Current in-scope assessed cells: 328 (22 providers).

| Stage | Basis in the store | Estimate at today's pages | With ~3x pages |
| --- | --- | ---: | ---: |
| facts: `dossier-extract` (extractor + judge, 22) | DOSSIER-571 actual 1.77; recorded upper bound 4.73 | 1.77 | 2.5 to 4.73 (input cap 100k binds) |
| taxonomy + families | PDFFILL-670: 0.099 + 0.012 | 0.11 | 0.11 |
| understand (+ verify), deepseek | 2026-12-07: 0.39 USD for 10 providers | 0.86 | 1.5 to 2.6 (scales with pages) |
| assess extract + criterion verify, deepseek | 2026-12-07: 1.345 USD for 153 cells | 2.88 | about 2.9 (retrieval top-k, about flat) |
| support checks (two judge families) | 2026-12-07: 4.35 USD | 4.35 | 4.35 or more |
| presence extract (sonnet) | 2026-12-07: 1.84 USD | 1.84 | 1.84 or more |
| **total, full pipeline** | | **11.9** | **13 to 16** |
| **total, without support checks and presence** | | **5.6** | **7 to 10** |

Even the narrowest re-run, without support checks and presence and at today's page counts, is
5.6 USD. With the deeper crawl it is 7 to 10 USD. **Every variant with the deeper crawl is above the
6 USD per-run cap.** As the assignment requires, the run was not split to fit under the cap.

## Observation for the operator (not acted on)

The capability-map columns depend on different inputs:

- services and sectors come from the dossier items (facts) and the taxonomy;
- company facts and accreditation come from the export's register checks and identifiers (CAPMAP-678).

So a deeper crawl cannot move accreditation fill: those cells come from the register, not from crawled
pages. Only services and sectors can gain. The assessment re-run costs about two thirds of the total
but does not feed the map columns. A facts-only variant (crawl, then dossier-sources, dossier-extract,
taxonomy and render, about 2.6 to 4.9 USD) would fit under the cap. Whether to run it, without the
assessment, is the operator's decision.

## Residuals

- No re-crawl, extraction or render was run, so there are no before/after fill figures and no
  `max_pages`/dossier-cap proposal (that needs the fill data).
- Uncapped means one sitemap-index level with up to 200 child sitemaps. Deeper nesting is not followed.
- The cost rows are scaled from history, not run with `--dry-run` estimates on the deeper bundles.
