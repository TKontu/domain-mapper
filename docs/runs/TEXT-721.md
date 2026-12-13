# TEXT-721: the parser keeps the page's own text

Round 722 / A3, base 4746c04. 0 USD, offline, on copies. Aggregates only (D-003). The readings are LLM-built, no expert.

**Result: 15 of the 19 refused pages and 5 of the 8 refused providers are now ok. Lost own text on the 590 comparable pages falls from 114,526 to 26,175 characters (-77%), and the stored text holds less menu, footer and cookie text than before, not more.**
All 19 losses were in our own code; nothing was missing in a raw file or lost at fetch time. Most of it was not the HTML parser in `adapters/` but the cleaning and cutting after it (`core/`).

## Causes
| Cause (main one per page) | Refused pages | Lost characters, all 590 pages |
| --- | ---: | ---: |
| Everything before the first three long lines was cut as menu; on a short page these lines are the cookie notice at its end | 11 | 27,019 |
| A form was dropped with the list, or the text, inside it | 5 | 4,398 |
| A list item that is only a link was dropped, also when it is the title of an article | 2 | 18,790 |
| A heading with no text below it was stored nowhere, nor was the first heading of a merged chunk | 1 | 19,110 |
| A `header` or `aside` inside the content was dropped as if it were the site's | 0 | 35,543 |

Not repaired on purpose: breadcrumbs and previous/next links (`nav`, 3,163). The rest (6,503) is mixed.

## Repairs
- **Menu before the content:** only menu lines go, and the headings and short lines between two of them.
- **Link items:** kept from 40 characters of label. Of the items that long, 270 were a page's own and 67 repeated; of the shorter ones 382 and 2,096.
- **Headings:** a heading that no chunk's heading path carries is text; one of over 20 words is a paragraph.
- **`header`/`aside`:** kept inside `main` or `article`. **Forms:** kept with at least 5 links (a result list).
- **Repeats:** page titles now reach the heading path, and that hid repeated notices from the repeat removal: a first version brought in more noise (118,000 characters) than text (91,000) and was not kept. Now a text of 20 words or more is compared without its heading path, and a cookie notice starts its own chunk.

## Before and after
Both columns: the raw files parsed again on a copy, repeats removed. The old parser gives exactly the numbers of GRID-720.

| 590 comparable pages | Before | After |
| --- | ---: | ---: |
| Refused by `check_pages` (limits unchanged) | 19 | 4 |
| Pages with lost own text / at least 100 characters | 418 / 217 | 260 / 71 |
| Own text: came in / went out | | +90,929 / -219 |
| Cookie notices | | 0 / -24,706 |
| Form text | | +3,443 / -1,704 |
| Menu and footer (`nav`, `footer`) | | +1,450 / -4,415 |
| Other text that several pages show | | +25,887 / -105,570 |

- 521 pages change, 125 get shorter: they lose repeats, of which the provider keeps one copy. In all, 320 characters are in no stored text any more.
- **Read by hand (LLM-read):** the lost text of the 19 refused pages, and the first 700 characters of new text of the 24 pages that grew most. On 22 of the 24 the new text is nearly all introductions, service descriptions, references and news; 2 pages of one site also gain menu labels.
- **The 4 still refused:** the event list (only filter labels, the wrong refusal of GRID-720); one contact page under two addresses, whose introduction is now stored and whose form is not; one news item that lacks previous/next links and headings that stand in the heading path, which the check does not read.
- **Parse time:** 12.3 to 14.0 s for all pages (+14%), median per page +13%. 2 pages take over 1.5 times as long (at most 2.1, 15 and 28 ms more): a page with a result list in a form is read twice. Time grows in line with the number of unclosed tags: 8,000 unclosed list items with links in a form take 0.2 s (a first version took 180 s).

## What it means for stored data
Nothing stored was changed. In the store of the map (1,484 snapshots, 6,559 chunks; corrected in round 723: none has a vector, see REPARSE-722.md):
- 1,006 HTML snapshots can be parsed again; 334 have no raw file and 144 are not HTML. At least one stored chunk would change on 739.
- **Chunk ids do not survive:** `rechunk` writes new rows, and refuses a provider whose chunks an answer cites. That holds for 19 of 37 providers, 16 of the 17 here. The copy was parsed with the normal command after its citations were deleted; a live store needs the answers made again, or a step that moves citations.
- **Quotes mostly do:** 136 of 138 quotes on these pages are still in the new text; 75 sit in a chunk whose text is unchanged.
- **Embeddings:** 1,571 of 3,042 HTML chunks keep their text and could keep their vector; the rest must be computed again. `rechunk` keeps none.
- **Cost of a full new parse:** minutes of CPU, 0 USD, then embedding of at most 6,569 chunks (0.9 million words) before repeats are removed. New answers and site searches are the real cost; not estimated here.

## Left open
- A new site search of the refused providers. Headings in the heading path are not seen by `check_pages` and the site search.
- The limits (40 characters, 5 links, 20 words) were chosen on the same 590 pages; no other crawl was tried. The dossier text uses the same menu rule and changes with it. A PDF titled as a formal document whose short sections are merged is now recognised as one (a known miss before); its test was changed.
