# CERT-715: certificate databases that may be searched, asked once (round 714 / A2)

Base c6393ee. Aggregates only (D-003), 0 USD, no model call through project keys. Terms and hits were read by an LLM on 2026-12-13: LLM-built, not legal advice.
**Result: 3 of the 23 map providers are listed with a certificate of their own, 7 certificates in all, every one in one certifier's search. A fact column needs 7 of 23, so receipts alone do not carry one.**
**The holder is right for 7 of 7 final matches (95% interval 65-100%), but no source shows an end date: "valid today" is confirmed for 0 of 7.** The latest issue dates are 7 to 18 months old.

## Which of the 8 unclear sources qualify

Rule frozen before the first page was opened (sha256 `5342f1ac...`, 06:41:04 UTC): only an explicit ban, a refusal, a login or an unreadable robots.txt disqualifies.

| Source, by role (numbers as in CERT-713) | Verdict | Search without a person |
| --- | --- | --- |
| Certifier 6 | qualifies, terms silent | yes, two searches: national and worldwide |
| Certifier 7 | qualifies, no terms found on the search host | yes |
| EU register of an environmental scheme | qualifies, open licence | yes, the whole register is one answer |
| One of certifiers 2 and 5 | qualifies, terms silent | no, a person answers; left |
| The other of certifiers 2 and 5 | out: use beyond own non-commercial extracts is prohibited | none found |
| Certifier 8 | out: storing needs written consent | not used |
| Certifiers 9 and 11 | out: refused automated reading again, second and last try today | not used |

- **For the operator:** certifier 7's main site refuses automated reading, while its separate search host answers normally. I counted the search host on its own. It gave no hit, so dropping it costs nothing.

## The live run

33 names of 23 providers, one receipt per lookup. 103 requests: 34, 34, 33 and 2 per search, at least 2 s apart; no refusal.

| Outcome per provider | National search of certifier 6 | Worldwide search of certifier 6 | Certifier 7 | EU register |
| --- | ---: | ---: | ---: | ---: |
| Found | 3 | 0 | 0 | 0 |
| Only names that are near | 1 | 3 | 0 | 0 |
| Not found in this source | 19 | 20 | 23 | 23 |

- **One false match, then a stricter rule:** the first version gave 8 matches, 7 right (88%, interval 53-98%). The wrong one was a company with the same name and another legal form, in another country. Such a pair is now ambiguous.
  The table is the stored answers read again with that rule, without new requests. The rule was made after seeing the error, so 7 of 7 is not an independent test.
- **All near names were read:** none is the provider on the map.
- **The 3 providers are new:** none of the 5 that state a certificate on their own pages (CERT-713) is listed in any of these searches. Own claims and receipts together give 8 of 23, but they are different kinds of proof; no column was added.
- **"Not found" proves nothing:** each source lists only its own certificates.

## What was built

`landscape certificate-lookup`: a dry run unless `--live`; sources are declared in the private pack (adapter `certificate_search`), no schema change. It checks robots.txt at run time, stops a source at the first refusal or changed layout, and stores no contact persons.

## Left open

- The pack entries are a proposal in the private output; they are not in the pack. Nothing is written to the database.
- An end date needs the certificate itself or the certifier. One certifier's contract terms (PDF) were not opened.

Private, in `.agent-runs/714/live/certs/`: `catalogue.md` (names, quotes, URLs), `verdict-rule.md`, `sources-proposal.yaml`, `run1/` (receipts and answers), `replay1/` (final outcomes).
