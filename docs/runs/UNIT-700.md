# UNIT-700: public pages that name the two unit rows (round 701 / A2)

Follow-up of UNIT-698 and UNIT-699. Base 7839c3a. Aggregates only (D-003), 0 USD, no model call.
**Result: 10 usable pages for provider 1 and 5 for provider 2. Both sets are mostly register and location
pages. Provider 1's own service pages exist and name it, but the site's terms bar collecting data, so they
are manual only. A paid extraction from the 15 pages is prepared: expected 0.2275 USD, cap 1 USD. It was
not started.** Nothing was published, and no row was changed.

## Candidates

"Usable" means that the terms and robots.txt allow the fetch, the page describes services or sectors, and
its stored text passes the rule of `core.unit_rows` with the names declared in UNIT-698. Search results
that were not opened are counted under "not opened".

| Source type | Provider 1: opened / usable | Provider 2: opened / usable |
| --- | ---: | ---: |
| Accreditation register documents | 8 / 8 | 1 / 1 |
| Authority list | 1 / 1 | 0 / 0 |
| Association member page | 1 / 1 | 0 / 0 |
| Group site: national or location pages, directory | 24 / 0 | 13 / 4 |
| Group brochures and certificates (PDF) | 0 / 0 | 3 / 0 |
| Trade press, trade association, trade fair | 1 / 0 | 3 / 0 |
| Procurement notices | 1 / 0 | 2 / 0 |
| **Total** | **36 / 10** | **22 / 5** |

Not opened: business directories, certificate sites and social networks (terms not recorded, or excluded
by the scope pack). They are listed as manual only.

Why the others are not usable:

- **Provider 1, group site (24):** robots.txt allows the pages, but the terms of use say that a visitor may
  not copy the site or collect data from it. Nine of the 23 national pages name the unit in their text,
  seven of them with a description of services, and so does the directory page. These are the best pages
  for this row; a person can read them.
- **Provider 1, trade association (1):** its terms restrict commercial use of the content; manual only.
- **Provider 2, group site (9):** four pages do not name the unit, two list it next to sister companies, two
  name it only in a news teaser (see below), and one location page uses another short name.
- **Provider 2, trade pages (3):** one lists staff by name and was left out, one loses the unit's name in the
  stored text, and one names only the brand.
- **Procurement notices (3):** two were won by a sister company in another country; one has several winners
  and does not tie the services to the unit.

## Crawl

17 pages went into a private copy of the UNIT-698 store: 10 for provider 1 and 7 for provider 2, at least
10 s apart per host. All 17 were stored, and 15 pass the rule (10 of 10 and 5 of 7). The source store is
unchanged (same sha256). The crawler's own code was driven by a private script, because `crawl --url`
records no entity and cannot fetch a PDF, and its user agent carries the project name.

## Dry run

| Pages used | Input tokens | Upper bound | Expected | With margin 1.12 |
| --- | ---: | ---: | ---: | ---: |
| 15, PDF text complete | 109,292 | 0.6816 USD | 0.2275 USD | 0.2548 USD |
| 15, bundles as the repository builds them | 9,332 | 0.6317 USD | 0.1775 USD | 0.1988 USD |

Two entities, default 8 pages per call, cap 1 USD, extractor family deepseek, judge family minimax. The
prepared run uses the first line. Labelling and judging come on top and were not estimated, because they
need the extracted items. The offline map step was tested with two synthetic items.

## Defects found (not fixed: code was out of scope)

1. **`dossier-sources` loses most text of multi-page PDFs.** `stored_pages` (`app/dossier_sources.py`) skips
   overlap by `char_start` over the whole document, but these offsets restart on each PDF page. Of the 75
   latest PDF snapshots of in-scope entities in the UNIT-698 store (61 with several pages), it keeps
   228,702 characters; with overlap skipped per page it would keep 1,009,702. So 77% of the text is lost. Dossiers built from stored PDFs are affected; the effect on items was
   not measured.
2. **The unit rule counts a page for a mention in a teaser.** Two opened pages of provider 2's group site
   name the unit only in a repeated news teaser; their content is about the group. They were left out by
   hand. A crawl of that site would let such pages through.
3. **The unit rule misses inflected names.** A name with a case ending does not match as a whole word. Four
   of the nine national pages of provider 1 that name it do so only in that form.
4. **`crawl --url`** stores pages without an entity and sends PDF addresses to a backend that cannot
   return them.

## The four other rows of UNIT-698

Read from stored pages by the executing model (LLM-built), with quotes in a private file.

| Row | The pages describe | Recommendation |
| --- | --- | --- |
| Group member, named on 14 of 45 pages | a country site shared by at least three companies; the identifier is one of them and is right | declare as unit row, after checking more pages |
| Group member, named on 0 of 45 pages | a country site shared by at least four companies; the number is one company's, the stored legal name is no company's | correct the identifier (its name), then decide on a unit row |
| Low-confidence identifier, 0 of 39 pages | the company in the row's name; the identifier belongs to a partner company | correct the identifier; the right number is on the site and confirmed in the register |
| Named on 8 of 40 pages | the parent of a group, on its own site, presenting the group's services as its own | keep |

- Declaring the first row would keep 39 of its 106 items. Its name is that of a service, not of a legal
  unit, so ruling r697 does not settle it.
- "Keep" assumes that a parent's own site counts for the parent. Read literally, r697 would cover that row
  and leave 11 of its 92 items.
- The third row shows register facts of the wrong company today.

## What this does not show

- Whether the 15 pages give verified items or fill cells. Register documents list accredited methods, so
  the items may be narrow and say little about sectors.
- Provider 1's general services. The pages that describe them are manual only.
- That each statement on a page is about the unit; the rule checks only the name.
- Everything in one document: its parser reads 100 of 131 pages.
- Current status: the authority list is from 2021.
- Completeness: a web search tool and a metasearch instance, few queries, in two languages.

## Deviations and residuals

- The executor opened 24 pages of provider 1's group site before reading its terms, which also exceeds the
  packet's 20 pages per unit. The copies were deleted, and none is in the store or the bundles. The opened
  totals (36 and 22) exceed 20 as well; the crawl itself stayed at 10 and 7.
- The store already holds pages of that site from earlier crawls. Whether to keep them needs a decision.
- Terms were read for the group sites and one association. For the authority list and the member page only
  robots.txt was checked, because no site terms were recorded or found.
