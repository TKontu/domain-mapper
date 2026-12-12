# UNIT-698: unit rows count only the unit's own pages (round 698 / A3)

Follow-up of IDENT-697. Base bfe1016. Aggregates only (D-003), 0 USD, no model call, no network.
**Result: with the rule and the two register identifiers, 28 service and sector cells are dropped
and 11 facts and accreditation cells are added, as expected. Both unit rows are now empty in
services and sectors: none of their cited pages names the unit by a registered name. The private map
goes from 277 of 1,081 (25.6%) to 258 of 1,035 (24.9%) filled.** Nothing was published.

## Rule

`capability-map --unit-rows FILE` (private JSON) declares, per entity id, the unit's names and
optionally own-site pages that someone checked. For these rows a dossier item counts only if the
stored text of the page version it cites names the unit (whole words, case and spaces folded) or the
page is on the checked list. An item without stored page text does not count and is reported. Other
rows are unchanged, and so is every output without the option (that map is byte-identical to the
IDENT-697 one).

## Input

The T1 labelling and the split, re-crawled item set of SPLIT-693 (1,563 verified items), and the
IDENT-697 stores and export. 277 of 1,081 was reproduced first. The register values come from the
store already loaded in IDENT-697, because `attributes-from-register` would need the network (its
dry run on a fresh copy: 13 lookups). `verify-claims` and `export` were rerun; the export differs
from the IDENT-697 one only in the `register` field of 38 rows (a new check date).

## Excluded

| | Items excluded | Pages excluded | Without stored text |
| --- | ---: | ---: | ---: |
| Provider 1 | 41 of 41 | 6 of 6 | 0 |
| Provider 2 | 93 of 93 | 29 of 29 | 0 |

## Fill (23 providers)

| Filled cells | Before | After, own columns | After, the 47 old columns |
| --- | ---: | ---: | ---: |
| Services | 115 of 437, 26.3% | 98 of 437, 22.4% | 98 of 437, 22.4% |
| Sectors | 87 of 483, 18.0% | 74 of 437, 16.9% | 76 of 483, 15.7% |
| Company facts | 52 of 115, 45.2% | 62 of 115, 53.9% | 62 of 115, 53.9% |
| Accreditation | 23 of 46, 50.0% | 24 of 46, 52.2% | 24 of 46, 52.2% |
| Overall | 277 of 1,081, 25.6% | 258 of 1,035, 24.9% | 260 of 1,081, 24.1% |

- Dropped: provider 1 loses 4 service and 4 sector cells, provider 2 loses 13 and 7; together 28.
  Added: 5 facts each and 1 accreditation cell for provider 2; together 11. 277 - 28 + 11 = 260.
- Two sector columns fall under the 2-provider rule, because one of their two providers was a unit
  row. The other provider's cell in each is hidden with the column, hence 258 on the new columns. No
  column fell under the 30% rule, and no cell of another row changed.

## The short name of provider 2

IDENT-697 counted 3 stored snapshots that name provider 2. They carry its name only without the
legal form. That short name is also used by a sister company in another country: one page lists the
sister's certificates under it, the other describes laboratories across Europe. So it was **not**
accepted as a name of the unit here. With it, 4 items on 2 pages would count and 1 service cell would
stay (27 dropped, 259 of 1,035). This was the executor's choice; the private file can change it.

## Entity pages

Tested on a private copy of the stored entity pages after `dossier-render`:

- The profile, the map evidence and the pre-rendered "Business model & services" section follow the
  rule. Before it, all 41 and 93 statements were on the two pages; afterwards none was.
- **Still there: the rubric assessment.** 1 criterion of provider 1 and 8 of provider 2 carry stored
  evidence from the earlier assessment, with quotes and links to the group's site. Two of these
  quotes are the same as quotes of dropped items. They are not dossier items and not on the map, but
  they are on the entity pages, and their statuses are in the mosaic.
- A unit row that loses all its items keeps its minimal page, which then says that there are no
  verified items; a page of an earlier render is overwritten.

## Other rows

Of the 22 in-scope providers, 15 have a legal form in their name or a stored identifier. Page counts
are distinct stored URLs with text.

| | Rows |
| --- | ---: |
| The two unit rows of this run | 2 |
| Other rows, all stored pages on their own domain | 12 |
| Other rows, some pages on another domain (14 of 36) | 1 |
| Other rows whose stored and registered names are on no stored page | 5 |
| - of these, the name without legal form is on 15 of 28 pages | 1 |

**No other row shows the same mix in these counts** (named after a unit, nearly all pages on a
group's site, unit not named). The counts cannot rule it out where a group's unit has its own
domain. Four rows should be read first: a national branch of an international group, whose name is on
none of 45 pages; a unit of such a group, named on 14 of 45; a public company, named on 8 of 40; and
a row whose low-confidence identifier belongs to a company named on none of 39 pages. None of these
rows was changed.

## Residuals

- The two rows need pages of the units themselves; finding them is a separate item.
- A name on a page does not prove that each statement on the page is about the unit.
- A fact filled from a page would not be filtered; today all facts of these rows come from the
  register.
- The other rows were counted by text search, not read.
