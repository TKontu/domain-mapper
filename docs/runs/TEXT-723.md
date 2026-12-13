# TEXT-723: 'not disclosed' and the linked pages that are not stored

Round 724 / A2, base ea54094. 0 USD, offline, on copies; no page was fetched. Aggregates only (D-003). The readings are LLM-built, no expert.

**Result: 13 of the 16 'not disclosed' cells stay, 3 become plain blank. No value and no other cell changes.**
**The case that TEXT-722 left out by reading is now refused by code, but through another brochure than the one its terms name.** So the rule did not find the reason that the reader found.

## The measurement
The links of all stored raw pages of the 11 providers with the state that lead to their own site: 2,272 pages or documents are not stored. Per provider 0 (two providers) to 1,412; the median is 40.
- Only 6 links lead to a subdomain other than `www`, at 3 providers; they are counted with the rest.
- Addresses are compared with the requested and the final addresses of stored pages. On top of `url_key`, scheme and `www.` are ignored: with `url_key` alone, stored pages and repeats were called missing.

| Cells | Number | Missing links that name the subject |
| --- | ---: | ---: |
| Stay, nothing missing | 3 | 0 |
| Stay, 29 to 1,412 missing, told in the note | 10 | 0 |
| Refused, price | 2 | 3 and 8 |
| Refused, turnaround | 1 | 1 |

## The rule
- **Refuses the state:** a missing own page or document whose address or link text has a word for the column's subject. Price: price, price list, fee, rates, tariff, brochure, catalogue, quotation terms. Turnaround: turnaround, lead time, delivery time, processing time. Whole words, accents ignored, in the languages that the column's search covers. Image texts and link titles count as link text.
- **Is only told:** any other missing page. The cell's note gives the number.
- **A contact or quote-request form** is no price document: "quote" and "quotation" alone are not in the list, nor are general terms and conditions. Such a page is counted in the note.
- **Not counted:** images, film, styles, scripts, feeds, mail and phone links.
- **Left out for other senses:** "rate", "cost", and "delivery" without "time".
- **The words were chosen after the links had been seen,** so these numbers do not show how the rule does on other providers. "Catalogue" is our addition to the recommended words; without it one more cell would stay.

## The reading
- **The 3 refusals:** a training catalogue, which may well have prices; a service page whose link text promises a fast turnaround; and a set of service brochures. The last is right by the rule, but the links give no sign that the brochures state prices.
- **The case from TEXT-722:** the terms name a course brochure, but no stored page links to it by name, only to a training subdomain without a subject word. The code refuses because of a brochure on another topic. Without that link the state would be allowed.
- **The 13 that stay:** addresses and link texts of the missing pages were read; about 800 certificates of one provider were only sampled. None names a price or time. **One price cell is doubtful:** its missing pages include order forms and general terms, which can state a price without saying so in the link.
- At one provider 14 of the 29 missing links look like old addresses of stored pages. An address that was never requested cannot be recognised as a redirect, so the number in the note can be too high.

## Use
The check is made with the page check, by `site-columns --search` and `--check-pages`, and is stored as `missing_links`. A record without it gives no state: with the old file all 16 cells are blank, with that reason. **So `search-merged.jsonl` must be checked again before the next render.** Kept per provider: at most 5,000 addresses, then the note says "at least", and 20 naming ones per column.

**Control:** the old code with the old file gives the current map again, file for file. With the new check 3 cells differ in value and 10 in their note. Not deployed.

## Left open
- The missing pages were not fetched: 1,767 at the providers of the 13 cells, and 12 that caused the 3 refusals.
- Links in PDFs, in pages without a raw file and those made by script are not seen. A document that is only named in the text is not seen either.
- Other languages than those of the search are not covered.
