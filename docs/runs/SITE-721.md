# SITE-721: an excluded site is not crawled; its stored pages are used (round 721 / A6)

Ruling "Op 2026-12-13 Data already held stays in use" (docs/decisions.md). Base c95c55c, merged with b63b3ae. Aggregates only (D-003), 0 USD, offline, no model call, no site opened.
**Result, on a copy of a store that still holds 100 such pages, with fake models: 170 prompts carried their text, 0 before. All 219 chunks are embedded, 0 before. Requests to the listed sites: 0 before and after.**

## Commands that use these pages again

| Command | Sent, of it with such text: before | Now |
| --- | ---: | ---: |
| `screen` | 36, 0 | 38, 2 |
| `understand`, `assess` (flat, staged batch), the 2 providers concerned | 0, 0 | 53, 53 |
| `silent-audit` | 645, 0 | 731, 86 |
| `attributes-extract` (two test attributes) | 36, 0 | 40, 4 |
| `support-check`; `gold-pick --clean` | 120, 0; 54, 0 | 132, 12; 59, 5 |
| `capability-taxonomy` (first call) | refused | 1, 1 |
| `dossier-extract` | 88, 0 | 95, 7 |
| `index`, chunks | 6,559, 0 | 6,778, 219 |
| `rechunk`, `entity-names`, raw pages read by each | 1,484, 0 | 1,584, 100 |
| `attributes-candidates`; `presence-extract`, chunks listed | 36, 0; 56, 0 | 40, 4; 59, 3 |
| `dossier-sources`, stored pages in bundles; `phrase_recheck.py`, chunks | 0; 0 | 49; 219 |

Shown by tests only: `capability-judge`, `capability-taxonomy --extend`, `--fill-gaps` and `--families` (which no longer needs `--items`), `site-columns` with its page check.
`support-review` and `evidence-audit` had no filter of their own; a test now covers them.

## What still refuses
- **Requests, both lists:** `crawl` (pages, `--url`, links, documents), robots.txt, redirects, sitemaps, the page service, the web part of `dossier-sources`. This code is unchanged and its tests pass.
- **Discovery, unchanged:** `web-search`, `recall` and `candidates-load` leave out new addresses on `excluded_domains`, not those on `no_crawl_domains`. No stored row is dropped. This is the only difference left between the lists.

## Keys: what is reused

| Stored result | What happens |
| --- | --- |
| Made with all pages, nothing done since | current: same hash, no call |
| Made without these pages | another hash: done again. `assess` calls such a brief stale; `understand` rebuilds it; `dossier-extract --resume` runs the provider again |
| Made with all pages, then again without them | done again. The old hash matches, but the latest result rests on fewer pages |

The third case needs a check (`_page_was_left_out`, used by `assess` and `attributes-extract`), since restored pages keep their old dates. It looks for a page on a listed domain and a last result from after the entry's `since` date.
**It depends on the pack:** an entry that is deleted, or gets a later `since`, switches it off. Remove it when every such provider has been assessed and extracted again.
Its cost: for these providers, an option that is changed and set back is paid for again.

## Removed
- `site-purge` with its module and tests. Only its command and tests used it: no other code, script or file of the private pack names it. It stays in the git history.
- The hiding of pages in all commands, the refusal of items, the count of verdicts left out, and the rule that a domain cannot be in both lists.
- Kept: both pack fields (the private pack loads unchanged; one field would have changed discovery), `index --scope`, and the refusal of taxonomy labels without items (SITE-711).

## Limits
- No data was restored here (SITE-722). PostgreSQL and real models were not run.
- Private: `.agent-runs/721/live/code/` (`demo.py`, `demo-base.log`, `demo-new.log`).
