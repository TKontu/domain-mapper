# CRAWL-711: a crawl does not spend its page budget on repeated pages (round 711 / A2)

Base 0ebe62d. Aggregates only (D-003). Offline, 0 USD, no live request.
**Result: an HTML page that repeats one already taken in the same entity crawl no longer uses a page slot, is normally not stored, and is counted per entity.**

## Extent (stored crawls, read-only)

Two stores with no crawl in common: the newest (39 providers, 143 entity crawls, 1,440 HTML pages; raw bytes of 109 not found) and an older one (50 providers, one crawl each, 336 pages).
A repeat is a later page of the same provider in the same crawl.

| Test | Newest store: pages, providers | Older store | Largest share, newest |
| --- | ---: | ---: | ---: |
| Final address reported by the fetcher | 0, 0 | 0, 0 | none |
| Raw bytes | 17, 4 | 16, 5 | 5 of 8 |
| Title and extracted text | 73, 15 | 24, 11 | 36 of 40 |
| Any of the three (slots that would have been freed) | 76 (5.3%), 15 | 24 (7.1%), 11 | 36 of 40 |

- The slots are concentrated: in the last deep crawl (748 pages, 21 providers) 45 repeated, 36 of them for one provider. Another provider repeated 7 of 8 in one crawl. For most it is one or two pages.
- The worst provider is the COV-710 case: 41 of its 54 HTML addresses now share the start page's title and heading. Its bytes differ on every request, so a byte test finds none of them.
- The fetcher reported no redirect to another address in 1,776 pages, so the address test is only a safeguard for a fetcher that does.

## Detection

- **Repeat:** same final address (query kept), same bytes, or same title and extracted text as a page taken before. Text without a title match found 2 more pages in the older store and none in the newest; the title is kept in the test because it protects pages whose short text is equal.
- **Near-equal text (90% of five-word sequences; 1,054 pages read) was rejected:** it adds 22 pages in 6 providers, of which 15 are pages of different products or analyses that share a description. It would catch 2 more pages of the worst provider.
- **False-positive risks:** short pages with different text stay apart (only 7 of 1,667 pages read have under 200 characters); a page without text is compared by address and bytes only; language versions differ in text. A consent wall with one title and text counts as a repeat, which loses no text. Text in page headers, menus and forms is not compared, because it is not extracted.

## Behaviour

- **Budget:** the freed slot goes to the next waiting link in the existing order; priority paths cut off by `max_pages` come first. Links on a repeat are still followed (one measured repeat had 17 links of its own). Robots, delays, exclusions and the PDF budget are unchanged.
- **Bound:** up to `max_pages` attempts nothing changes. Beyond that the crawl ends after 10 repeats in a row or `max_pages` repeats in all, so at most twice `max_pages` pages. The longest run of repeats that a new page followed was 4.
- **Storage:** a repeat is not stored. Exception: if an earlier crawl stored a page at that final address, the repeat is stored as before, or the old text would stay the current one; run comparison then also sees the address. No migration.
- **Finished units:** the unit hash is unchanged, so they are not fetched again. A provider gets the benefit at its next crawl for another reason.

## Seen

`landscape crawl` on four loopback sites, `max_pages` 8; private output in `.agent-runs/711/live/crawl/` (`seen.py`, `seen.log`). A second run fetched nothing.

| Site | Before: requests, stored, different pages | After |
| --- | ---: | ---: |
| 6 addresses redirect to the start page | 8, 8, 2 | 14, 8, 8 |
| 6 addresses serve the start page, other bytes | 8, 8, 2 | 14, 8, 8 |
| Every address serves the start page | 8, 8, 1 | 9, 1, 1 |
| Normal site | 8, 8, 8 | 8, 8, 8, same order |

**Residuals:** not shown on a live site; existing stores keep their repeated pages; a start page whose text changes on each request, without a reported redirect, is not caught; the `CrawlPolicy` docstring (`core/scope_pack.py`) still says `max_pages` bounds all URLs (file outside this assignment).
