# TENDER-717: the name match also reads the legal names stored with identifiers (round 730 / A1)

Base 5f500ec. Offline, 0 USD, no network. Aggregates only (D-003). Matches were read one by one by the model, not by an expert.

**Result: legal names are now compared, and the 33 stored awards stay the same 33 rows. In the normal run nothing changes, because identifiers
decide first. By names alone 1 award is newly matched (right) and 1 newly ambiguous (wrong company, not credited). A wider check found one wrong exact
match in the first version; a legal name without a legal form now gives at most `ambiguous`, and no wrong exact match is left there.**

| Replay of the 945 stored awards | By identifier | By name | Ambiguous | Unmatched | Won / lost |
| --- | ---: | ---: | ---: | ---: | ---: |
| Normal run with `--apply`, base and new code alike | 33 | 0 | 0 | 912 | 17 / 16 |
| Winner identifiers blanked, base code | 0 | 0 | 0 | 945 | 0 / 0 |
| Winner identifiers blanked, new code | 0 | 1 | 1 | 943 | 1 / 0 |

The stored award rows have the same hash before and after both `--apply` runs; each of the 945 awards gets the same answer from base and new code.

**Usable legal names:** 12 of the 43 stored providers have one with a high or medium identifier; all 12 are among the 41 the command reads.

## What was read
- **Newly matched, 1:** the right company; the notice also states its identifier.
- **Newly ambiguous, 1:** the wrong company. The winner is written without a legal form. It is a sister company in another country, also on the map,
  whose stored legal name is a short brand name and does not agree. Ambiguous awards are not stored, and in the normal run the identifier finds the right one.
- **Wider check, all 1,357 different winner names in the stored search answers** (the command reads only the first name of a notice): 3 exact, 1 ambiguous at first; now 2 exact, 2 ambiguous.
  2 exact ones are right. **1 was wrong:** a bare group name, in a notice won by a sister company in a third country, equals a stored legal name that is only
  the group name with a country in brackets. Brackets are dropped and neither side states a form, so the rule says "same".
  It is now ambiguous; both right exact matches remain. The replay was repeated with the final rule: the table is unchanged.
- **Won or lost by name, on the stored notice files of the 33 awards:** 2 of the 17 won are found by name (0 before), none is judged wrongly; the rest is not known.
- **National contracts of TENDER-715, names only:** the sister company gets 0 of 4, and the 57 right contracts also get 0, before and now: the
  stored legal names do not include the ones that run looked up by hand.

## Limits
- 2 of the 12 legal names state no legal form, so they never credit a contract by name. One is the brand name above: before a source without
  identifiers is imported, the registered name should replace it in the store. A stored provider name without a form behaves as before.
- A name match sees only the first winner name of a notice; 308 of 920 stored notices have more than one spelling or winner.
