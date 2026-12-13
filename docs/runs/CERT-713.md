# CERT-713: public databases for management-system certificates (round 713 / A3)

Base 9c6508b. Aggregates only (D-003), 0 USD, no model call through project keys, no provider looked up anywhere. Terms were read by an LLM on 2026-12-13: a reading, not legal advice.
**Result: build nothing. Of 15 sources with certificate data, 0 are allowed for automated use, 7 are barred and 8 are unclear, so the number of independent receipts we can get now is 0.**
**The need is small too: 5 of the 23 map providers state such a certificate on their own pages. A fact column needs 7 of 23, so the column would not appear even if all 5 were confirmed.**

## The rule, frozen before the first source was read

Allowed: the terms were found and read, and neither they nor robots.txt bar automated access. Barred: either bars it. Unclear: terms missing, unreadable, or silent on automated use or on storing the result.
Unclear is an operator decision, never a yes. Rule stored with sha256 `2d232fa9...` at 05:04:51 UTC; first fetch 05:06:06.

## Sources

| Source, by role | Verdict | Why |
| --- | --- | --- |
| International database | barred | robots.txt bars the result pages; subscriber terms ban scraping and automation faster than a human |
| National body A, own database | barred | robots.txt bars the result pages; its terms page refused automated reading, so unread |
| National body B, own database | barred | terms ban repeated and systematic extraction, even of small parts |
| Certifier 1 | barred | robots.txt bars the whole lookup site; copying needs written consent |
| Certifiers 3, 4 and 10 | barred | robots.txt bars the certificate pages (all three); the terms of 3 and 4 also restrict extraction or collection |
| Certifier 6 | unclear | public search, robots.txt open, but the terms say nothing on automated use or storage |
| Certifiers 2 and 5 | unclear | no open directory found, a person answers requests; terms silent on automated use |
| Certifier 7 | unclear | no terms found; its main site refuses automated reading |
| Certifier 8 | unclear | storing content needs written consent; silent on automated access |
| Certifiers 9 and 11 | unclear | the site refuses automated reading; not retried |
| EU register of an environmental scheme | unclear | open reuse licence, but silent on automated access; it does not hold the certificates the providers claim |

- **The earlier note holds, and is now stronger:** the bar is in robots.txt as well as in the subscriber terms. The general terms alone do not mention robots.
- **Licensed access to the international database exists, without a published price** (the page says to contact sales). A free account opens 30 company profiles a year, by hand, for 7 days each.
- **The national bodies of the two countries where most providers are** list the certifiers they accredit. No list of certified companies was found there.
- **A missing hit proves nothing in any of them:** each holds only its own or uploaded certificates, and certifier 6 says so itself.
- Certifiers 1-5 are named in the stored evidence. 6-11 were added by judgment, as active in the providers' countries. Three certifiers named only for sites overseas were not checked.

## What the map providers state today

Population: the 23 providers on the map, all stored page text (store of round 704), keyword search plus one LLM reading. The other 16 may hold certificates that their stored pages do not mention.

| Reading | Providers |
| --- | ---: |
| States a certificate of its own | 5 |
| - names the certifier for the unit on the map, with a number | 1 |
| - names certifiers only for sites in other countries | 1 |
| - names no certifier | 3 |
| Only a vague group statement, not counted | 2 |
| Nothing found | 16 |

- **The map has no column for this.** The store has a quality-certificate question with 3 filled answers of 21. All 3 stand on the provider's own claim, 0 on an independent receipt.
- **Two of the 5 are missed by that question:** both answers say "not stated", although the store now holds the claims, one of them with the certificate itself.
- **One of the 3 filled answers is rated too high:** it names certifiers, but for sites in other countries, not for the unit on the map.

## Receipts each route could give (of the 5)

| Route | Receipts | Effort and condition |
| --- | ---: | --- |
| Any allowed source | 0 | none exists |
| Ask certifier 6 for written permission | 0-4 | one letter, then a small adapter; the certifier of these 4 is unknown |
| Ask certifier 1 for permission, or check its one certificate by hand | 0-1 | one lookup with a known number |
| Licence for the international database | 0-5 | ask for a price; its terms allow republishing with source and date |
| Manual lookup there with the free account | 0-5 | 5 lookups a year; needs registration, and commercial reuse needs written permission |
| Leave it out | 0 | no cost; cells stay marked as the provider's own claim |

**Recommendation:** leave the databases out for now. Cheaper, at 0 USD: ask the stored question again for the 2 missed providers, and fetch the 12 certificate files that one provider
links for its own units, if its robots.txt and terms allow. Such files name certifier, number and validity, but they are the provider's copy, not an independent receipt.

Private, in `.agent-runs/713/live/certs/`: `catalogue.md` (named sources, quotes, URLs), the frozen rule, page copies and scripts.
