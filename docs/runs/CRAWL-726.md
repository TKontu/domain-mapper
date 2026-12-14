# CRAWL-726: the one fresh crawl of the 23 map providers (plan and runbook)

Round 726 / A4, base 604bfba. 0 USD, no model call. Aggregates only (D-003). Terms were read by one LLM, not an expert. The next round adds the results.

**State (2026-12-14, round 728): done, lane `crawl726b` ended with exit code 0. 17 of the 23 providers were asked; 6 were not and keep their held pages. The refresh is docs/runs/M1-CLOSE-1.md.**

## Population
The 23 ids are the provider choices of the round 725 map; all are in the store. Not asked: 3 in `excluded_domains`, 1 in `no_crawl_domains`, and 2 by decision of this crawl:
- **New finding, terms:** the held terms of one provider forbid visitors to use a software tool to extract data from the site, and to copy it or the course brochure. TEXT-724 fetched from it and found no clause. Its site, course site and brochure are left out. The pack lists it in `no_crawl_domains` since 2026-12-14.
- **Second host:** the main site of one provider is in `no_crawl_domains`, because it refused every page. Its other host is not barred, but was not tried, as in CRAWL-718.

## Addresses
| Class, in this order | Planned | Note |
| --- | ---: | --- |
| Held own pages and documents | 672 | asked again |
| Linked, not held | 3,394 | at most 250 new ones per provider, so about 1,400 with the next class |
| Price pages: course entries of one provider | 29 | its terms have no ban |
| Links on newly fetched pages | unknown | one step, within the same limits |

- **Order of the linked ones:** terms, price and time, then service, reference, certificate and course, then the rest; news, study and investor pages, privacy and jobs, and files behind an interface last. Unread terms come before the held pages, so that a ban is seen first.
- **Left out by rule:** search, filter, sort, tag, author, calendar, paging, session and basket addresses; login and account; pages of one person; file types that the reader cannot read. An address that differs only by a tracking key, `www.` or a final slash is one address.
- **Order sites on other domains (2):** robots.txt allows them, but they are script applications without text, with prices only behind an order form, one with a captcha. Stopped there.

## Limits and rules
- 4,000 requests in all, probes, robots.txt and redirects included; small sites first, the rest shared equally. One request at a time, at least 1.1 s between two to a host, more if robots.txt says so.
- A host ends at its first 403, 429 or challenge, also after a restart. New terms that look like a ban stop the provider until someone has read them.
- **Defect of the base, worked around in the private script:** a blank line inside a robots.txt group makes the code lose the `Crawl-delay` after it. The trial site asks for 10 s and got its 12 requests about 1 s apart before this was seen. The lane removes blank lines first. The code needs the fix.
- A held address that now answers with or without `www.` keeps its stored spelling, so that the fresh version replaces the old one; the true address is in the private state file.

## Trial
One provider: 12 requests, 5 of 5 pages stored, none refused. A second one: 2 requests, then stopped and resumed by the lane without asking its first page again. Citation check on that store: 1,728 citations, none lost.

The lane was stopped once after 90 s: two requests had gone out 0.81 and 0.99 s after the one before. Since then the smallest distance is 1.16 s. The restart went on where it was; only the page in flight was asked twice.

## Check and resume
```sh
python3 scripts/lanes.py status | grep crawl726b
# start again after a stop; fetched addresses are not asked again. `start` takes a dead lane as it is.
# A blocked one (exit code not 0) first needs its reason read, `lanes.py recorded LANE --note REASON`, then a start under a new lane name.
python3 scripts/lanes.py start crawl726b --cwd WORKTREE --cmd /work/domain-mapper/.agent-runs/726/live/crawl/lane.sh
```
The worktree must stay until the lane has ended. The lane then parses PDFs without a text layer under a `mineru` lease, checks every citation (exit 4 if one is lost) and makes the dry run.

## Fetching (ended 2026-12-14)
2,621 of at most 4,000 requests, probes included. Of the 17 providers 16 are done and 1 answered 403 and was left alone.

| Addresses | Count |
| --- | ---: |
| Stored with text | 2,285 |
| Stored, no text yet (13 documents, for MinerU) | 13 |
| Same page as another | 73 |
| Gone | 76 |
| Barred by robots.txt | 10 |
| Not usable | 7 |
| Refused | 4 |

- **Stopped once:** before its second pass the lane `crawl726` refused to go on, because the private pack had changed since the plan. The one change was the ban that this crawl already kept, so the check was updated and the crawl went on as `crawl726b`.
- **Terms rule:** it stopped 2 providers, both wrongly: a privacy text ("no solely automated decision-making") and a cookie text ("cookies do not store" personal data). One LLM read every match on both pages and released them.

## After the crawl (round 728)
| Check | Result |
| --- | ---: |
| Documents without a text layer | 13, the PDF step ended without an error |
| Citations checked | 1,728, none lost |
| Quote in the fresh version of its page | 1,444 |
| Page not fetched again | 205 |
| Quote stale already before this crawl | 42 |
| Quote newly stale: the fresh version does not have it | 37 |
| Providers with other text | 17 |
| Stale profiles, of 21 | 16 |

- **One provider's text halved** (340,472 to 162,932 characters). Compared by sentence: what went is cookie banner and map widget text, no content seen lost.
- Pages that are gone or moved keep their old text; `citations-stale.tsv` lists the quotes that a fresh version no longer has.

Private: `.agent-runs/726/live/crawl/` (`store.sqlite`, `state.sqlite`, `plan.tsv`, `left-out.tsv`, `requests.jsonl`, `robots.jsonl`).
