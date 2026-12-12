# UNIT-702: repeated text, inflected names, two identifiers and a third unit row (round 702 / A2)

Follow-up of UNIT-698 to UNIT-701. Base fa091fe. Aggregates only (D-003), 0 USD, no model call.
**Result: a page no longer counts for a name that stands only in text repeated on 3 or more of the
entity's pages. The two existing unit rows keep all their items. With the two corrected identifiers and
the third unit row the private map goes from 320 to 316 of 1,173 filled cells (27.3% to 26.9%).** Nothing
was published.

## Rule

- **Repeated text.** A line (case and spaces folded) that stands on at least 3 stored pages of the entity
  is ignored when the rule looks for the unit's name. Versions of one address are one page.
- **Checked pages** (`pages`) always count, as before.
- **Contact and footer blocks** that repeat are ignored too: the text alone cannot tell them from a teaser.
  A page that names the unit only in such a block counts when it is on the checked list.
- **Inflected names** are declared: `"forms": ["Acme Widgetsin"]`. A form must be a declared name whose
  last word has another ending: letters only, a last word of at least 4 letters, at most 2 letters replaced
  and 4 added. Anything else is refused. There is no general ending rule, because no list of endings is
  safe: with one letter more, a name can be another company's. Endings after a colon already matched.
- The rule's version is in the declaration digest, so pages rendered under the old rule are reported by the
  existing warning. `capability-map`, `mosaic` and `compare` share the one reader and rule.
- **Reader:** overlap between stored chunks is now skipped. It began inside a line in 398 of 400 cases, so
  a cut teaser would have looked unique. Memory: one text and a 16-byte digest per distinct line of one
  entity. Maps without `--unit-rows` are byte-identical to those of the base.

## Threshold

Pages that name the company, and verified items on them, over the 22 in-scope entities (each taken as if
declared with its stored names):

| Line ignored from | Pages | Items |
| --- | ---: | ---: |
| never (old rule) | 185 | 356 |
| 2 pages | 130 | 266 |
| **3 pages** | **139** | **276** |
| 5 to 9 pages | 145 | 277 |
| 10 pages | 154 | 299 |

- 2 is too low: an article and the listing that quotes it share a line, and so do two addresses of one page.
- 5 is too high: one entity has 4 pages that name it only in the same social feed teaser.
- For the three declared rows every value from 2 to 9 gives the same result.

## Private map, one change at a time

| Step | Filled | Lost | Gained |
| --- | ---: | ---: | ---: |
| Before | 320 of 1,173 | | |
| 1. Rule, and 3 forms for one row | 320 of 1,173 | 0 | 0 |
| 2. Two identifiers | 321 of 1,173 | 0 | 1 |
| 3. Third unit row | 316 of 1,173 | 5 | 0 |

| Items kept | Before | After |
| --- | ---: | ---: |
| Provider 1 | 34 of 34 | 34 of 34 |
| Provider 2 | 17 of 17 | 17 of 17 |
| Third row | 106 of 106 (not declared) | 47 of 106, on 16 of 33 cited pages |

- **Step 1** changes nothing on the map. The forms match no stored page today; those pages are manual only.
- **Step 2** gains the country cell of the row that had the partner's number. No register fact of the partner
  was on the map or in the export: its identifier had low confidence and was never loaded. The right
  company's other facts are not stored, so they show as not stated.
- **Step 3** loses 2 service and 3 sector cells, all of the third row.

| Third row | Pages that count | Items kept | Map |
| --- | ---: | ---: | ---: |
| Old rule, name only | 14 of 45 stored | 38 | not rendered |
| New rule, name only | 5 of 45 stored | 16 | 309 of 1,150 |
| + 8 checked pages whose contacts are all the unit's | 13 of 33 cited | 38 | 313 of 1,150 |
| + 3 checked pages that cite the unit's accreditation number | 16 of 33 cited | 47 | 316 of 1,173 |

The 11 pages were read by the executing model (LLM-built), with the reason per page in a private file. For
the last 3 the accreditation register file names the unit as holder of the number; the page does not.

## Identifiers

| Row | Correction | Receipt |
| --- | --- | --- |
| Partner's number | the company in the row's name, confidence high | company register response; the number is also on the site |
| Name that is no company's | same number, legal name corrected | the stored own-site page that prints both together |

**The second one has no register receipt.** The catalogue's registers for that country need a key, and the
open LEI register has no entry for the number. 3 lookups were made in total (1 company register, 2 LEI).

## Limits

- No stored page of a declared row names it only in a news teaser. The two pages that UNIT-700 found were
  never stored, so the rule was not run on them. The effect was seen on contact blocks of the third row and
  on the feed teaser of an undeclared row.
- A teaser on only 1 or 2 stored pages still counts; a small crawl hides repeats.
- A teaser whose text differs per page (a date in the same line) is not recognised.
- A name in real text still does not prove that each statement on the page is about the unit.
- The digest covers the rule and the declaration, not the stored pages: a new crawl can change what repeats.
