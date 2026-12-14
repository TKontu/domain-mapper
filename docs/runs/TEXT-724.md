# TEXT-724: the linked pages behind the refused 'not disclosed' cells, fetched and searched

Round 725 / A1, base 580e517. 0.277 of 0.50 USD. On a copy of the store. Aggregates only (D-003). The readings are LLM-built, no expert.

**Result: of the 4 cells one gets a value, one gets 'not disclosed', two stay blank. The doubtful fifth cell loses its 'not disclosed'.**
**By code alone the last three would all have the state. The reading of the fetched pages speaks against it, so their records are left out.**

| Cell | Code | After reading | Why |
| --- | --- | --- | --- |
| Turnaround, refused | value | **value** | the service page states a delivery time in business days, three times |
| Price, refused (brochures) | not disclosed | **not disclosed** | 2 listings and 6 brochures read; none gives a price of a service |
| Price, refused (training catalogue) | not disclosed | **blank** | the 3 catalogue pages only list courses; 26 course pages behind them are not stored |
| Price, left out in TEXT-722 | not disclosed | **blank** | the brochure fetched is about another subject; the course brochure that the terms quote for prices is still not stored |
| Price, doubtful | not disclosed | **blank** | a fetched page says that prices and delivery times are behind its order button, which leads to a booking site on another domain |

On the map: 13 'not disclosed' cells before and 13 now (one gained, one lost), and one value more. One other turnaround cell shows another wording of the same time, because the search was made again. No other column changes.

## The fetch
- 24 addresses, all stored, none refused, none failed: 17 pages and 7 PDFs. 12 are the naming links of the 3 refused cells, 1 that of the case of TEXT-722, 10 order forms and terms of the doubtful cell, 1 a document one step further.
- robots.txt allowed all 23 listed addresses, checked before the first request; the crawler checks each address again. In the stored text of the 5 providers a word search found no clause that forbids automated reading; terms that are not stored were not looked for.
- `crawl --url` takes HTML only. The PDFs were fetched with the project's own crawler and document client from a private script, with the same name, robots, host interval and refusals. All 7 had a text layer, so MinerU was not needed.
- `crawl --url` stores a page without a provider; a private script gave the 24 new snapshots of the copy theirs.

## The search
- 5 providers, 250 pages, 1,007 passages, two models and a judge of a third family. 269 calls were needed; 123 of them were reused from the stored answers of earlier searches. The local model ran under a lease and was unloaded.
- Expected 0.60 USD by the code's basis, above the cap; the real cost of TEXT-722 was about half of its basis. So the providers ran one after another, each against the money really left, with a stop at 0.45.
- Page checks and link checks were made again: no missing own page names the subject any more.

## What this shows about the rule
- **The rule looks at links to the provider's own site only.** A shop or booking site on another domain is not seen, although the page says in words that prices are there.
- **A catalogue that is stored counts as read,** although its entries, where a price would stand, are not.
- In both cases the state would be wrong or not supported. The other 7 price cells with the state were not checked for this (for one of them a new page was read, no price).

**Control:** the old inputs give the current map again, file for file. Not deployed.

## Left open
- The 26 course pages, the two order sites and the course brochure were not fetched.
- The two gaps of the rule need code, test first, and then a check of all cells with the state.

Private: `.agent-runs/725/live/text/` (`reading.md`, `addresses.tsv`, `crawl-pages.log`, `crawl-docs.log`, `robots.log`, `search-merged.jsonl`, `statements-merged.jsonl`, `store.sqlite`, `map-new/`).
