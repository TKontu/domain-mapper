# TENDER-715: what national award notices add for the map providers (round 715 / A2)

Base 9786d09. Measurement only, no product code. Aggregates only (D-003). Population: the 23 providers on the map. Window: 2021-12-13 to 2026-12-13.
The matching and decision rules were written and hashed before any match was counted.

**Result: no import is built. The one national source that could be measured (neighbouring country A) gives new won contracts to 2 of 23 providers; the
rule needs 3. The home country's yearly files were not downloaded, so the question for the home country is still open.**

## Sources (read 2026-12-13; quotes and URLs in the private `catalogue.md`)
| Source | Finding |
| --- | --- |
| Home country, yearly open files | Allowed: open licence, no registration, a plain link; downloading counts as accepting the licence. **Not downloaded:** the permission check of the executor's session denied the command. No other way was tried. |
| Country A, official statistics | Allowed, free to use with source and date. One file of contracted tenders, with supplier name and number. **Measured.** TENDER-713 said "bidders, not only winners"; that is true of another file of the same source. |
| Country B, yearly open file | Open licence, but the file server answers 403. Left out. |
| Two smaller countries | Not measured; the assignment did not name them. |

## Country A, won contracts only
The file has 127,742 rows (lot x supplier) for 2021 to 2025, of which 103,537 are in the window. It has nothing for 2026. The date is when the tender was
published, not the award. There is no contract value and no link to the notice.

| Year | Rows in window | Contracts of map providers | Procurements | Providers | Procurements not among the 17 EU awards |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2021 (from 13 Dec) | 1,036 | 0 | 0 | 0 | 0 |
| 2022 | 24,340 | 24 | 15 | 2 | 15 |
| 2023 | 24,710 | 8 | 8 | 1 | 8 |
| 2024 | 27,793 | 21 | 14 | 1 | 6 |
| 2025 | 25,658 | 4 | 4 | 1 | 3 |
| **All** | **103,537** | **57** | **41** | **2** | **32** |

- One provider has 39 of the 41 procurements and already has 15 of the 17 EU awards. The other has 2 and no EU award today.
- Of the 32 new procurements 16 are outside the EU directives (below the threshold), 15 under them and 1 not stated. The 16 all belong to the first provider.
- Duplicates: the hashed rule finds 5 procurements; reading the pairs finds 4 more where the buyer's name is written differently. The table uses 9.
- 46 of the 57 contracts are framework agreements: a right to supply, not a known volume.

## Matching
- 55 contracts match by number, 2 by exact legal name with its form. None of these names belongs to two numbers.
- **Right company: 41 of 41 procurements (95% interval 91 to 100).** This is weaker than it looks: the file has no notice to open, so number and name were
  compared with what the provider prints itself. 9 of the 41 are also confirmed by an EU notice. For the 2 name matches the number has no second source.
- **Names:** of 21,266 supplier names with a valid number, 42 (0.2%; 0.7% of rows) belong to more than one number. Without the legal form: 38 of 21,268.
- **The real risk is the group, not the name.** 4 contracts belong to a sister company whose name differs only in the legal form; the product's name match
  drops the form and would credit them to the wrong company. About 990 more contracts carry the brand of 6 map providers but another legal unit, or a
  provider whose unit is not known. None is counted.
- 8 of the 23 providers have no stored number, and for 5 of these no legal name with its form was found. Those 5 could not match.

## Map columns (reader 1 only, LLM-built; mapping and question of TENDER-713)
Of 9 proposed cells, services are clear in 4 of 6 (67%) and sectors in 0 of 3. Two clear cells are empty today. The rule needs 70% and 5. Not worth a link.

## Decision by the rule set beforehand
Right matches at least 95%: met as a point estimate, not at the lower end of the interval. At least 3 providers with a new won contract: **not met (2)**. So no adapter and no command.

## What would change it
1. The home country's files, after an operator allows the download or places the files. They have no supplier number, so only exact legal names can match; 14 of the 23
   providers are registered there under a known legal name.
2. A ruling that contracts of another unit of the same group count. More providers would then gain and the rule would probably be met.
   Today's unit rule says no.
3. Any later import needs a receipt per notice and an award date; this file has neither.

## Cost and deviations
22 requests (5 home country, 8 country A, 9 country B), at least 2.5 s apart, 142 MB, 0 USD, no model calls. The columns were read by one reader, not two.
