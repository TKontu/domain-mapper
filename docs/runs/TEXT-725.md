# TEXT-725 (a): two gaps of 'not disclosed' closed by code, and the reason on the map

Round 726 / A2, base 604bfba. 0 USD, offline, on copies; no model call, no page fetched. Aggregates only (D-003). The readings are LLM-built, no expert.

**Result: 13 of the 16 'not disclosed' cells that the code allowed stay, 3 price cells become blank. Of the 3 cells that only reading had left out, 2 are now refused by code, each for the reader's reason. The third is not caught.**

| Cell | Code now | By reading |
| --- | --- | --- |
| Price, training catalogue (left out by reading) | refused: 18 entries of a stored catalogue are not stored | right |
| Price, order button to another domain (left out by reading) | refused: a page says that prices are behind a link | right |
| Price, brochure archive (kept by reading in TEXT-724) | refused: 10 entries are not stored | right by the rule, but weak: the brochure of at least one entry is stored, and nothing suggests a price in the others |
| Price, terms that quote a course brochure (left out by reading) | **stays** | **wrong**: the words stand in a PDF and no stored page links to that brochure |
| The other 12 | stay | 11 right; 1 doubtful: its terms (PDF) name a price list that no page links to |

So 3 refusals, none wrong; of the 13 that stay 1 is wrong and 1 doubtful. **The wrong one must still be left out by hand.** No word was added to catch it: a rule for documents that are only named in a text is another rule.

## The rules
- **Words about a link, any domain.** Three cases: the visible text of the link names the subject; or one sentence names the subject, has a pointing word ("here", "below", "see", "find", "button") and holds the link; or such a sentence with a word of place has no link, and the next thing on the page is nothing but a link. A block element ends a sentence.
- **Why so near:** with other text between them, the words can be about that text. In the case seen the button is the next element after the sentence, so "same block" would have missed it.
- **Ignored:** a link to another domain without such words, also when only its address has the word, and a link to a contact or quote form.
- **Listing without entries.** A page whose address, title or first heading has a subject word is a listing. Entries are its links to the own site outside `nav` and `footer` that stand on no page that is not a listing. It refuses from 3 missing entries on one page: one or two can be a language or neighbour link. The cells seen have 18 and 10, so any limit from 1 to 10 gives the same result here.
- **Same records otherwise:** the counts and naming links of TEXT-723 are unchanged in all 34 records. A record made before this change gives no state, with that reason.

## The map
The map did not show a reason before; it stood only in `fill.json`. Now each cell that the search left blank (16 here: the 3 above and 13 that were blank already) tells it in the title of the grid cell and in the drill-down. All counts of value, listed and blank are the same; 'not disclosed' goes from 16 to 13. If a page has no place for a reason, the command says so on stderr. The reason is added to the finished page, since a cell of the map's model can only be a value or 'not disclosed'.

## Pages not used to set the rules
**The rules were chosen after the cases had been seen.** They were also run on the 22 providers without the state that have raw pages (415 pages). Words about a link: 3 firings at 3 providers, all 3 right by reading (a price link to another domain and two brochures); one of them was refused by its name already. Listings: no firing, with 4 pages named as price pages. So the listing rule has no test on unseen cases that it should catch.

## Control
The base code with the inputs of round 725 gives the code-only map again, file for file. Compared with the new map, only the 16 cells above differ. Compared with the map of round 725 after reading, the brochure archive loses the state and the uncaught cell has it.

## Left open
- `search-merged-code-only.jsonl` must be checked again before the next render, and the uncaught cell left out. Not deployed.
- **A heading "Prices" followed only by a button to another domain is not seen:** the heading has no pointing word. This is the dangerous direction, since the state stays.
- A sentence about a social, partner or cookie link that has a subject word and a pointing word can refuse the state. That only leaves a cell blank.
- Links in PDFs, documents only named in a text, and words in the sentence before the link's sentence are not seen.
- An entry that also stands in a menu without `nav`, or on another page, is not counted. If a listing is the only stored page in its language, its menu can look like entries; that can only leave a cell blank.
- The entity pages do not show the reason yet (they say "Not stated").
- Part (b), the fetching, was not done.

Private: `.agent-runs/726/live/links/` (`reading.md`, `others.txt`, `checked/`, `map-control/`, `map-new/`).
