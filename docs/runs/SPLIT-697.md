# SPLIT-697: can call splitting fill the facts and accreditation columns? (round 697 / A4)

Premise check before a paid run. Base 0ca3e94. Aggregates only (D-003). **Result: no. Every filled
facts and accreditation cell comes from a register lookup, none from a model call, so there is no call
to split. The run was not started; spend 0 USD.** What holds these columns back is missing register
identifiers and registers we cannot read yet.

Input: the SPLIT-693 store and export, read-only: 22 providers with an export row; the map has 23.

## Where the cells come from

| Columns | Filled | Source | Model calls |
| --- | ---: | --- | --- |
| country (facts) | 12 of 23 | a high or medium identifier (`fact_columns`) | none |
| founded, register status, business line, sites (facts) | 40 of 92 | `attributes-from-register`; all 40 values carry one register run | none |
| two accreditation columns | 23 of 46 | `verify-claims` outcome in the export (`accreditation_cell`) | none |

- `attributes-extract` reads pages with a model, but every attribute of the pack declares
  `register_field`, and the command refuses those. The store holds no call from it.
- Where it is used, it already makes one call per provider and attribute, for one value, from at most
  12,000 characters. The SPLIT-693 gain came with a limit of 15 items per list and call; a call that
  returns one value has no such limit.
- `assess` makes its extraction calls per provider and criterion (2,400 staged calls in this store,
  mean 4,171 input tokens). Its result is not read by the facts or accreditation columns.

## What keeps the blank cells blank

Facts, 63 of 115 cells:

| Providers | Blank cells | Reason |
| ---: | ---: | --- |
| 2 | 10 | named after a Finnish legal unit, but no identifier stored (web domain belongs to a group) |
| 1 | 5 | group with several Finnish units, no single operator |
| 1 | 4 | Finnish identifier, but the open register returns no entry for it |
| 1 | 4 | Swedish identifier; the Swedish register waits for the operator's key |
| 3 | 15 | Swedish web domain, no identifier |
| 1 | 5 | British identifier known but not loaded; the British register is parked |
| 3 | 15 | no identifier found |
| 1 | 5 | no export row |

Accreditation, 23 of 46 cells: 13 not checkable because the provider's country is unknown, 2 because the
register does not cover the country, 8 without a register check.

A pattern search for Finnish business ids with a valid check digit on the stored pages of the 10
providers without an identifier gave one hit, a false one (part of a document id). So the stored pages do
not close the gap either.

## Decision

- No split run for facts or accreditation.
- The two providers in the first row can be looked up in the open register at no cost: IDENT-697.
- The rest needs the Swedish register (waits for the operator's key), the British one (parked) or a page-read attribute without
  `register_field`, which would be a new column source and is not decided here.

## Residuals

- Reasons are read from stored data on 2026-12-12; the Swedish group is classed by web domain only.
- Whether page-read facts would be good enough to show was not tested.
