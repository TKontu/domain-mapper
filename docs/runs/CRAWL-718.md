# CRAWL-718: an honest client by default, and what the 23 map providers allow (round 719 / A1)

Base fa22d43. Aggregates only (D-003). Readings of terms are by one LLM: no expert, no legal advice. 0 USD, no model call through project keys.

**Result: page crawls now name the client. Of the 23 map providers, 3 have terms that bar our use (1 of them already excluded by the ruling of 2026-12-12), and 2 refuse the named client with 403. Robots.txt bars none.**
**Neither provider was gained by the new crawl:** one refused all 40 addresses, the other is the one already excluded. Neither may get 'not disclosed'. No store was purged and the map is unchanged.

## Robots rules and terms
The rule was written and hashed before the first page: only an explicit ban is a ban. Robots.txt was asked live on 2026-12-13 for every own host of 22 providers (the excluded one was not asked); terms come from stored pages of 2026-12-11 or one live page.

| Outcome | Providers |
| --- | ---: |
| Terms bar copying, storing or any use but a personal or non-commercial one | 3 |
| Refusal, 403 (one for robots.txt, one for every page) | 2 |
| Unclear: "personal use only", but copying is allowed in the same paragraph | 1 |
| Terms page not readable, robots.txt disallows it | 1 |
| Terms read, no ban | 1 |
| No terms about the site's content found (3 of them have terms of sale only) | 15 |

- **The weakest ban** limits use and "reproduction" to personal, non-commercial or educational use; it does not say "copy" or "store".
- **The site that refuses every page** also reserves its rights in robots.txt: no AI training; feeding models is not named, which by its own words is neither granted nor forbidden.
- Only these two sites were seen refusing. Of the 20 others only robots.txt was asked, and of 4 of them one or two pages; nothing else was tried.

## What rests on these sites
Measured on copies with `site-purge`; the map from the unchanged copy is identical, file for file, to the round 716 one.

| Without the own sites of | Addresses | Accepted facts | Cells lost | Comparable map: value or listed / checked, not listed / blank | Provider rows | Columns that fall below 2 providers |
| --- | ---: | ---: | ---: | --- | ---: | ---: |
| nobody (today) | | | | 303 / 15 / 832 of 1,150 | 23 | |
| robots ban (0) | 0 | 0 | 0 | unchanged | 23 | 0 |
| terms ban (3) | 54 | 110 | 13 | 290 / 15 / 773 of 1,078 | 22 | 1 |
| refusal, only the refusing hosts (2) | 85 | 94 | 18 | 285 / 15 / 778 of 1,078 | 22 | 1 |
| both | 139 | 204 | 29 | 274 / 15 / 740 of 1,029 | 21 | 1 |
| the unclear one (1), alone | 45 | 95 | 19 | 284 / 15 / 801 of 1,100 | 22 | 0 |

- Whole map, same order: 344 / 134 / 1,063 of 1,541 today; terms ban 331 / 134 / 987; refusal 326 / 134 / 992; both 315 / 134 / 937; unclear 325 / 134 / 1,015.
- **The blank count falls only because rows and the column go.** A provider without any other fact loses its row; the ruling of 2026-12-12 kept one on register evidence, so a purge needs the same decision. The row that goes with the terms ban is empty today.
- **The terms ban rests on one provider:** 106 facts, 4 price or time statements and 12 of the 13 cells; 5 more of its cells then rest on the accreditation register. The second one has 9 addresses and no fact, the third no page of its own.
- **The site that refuses every page carries no fact:** its 40 stored addresses are the repeated start page. That provider's 45 facts come from its second host, which was asked for robots.txt only. Without that host too, refusal alone would give 270 / 15 / 727 of 1,012 and 4 columns less.

## The new crawl
- **Entity 21:** 41 requests, about 1 s apart: robots.txt allowed, then 403 for the start page and all 39 known addresses. 0 pages, 0 characters, 0 of the 39 readable. Nothing was joined, the store copy has the same pages as before. The page service was not used. Its second host was not tried instead, since that would go around the refusal.
- **Entity 19:** not crawled, its terms bar it.

## Code: who the site sees

| Path that fetches web pages | Before | Now |
| --- | --- | --- |
| `crawl`, entity pages; a later crawl of the same entity | page service, a browser's name | names the client |
| `crawl --url` | page service | names the client |
| `dossier-sources`, live pages | page service | names the client |
| Documents (both commands), robots.txt, sitemaps | named the client and the project | names the client |

- **`--page-service "REASON"`** is the only way to the page service. An empty reason is refused. It is printed on stderr; a run row has no free field, so only `dossier-sources` also keeps it, in `report.json`.
- **`--direct` stays** as an option without effect, so that written commands still run.
- **The name is `research-crawler/1.0`**, in robots.txt and in requests. A rule for the old token no longer reaches us; rules for "crawler", "research" or "research-crawler" now do, because names are matched by part. None of the 22 providers' files names either token.
- Redirects of pages are asked of robots.txt first, also in `--url` and `dossier-sources`. A character set that only the page itself names is now used; the page service had converted it before.

## Open
- **The crawler does not stop at a refusal:** after the first 403 it asked the other 39 addresses once each. It should end a site there.
- Three register API readers still send the project name; they are outside this item.
- Pages built by scripts give little text now. Whether the 403 is for the name or for something else was not tested.
- For the planner: purge or keep the stored text of the two newly barred providers, of the two that refuse, and how to treat the unclear one, which belongs to the same group as a barred one.

Premises: all three held. Private, in `.agent-runs/719/live/crawl/`: rule with sha256, `providers-private.md` with quotes, addresses and dates, request logs, what-if maps.
