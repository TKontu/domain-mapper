# RECRAWL-685: deeper re-crawl of the M1 store copy, steps (1) and (2) crawl only (round 685 / A1)

RECRAWL-681 (Op ruling 2026-12-11). Base 6829475. Aggregates only (D-003). Crawl only: **no LLM
call** (`llm_call` rows 3759 before and 3759 after). Spend 0 USD.

## Setup (private, not tracked)

- Store and pack: copies of the PDFFILL-670 "after" `m1.sqlite` (sha256 checked against the source
  before the run) and `pack/`, in `.agent-runs/685/a1/`. Only the copy's `crawl.max_pages` changed,
  from 8 to 40. The source store, served stores, scopes and other worktrees were not written.
- Command: `landscape crawl --scope <pack copy>` (the crawl path PDFFILL-670 used), run as
  `gq run -c mineru -e 90m` (lease granted at once, released on exit). PDFs were parsed by the
  shared MinerU URL from `.env`. Fetching used the existing policy: robots respected and the
  existing per-host politeness, with no code change.
- Bound to the 22 in-scope providers: the crawl CLI also visits borderline and unscreened entities
  (SO-11), and it has no entity filter. So the 5 such entities were set to `out_of_scope` in the copy
  for the run and restored afterwards (status counts checked equal to before). 22 crawl units ran,
  all `done`.

## Results (22 in-scope providers, distinct stored URLs per provider)

| Measure | Sum | Min | Median | Max |
| --- | ---: | ---: | ---: | ---: |
| pages before | 275 | 1 | 13 | 28 |
| pages after | 878 | 5 | 43.5 | 56 |
| gain | 603 | 0 | 31.5 | 40 |

- Providers with 0 gain: 2. Providers with at least 40 stored pages after: 16.
- Pages written: 822 snapshots (749 HTML, 73 PDF), including re-fetches of pages already stored.
  Store snapshots went from 781 to 1603.
- PDFs: 73 parsed by MinerU (all with chunks), 0 deferred. 5 documents skipped as `too_large`.
  Distinct PDF URLs went from 54 to 127.
- Fetch errors: 69 URLs skipped (59 HTTP 404, 10 HTTP 403). The crawl's stderr was empty and its rc 0.
- Robots refusals: none logged. The crawl does not report robots exclusions on a separate line, so
  this is "none reported", not a measured zero.
- Wall time: 59 min 18 s (18:00:13 to 18:59:31 UTC).
- `llm_call` rows: 3759 before, 3759 after.

## Deviation from the premises

- Premise (2) holds, but not on this path. `rank_sitemap_urls` is used only by
  `dossier-sources --live`, which writes bundles to disk, not to the store. `landscape crawl` fills
  `max_pages` by link discovery, with `priority_links` matches ranked first (SO-05). So the new pages
  are priority-ranked discovered links, not sitemap-ranked. The gain (603) is close to the
  RECRAWL-682 Step 0 prediction (599), but the page sets differ. Whether the facts step should also
  run `dossier-sources --live` is the operator's choice.
- Step (2), the uncapped sitemap totals, is already recorded in RECRAWL-682 Step 0a and was not
  re-measured.

## Residuals

- No facts, taxonomy, assessment or render were run (non-goals). The copy is ready for the facts
  step that the operator chooses.
- A dossier bundle still holds at most 40 pages (the `--page-cap` default). With 16 providers now at
  40 or more stored pages, that cap binds before the new pages can all be used.
