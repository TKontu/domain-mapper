# IDENT-697: register identifiers for two providers named after a legal unit (round 697 / A5)

Follow-up of the SPLIT-697 premise check. Base 0ca3e94. Aggregates only (D-003), 0 USD, no model call.
**Result: both names match exactly one active company in the open Finnish register, and using the two
identifiers would fill 11 more cells. They were not adopted in this run: the stored pages of both providers describe
the international group, not the Finnish unit, so it must first be settled which of the two the row
stands for; the recommendation is the unit (below).**

## Lookup

PRH open data YTJ v3 (CC BY 4.0), name query, one request per name, 2026-12-12. Each returned one company,
active, whose current name equals the stored provider name (case and spaces folded). An earlier check had
marked both `ambiguous`, because it searched by web domain, and the pages of that domain describe the group.

## What the identifiers would fill (what-if on a private store copy, confidence medium)

| Step | Result |
| --- | --- |
| `identifiers-load` | 2 loaded |
| `attributes-from-register --apply` | matched 12 (was 10), 8 values stored; rerun stored 0 |
| `verify-claims` | one accreditation cell from "not checkable" to "checked, not listed" |

| Filled cells (23 providers, same items and taxonomy) | Before | What-if |
| --- | ---: | ---: |
| Company facts | 52 of 115, 45.2% | 62 of 115, 53.9% |
| Accreditation | 23 of 46, 50.0% | 24 of 46, 52.2% |
| Overall | 277 of 1,081, 25.6% | 288 of 1,081, 26.6% |

## Why they are not adopted

| | Provider 1 | Provider 2 |
| --- | ---: | ---: |
| Stored page snapshots | 36 | 48 |
| On the group's international site | 34 | 48 |
| Naming the Finnish unit | 0 | 3 |
| Filled service and sector cells taken from these pages | 8 | 20 |

The accreditation cells of these rows already belong to the Finnish unit (register entries by name),
while **28 of the 202 filled service and sector cells of the map describe the group**. Adding facts of the
unit would make the mixed rows look more complete without making them right. This problem is in the
current map and does not depend on the identifiers.

Recommendation: the row stands for the legal unit it is named after. Adopt the two identifiers, and keep
service and sector cells only from pages that name the unit or belong to its own site (for provider 2 these
are few; for provider 1 there are none: the two stored pages of its own domain describe the group too, so other
pages of the unit must be found). The alternative, a row for the
whole group, would need the group's name and would drop the unit's accreditation cells.

## Residuals

- Only providers whose web domain was already flagged as a group's were checked. Other rows may have
  the same mix; nothing detects it today.
- "Naming the unit" is a text search over stored chunks, not a judgment of each page.
- Nothing was published; the primary and served stores are unchanged.
