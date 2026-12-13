# TENDER-713: what public award notices can support on the map (round 713 / A2)

Base 9c6508b. Measurement only, no product code. Aggregates only (D-003). Population: the 23 providers on the current map. Window: 2021-12-13 to
2026-12-13. All readings are LLM-built; no expert. Rules were written and hashed before coverage was computed.

**Result: do not build the link, neither for services nor for sectors. Today's EU query could add at most 2 clear cells that are empty now, and
second receipts to 5 filled ones. The rule needs 5 or 15.**

**Defect found on the way: 16 of the 33 stored "awards" (48%) were not won by the matched provider.** The API field `winner-identifier` also lists bidders
that lost. The signed contract in the notice names the winner; in 56 of 57 notices the API's winner name agrees with it, and the last one is a
translated name. `tender-match` and the exported `track_record` count such lost bids as awards. The newest store holds no such rows, so nothing is shown now.

## Coverage
| | Providers of 23 | Notices |
| --- | ---: | ---: |
| No checkable identifier: cannot match, says nothing about awards | 8 | - |
| Checkable identifier | 15 | - |
| Matched by today's query (8 codes, 5 winner countries) | 3 | 33 |
| of these, really won | 3 | 17 (15 of them by one provider) |
| Any code, by identifier | 5 | 57, of which 38 won |

- The same 33 rows as in the stored run come back (920 different notices). Newer identifiers (15 against 12) change nothing; name matching adds 0.
- **The 5-year window is really about 3 years.** The index has no winner fields for notices from before November 2023, so the query skips them
  silently. Without the winner filter, 702 older award notices by buyers in the five countries are in the window (2021-12-13 to 2023-10-01). They were
  not read.

## Cells (provider x column; clear = clear in both readings)
| Set | Group | Read | Clear, 95% interval | Clear and empty today | Clear and filled today |
| --- | --- | ---: | --- | ---: | ---: |
| Frozen: all 33 matches | services | 8 | 3 = 38% (14 to 69) | 1 | 2 |
| | sectors | 10 | 1 = 10% (2 to 40) | 1 | 0 |
| Won awards only | services | 5 | 4 = 80% (38 to 96) | 1 | 3 |
| | sectors | 6 | 1 = 17% (3 to 56) | 1 | 0 |
| Won awards, any code | services | 14 | 7 = 50% (27 to 73) | 1 | 6 |
| | sectors | 14 | 2 = 14% (4 to 40) | 2 | 0 |

- All proposed cells were read, none sampled. They come from 2 providers (5 with any code), so the intervals are only a guide.
- Reader 1 is the executor (Anthropic model), reader 2 a non-Anthropic model that saw no reading and no provider names. They agree on 25 of 34 entries.
- **Ceiling, whatever the mapping rule (reader 1 alone, all 17 won awards):** services 6 cells (1 empty, 4 filled, 1 in a column below the 2-provider
  rule), sectors 2 (1 empty, 1 filled). A better mapping cannot reach 5 or 15.
- **Why sectors fail:** most buyers are local or regional bodies, and the work is on ordinary equipment in their buildings. The notice names the object,
  not an industry. The buyer's own field was kept apart: it names a sector in 3 of 17 won awards, for 1 provider.
- The map's column for public customers would follow from almost any award. It was left out of the count as the rules say.

## National notice source of the home country
- **May it be used: yes. Can it be used now: no, an operator step is needed.** Read on 2026-12-13; URLs and quotes are in the private `catalogue.md`.
- The API needs a free key by self-registration. Commercial use is allowed, rates are limited per key, and use means accepting terms that are only visible
  after sign-in. There is no robots.txt. The open licence that our catalogue states for the API is not confirmed on an official page.
- Yearly open files (CC BY 4.0, no registration) exist for 2022 to 2024. Downloading counts as accepting the licence, so they were not downloaded.
  They list suppliers, but have no separate variable for the supplier's identifier.
- What it adds: award notices below the EU threshold, for services from 60,000 EUR. The act in force since June 2026 requires them within 30 days.
  How many concern map providers is unknown.
- Other countries: one publishes statistics with supplier numbers (bidders, not only winners), one yearly open files; for two no reuse terms were found.

## What would change the recommendation
1. Count only signed contracts, in `tender-match` and `track_record`. This is needed before any use of the rows, linked or not.
2. Read the 702 older notices from the bulk files, and identifiers for the 8 providers without one.
3. The national source, after the operator step. Wider codes alone do not help: 3 empty and 6 filled cells.

## Cost and deviations
- 117 requests to the EU service (58 search, 59 notice files), at least 1.5 s apart, cap 150. Model spend 0.0076 USD (cap 0.50).
- The lost bids were found after the rules were hashed. The frozen set still decides; the "won only" sets are added and fail too.
- Lots were read from notice files by direct link, not only the search API. Three extra search tests on older notices found nothing usable.
- Reader 1 knew the mapping and the state of each cell. The national source was not measured.
