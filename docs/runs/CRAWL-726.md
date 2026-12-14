# CRAWL-726: the one fresh crawl of the 23 map providers (plan and runbook)

Round 726 / A4, base 604bfba. 0 USD, no model call. Aggregates only (D-003). Terms were read by one LLM, not an expert. The next round adds the results.

**State: the crawl runs as lane `crawl726` on a private store copy. 17 of the 23 providers are asked; 6 are not and keep their held pages.**

## Population
The 23 ids are the provider choices of the round 725 map; all are in the store. Not asked: 3 in `excluded_domains`, 1 in `no_crawl_domains`, and 2 by decision of this crawl:
- **New finding, terms:** the held terms of one provider forbid visitors to use a software tool to extract data from the site, and to copy it or the course brochure. TEXT-724 fetched from it and found no clause. Its site, course site and brochure are left out. **The pack should list it in `no_crawl_domains`.**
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
python3 scripts/lanes.py status | grep crawl726
# start again after a stop; fetched addresses are not asked again. `start` takes a dead lane as it is.
# A blocked one (exit code not 0) first needs its reason read, `lanes.py recorded crawl726 --note REASON`, and its old tab closed.
python3 scripts/lanes.py start crawl726 --cwd WORKTREE --cmd /work/domain-mapper/.agent-runs/726/live/crawl/lane.sh
```
The worktree must stay until the lane has ended. The lane then parses PDFs without a text layer under a `mineru` lease, checks every citation (exit 4 if one is lost) and makes the dry run.

## Next round
1. Read `summary.txt`, `terms-hits.jsonl` (a provider stopped by its terms) and `dryrun.txt`, all private. Add the figures here.
2. Refresh under 6 USD in all. If the upper cost is above that: first profiles and answers, then the price and time search, then the answer judge, each against the money left. The items and labels of the map come last, only for providers with changed text, or are left out.
3. Pages that are gone or moved keep their old text; `citations-stale.tsv` lists the quotes that a fresh version no longer has.

Private: `.agent-runs/726/live/crawl/` (`store.sqlite`, `state.sqlite`, `plan.tsv`, `left-out.tsv`, `requests.jsonl`, `robots.jsonl`).
