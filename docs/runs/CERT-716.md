# CERT-716: can one certificate column be shown on the map? (round 719 / A3)

Base fa22d43. Aggregates only (D-003), 0 USD, offline, no model call through project keys. Every cell was read by one LLM: LLM-built, no expert.
**Result: no column. 6 of the 23 map providers have a clear cell, and a fact column needs 7. No code was written; the map is unchanged.**
**It fails by one provider, and one close reading decides it:** read the other way, that cell would bring the count to exactly 7.

## The rule, frozen before any cell was read

Stored with sha256 `53e19c5e...` at 12:47:41 UTC. The input counts (5 own claims, 3 listed, 0 both) and the findings of CERT-713 to 715 were already known.

- **What the column states:** a certificate to any management-system standard, named in the cell. The operator's ruling of 2026-12-13 asks for these, not for quality alone. This choice also gives more cells, so quality alone is reported beside it.
- **Threshold:** 30% of 23 providers, so 7, the rule for fact columns. The 2-provider rule is ruled only for services, sectors, price and turnaround;
  under that laxer rule the column would appear.
- **Clear cell:** right holder, right unit, a named standard, one kind of proof, no end date in the past. An open doubt makes a cell unclear. At least 70% of the cells must be clear.

## Reading

| Kind of proof | Proposed | Clear | Of the clear: quality management |
| --- | ---: | ---: | ---: |
| Stated by the provider | 5 | 4 | 4 |
| Listed by the certifier, end date not shown | 3 | 2 | 1 |
| Together (no provider twice) | 8 | 6 (75%, 95% interval 41-93%) | 5 |

- **Needed and reached:** 7 providers needed, 6 reached. The 70% bar is met, the number is not. Quality alone gives 5 and fails by 2.
- **Unclear own claim (the close call):** one page says that "various companies" of the group are certified, another speaks of "our certified systems". No stored page names a holder,
  so it stays open whether the company on the map is certified.
- **Unclear listing:** the holder is a company of the same group in another country than the service page the map row was made from. The row has no company
  number and no other filled cell. CERT-715 counted this holder as right; that matched the name looked up, not the row.
- **One clear own claim has a sister company as holder.** The annex names the company on the map and its sites. A cell would have to name the holder; it is not a listing.
- **Dates:** 2 of the 4 clear own claims show an end date, in 2027 and 2029. The 2 clear listings show only an issue date, from 2026.

## Cells other than those used to set the matching rule
The matching rule of CERT-715 was tightened after all its matches had been read, so all 3 listed cells are used up: listings have no independent test.
Five own claims remain, 4 of them clear. That is too few to quote a share as proof.

## What single finding would change the result
Either one is enough for 7 of 23; quality alone needs both:
1. A certificate, or a sentence on its own pages, that names the company of the close call as certified.
2. A decision that the row of the unclear listing stands for the certified national company. That is a question of identity, for the whole row.

A certificate of any of the 15 providers without one would also do. They were not searched again; "not found" never means "has none".

## Checks and limits
- Both premises hold: the pinned base reproduces the combined map of round 716 file by file, and the input has 5, 3 and 0 of 23.
- The close call was read once, by the LLM that also wrote the rule. No second reader was asked.

Private, in `.agent-runs/719/live/cert/`: `decision-rule.md`, `reading.md` (names, quotes, sources), `read.py`, `premise/`.
