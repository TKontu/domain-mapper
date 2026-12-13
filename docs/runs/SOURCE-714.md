# SOURCE-714: which held-back sources may be queried (round 716 / A3)

Base 11d6337. Aggregates only (D-003), 0 USD, no model call through project keys. Terms were read by an LLM on 2026-12-13: LLM-built, not legal advice.
**Result: 15 of 35 sources may be queried, but none is worth building now. None of them is shown to fill a new cell for the 23 map providers; the rule needs 3.**
**The best gain lies in a source that needs a free key: a neighbouring country's statistics register, up to 14 blank fact cells for 3 providers. Its adapter already exists. The operator must sign up and accept its terms.**

## Verdicts
Verdict and ranking rules were hashed before the first page was opened (`4097687b...`, `dfc94fc2...`, 09:07:40 UTC). Sources judged in CERT-715 and TENDER-715 were taken over.

| Sources, by role | May be queried | Open, operator | Banned | Refuses | Unreadable | Needs a key |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Accreditation registers of seven other countries | 3 | 2 | 2 | | | |
| Registers of experts, person level | 6 | | 1 | | 1 | |
| Associations, their magazine and federations | 1 | 1 | 2 | | 1 | |
| Trade fair list and industry directory | 2 | | | | | |
| National notice services | 3 | | | | | |
| Business directories | | | 3 | 1 | | |
| Certificate sites, all run by one barred provider | | | 3 | | | |
| Company and tax-number registers | | | 1 | 1 | | 1 |
| **Total: 35** | **15** | **3** | **12** | **2** | **2** | **1** |

- **No terms were found for 10 of the 15.** Two have an open licence, one has terms that are silent, and two are script pages without readable text. The catalogue says what was looked at.
- **The trade association of UNIT-700 is banned:** its terms forbid use of the content "in a networked computer environment for any purpose". Only one news item is lost.
- **The 3 open ones** limit commercial or personal use. The answer changes no cell today: one lists 4 map providers, by name only; the other two cover countries without a map provider.
- **Person-level registers:** only terms and robots.txt were read. The legitimate-interest note and the scope pack's list of fields are still needed first.

## Expected cells for the 9 others that qualify
- **Seen listed:** 1 provider in the industry directory (140 companies), and 1 at the trade fair (from UNIT-700), whose stated service is already on the map.
- **Could be listed, not credited:** the directory has a page per company. The page of the one provider found was not opened, because one page per source was allowed. Only this could change the result.
- **Accreditation registers:** no map provider belongs to these three countries. **Notice services:** a won contract is not a map column. The one search tried ignored its query, so it shows nothing.

## Proposed todo row
> - [ ] **REG-716** (operator step first; after SOURCE-714) statistics register of the neighbouring country: the operator signs up for the free key and accepts the terms; find the company numbers of 2 providers on their own stored pages (1 is known); one live run of the existing adapter on a store copy, one receipt per lookup; done when at least 3 blank company-fact cells are filled and each is checked against its receipt; 0 USD

## Deviations and limits
- 125 requests to 34 sources, at most 6 each, at least 2 s apart except for redirects. One site asks for 10 s between requests; its first two were about 2 s apart.
- The company register answers with a challenge page under status 200. The helper did not recognise it, so 4 requests went to its two hosts instead of 1. Nothing was solved or bypassed.
- The start pages of the three certificate sites were opened before it was clear who runs them. Their terms lie on the barred site and were not opened.
- Not read: other trade fairs, national member societies, two more expert lists, and company registers of countries without a map provider.

Private, in `.agent-runs/716/live/source/`: `catalogue.md` (names, quotes, URLs, block for the scope catalogue), both rules, `requests.tsv`, `pages/`.
