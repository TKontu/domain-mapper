# GRID-720: 'not disclosed' only when the stored text is the page's own

Round 721 / A2, base c95c55c. 0 USD, offline, on copies. Aggregates only (D-003). The readings are LLM-built, no expert.

**Result: 13 of the 21 'not disclosed' cells stay, 8 cells of 5 providers become plain blank. No value changes. The one provider whose start page was stored as a cookie notice is now refused by the rule, not by hand.**
**19 pages are refused; read by hand, 18 refusals are right and 1 is wrong. The wrong one alone costs 2 of the 8 cells.**

## The check
Each own page's stored text is compared with the visible text of its raw file: no script, style, noscript, svg, template, page head or comments.
- **Own text:** notices are taken out, and so is every block that another page of the provider also shows (menus, headers, footers). Two addresses with at least 95% the same text count as one page, otherwise a page stored badly twice would excuse itself.
- **Lost text:** pieces of 10 words of the own text that are not stored with any page of the provider.
- **Far shorter than the raw page:** at least 50% of the own text and at least 200 characters are lost.
- **Notice only:** at least half of the stored text is notices, and at least 50% of the own text is lost or there is none.

**How the limits were chosen:** on the numbers of 590 raw pages without names, written down and hashed before the refused providers were looked at. An earlier list of thin pages by a cruder measure had been read before, as the assignment asked. 558 pages lose under half of their own text. Above half, the lost size jumps from 151 to 228 characters, and the limit of 200 is in that gap. Other limits (40 to 70%, 100 to 300 characters) refuse 15 to 24 pages.

## The 17 providers
The 18th is the barred site; its records were purged, so 34 of the 36 records remain. All got the check without a new search.

| Outcome | Pages |
| --- | ---: |
| ok | 571 |
| Far shorter than the raw page | 16 |
| Notice only | 3 |
| Not checkable (PDF) | 71 |
| Raw file missing | 28 |
| Sum | 689 |

- **Refused: 8 providers.** 5 of them held the 8 cells; the thin crawl was blank by hand; 2 had no such cell.
- **The 18 right refusals** lack an introduction, a service description, news or references, which the parser dropped. Three are contact pages, where most of the lost text belongs to the form.
- **The wrong one** is an event list: only the labels of its filter form are lost. The limits were not changed after the reading.
- **The lost text states no price or turnaround of a provider** (the code's own patterns: 4 hits, all amounts in headlines). So the 8 cells were not shown to be wrong, only not shown to be right.
- **The 10 `ok` pages with the largest lost share:** no fault; 8 lose only breadcrumbs, dates or links, 2 an introductory sentence. Of the 10 with at least 100 lost characters, 3 lose real paragraphs under the limits (a product page, a service page and a staff notice, 149 to 485 characters); none states a price or time.

## Pages that cannot be compared
A missing raw file or a PDF does not refuse the state; the record counts them and the cell's note names the number. Reason: the text of such a page was searched, and a lost raw file says nothing about it, while 18 of 590 comparable pages (3%) were stored badly. Refusing would blank 6 of the 13 cells for a missing raw file, and 10 with PDFs counted too, for a gap in our archive.
One limit was added: if no page of the provider's own site could be compared, the state is refused. Otherwise a wrong `RAW_STORE_DIR` would pass every record.

## Use
`site-columns --search` writes the check into new records. `site-columns --check-pages OLD/search.jsonl --store DB --out NEW` adds it to stored ones, without a model. A record without it gives no state, so **the next render needs the checked file**. `capability-map` itself is unchanged.

## Left open
- The parser still drops this text; its repair and a new search of the refused providers are separate work.
- Text lost on several different pages counts as a menu and is not seen; neither is text that a site loads by script and shows no trace of.
- PDFs are not checked. Pages are compared pairwise within a provider; tested up to 56 pages.
