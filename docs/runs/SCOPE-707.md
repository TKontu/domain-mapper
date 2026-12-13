# SCOPE-707: capability columns from public accreditation scope documents (round 707 / A2)

> Note of round 715: the links between accredited scope lines and columns were checked by one LLM judge only (1 of 834 not supported, 0.1%, 95% interval 0.0-0.7); no qualified second judge confirmed them, and no expert has read them ([SCOPE-715](SCOPE-715.md)).

Base b80c341. Aggregates only (D-003), offline, 0 USD, no model call.
**Result: 7 of the 23 map rows have an active accreditation. Their 20 stored documents give 1,155
accredited lines, all verbatim in the document text. The lines make a new group of 17
accredited-capability columns with 41 "accredited" cells, fill 1 empty service cell and add a register
receipt to 16 existing service cells. No existing cell was lost or changed its value.**

## Fill

| Map | Columns | Filled / cells | Share |
| --- | ---: | ---: | ---: |
| Before (same inputs as round 706) | 48 | 308 / 1,104 | 27.9% |
| After, without the new group (comparable) | 48 | 309 / 1,104 | 28.0% |
| New group: accredited only | 17 | 41 / 391 | 10.5% |
| New group: with "checked, not listed" | 17 | 160 / 391 | 40.9% |
| After, whole map | 65 | 469 / 1,495 | 31.4% |

The 31.4% is not a gain in knowledge of the same size: 119 of the 161 added filled cells say "checked, not
listed", as the existing accreditation columns do. The comparable gain is one cell. What the group adds is
depth: which tests, objects and methods are accredited, with address, page, quote and sha256.

## Step 0: what is stored

- 285 of 285 stored register documents match their recorded sha256. Nothing was fetched.
- Rows are matched with the rule of `verify-claims` (exact legal name and identifiers; a document of another
  legal unit does not count): 7 listed, 7 checked and not listed, 9 not checkable (no usable identifier or
  another country). The 7 listed rows have 16 accreditations in 20 files.
- Terms as recorded in the pack: public register, no robots.txt, no terms of use or reuse limit found, no
  licence stated; the pack notes use for claim checks in the private pack, not republished. The use for
  private map columns rests on the operator ruling of 2026-12-12. Publishing the quotes is not covered.

## How it works

- `landscape scope-lines` reads each PDF page with the existing text reader plus the drawn table lines, and
  writes one row per accredited line: field, object, test type, method, site, flexible-scope marker (309
  lines), pages, quote. A line whose cells are not verbatim on the page is dropped and counted (0 now).
- The register's own words (column titles, notes, language versions) are in a private layout file.
- `capability-map --scope-lines --scope-columns` links lines to columns by whole words, from a private rule
  file: 8 rules for existing service columns, 17 for the new group. A column needs two accredited providers.
- 627 lines support a column, 528 do not. 523 of those are from one provider and mostly have no second provider
  to compare with. They stay in the lines file.

## Precision and completeness (LLM-read, no expert)

The rule and seed were written before reading: 6 lines per provider, right only when field, object, test,
method and site are those of one document row; success at 40 of 42 lines and 95% of cells.

| Reading | Lines right | Accredited cells right |
| --- | ---: | ---: |
| Draw 1 (seed 707) | 42 / 42 | 41 / 42 |
| Draw 2 (seed 708), after a parser fix | 42 / 42 | 42 / 42 |

- The wrong cell of draw 1 showed a defect that the line draw had missed: the last row of a table took the
  columns of the next table. Four lines were joined or cut wrongly and one was dropped. Fixed.
- A check of all page text against all lines then found three more losses (a framed note that hid a table,
  a table going on without titles, a column without a title): 9 lines were missing and 10 were incomplete.
  Fixed, and each of those lines was read. No line of either draw changed.
- The draws weigh providers equally, so the provider with 910 of the 1,155 lines has only 12 of 84 readings.
- Two language versions inside one document give the same number of lines in all 9 documents that have both.

## Limits

- Active status is that of the register listing of 2026-12-08. A suspension after that is not seen.
- One country's register. A blank cell of an accredited provider means that no line was linked, not that the
  provider lacks the accreditation; rules link by words only, partly in two languages.
- A document may use one line per standard or per product, so line counts do not measure breadth.
- Sector columns are not filled from the documents.
