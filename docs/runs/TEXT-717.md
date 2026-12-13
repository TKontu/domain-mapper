# TEXT-717: stored pages without stored text, page by page (round 718 / A4)

Base 9d4d1b1. Aggregates only (D-003). Population: the store the map is rendered from, 1,031 pages (provider and address) of 1,584 fetches; text state, raw file and reason read by code for each page.

**Result: 2 of the 3 map providers now have all their stored pages readable. For the third, parsing again cannot help: its site answered with the start page, so 39 of its addresses need a new crawl.**
One parser fault was found and fixed: a page whose content sits inside a form lost that content.
The map is unchanged, file for file, when rendered from the new store. 0 USD, no web request, no model call.

## Why there is no text

| Reason | Map provider A | B | C | Not on the map | All |
| --- | ---: | ---: | ---: | ---: | ---: |
| Text only repeats another stored page, so the repeat removal took all of it | 18 | 0 | 2 | 7 | 27 |
| Own text is in a form, which the parser dropped; the rest is a repeat | 0 | 10 | 0 | 0 | 10 |
| Scanned file, never parsed | 0 | 0 | 0 | 2 | 2 |
| Called a PDF, but the raw file is the browser's PDF viewer page | 0 | 0 | 0 | 4 | 4 |
| Raw file missing | 0 | 0 | 0 | 1 | 1 |
| **Pages without text** | **18** | **10** | **2** | **14** | **44** |

No other map provider has such a page. No page was empty, refused or an error page.

- **A (18 pages): not readable offline.** The raw files hold the start page under service addresses. 22 more addresses of this provider that do have stored text hold the same start page (one of them is the start page itself). So the count of 18 understates the gap: 39 addresses were never really read.
- **B (10 pages): fixed.** Its product pages are one form each, with name, description and price.
- **C (2 pages): nothing was missing.** Two archive addresses show the start page; every paragraph of them is stored and read under another address.

## What was gained, in a copy of the store

| Pages | Changed | Characters stored, before | After | Text not stored before |
| --- | ---: | ---: | ---: | ---: |
| B, without text | 10 | 0 | 21,601 | 5,336 |
| B, with text but without their own product text | 5 | 10,040 | 12,856 | 2,679 |
| Scanned files, not on the map (MinerU, leased) | 2 | 0 | 2,603 | 1,680 |

No paragraph that was readable before is lost, and no table other than the page text changed. The fix changes 15 of 1,027 stored HTML files, all of B.

**No blank cell of the map gets a value from this text.** Leads for B, whose time, price and service cells are already filled: a completion time of 2 to 3 working days for two services, prices without tax, and the measured quantities of each package. LLM-read, no expert.

## Apply to the store of the search

The new store is ready; give it as the store, nothing else changes: `--store .agent-runs/718/live/text/store-text.sqlite` for `site-columns`, and as the third argument of `.agent-runs/716/live/grid/render.sh`. Stored answers for B no longer match its text, so `site-columns` asks B again.
To change another copy instead, from a checkout that has this fix:

```sh
T=/work/domain-mapper/.agent-runs/718/live/text
PYTHONPATH=. uv run python $T/apply.py COPY.sqlite --any-store
CHECKOUT=$PWD /work/gpuqueue/bin/gq run -c mineru -e 10m -n "TEXT-717 scanned files" -- $T/mineru.sh COPY.sqlite --any-store
```

`landscape rechunk` could not be used: it refuses a provider with any cited passage, and all three have some. The script replaces only the named pages, none of them cited.

## Open
- **A needs a new crawl,** with a browser if the start page comes back again. Until then 'not disclosed' would be wrong for it, also if a search covers all stored text.
- **4 viewer pages and 1 missing raw file** need a new download; none belongs to a map provider.
- **A search that counts pages without text** must not hold C back: a page that only repeats a read page is read.
- 355 of 1,382 distinct stored HTML files are no longer on disk, so the fix could not be tried on them.
