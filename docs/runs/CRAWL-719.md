# CRAWL-719: a site that refuses is left alone (round 720 / A1)

Base 928ba8c. Offline, 0 USD, no request sent. Aggregates only (D-003).

**Result: the first refusal of a host ends it for the rest of the run, and a pack can name sites that are never asked again while their stored pages stay in use.**
In the tests a refusing host gets one request where it got one per known address before. Not yet seen on a live site.

## A refusal ends the host
| Question | Choice |
| --- | --- |
| What is a refusal | 403, 429, or a challenge page. A 404 or 5xx is not |
| Where it counts | pages, documents, sitemaps and robots.txt, in `crawl`, `crawl --url` and `dossier-sources` |
| robots.txt with 403 or 429 | ends the host. Before, a 403 there meant "no rules", as RFC 9309 says; certificate sources keep that reading |
| What is one host | the name with and without `www.`, any scheme or port. Another subdomain is another host |
| After a redirect | the host that answered ends, not the one that redirected to it |
| 429 | never retried. A later run with the same settings does not ask again either, since the entity counts as crawled |
| Remaining addresses | printed as `skipped <url> not asked: <reason>`; totals on stderr, for `dossier-sources` also in `report.json` |

- **Page service:** it follows redirects itself, so the address asked for is ended as well. Its own 429 could be the site's, so the host ends too, but the run counts as failed and the entity is tried again in the next run.
- **Challenge pages** need a technical mark of one of six protection services, in a script or an element, and at most 1,000 bytes of text. Words alone never match.
- **Check on stored pages:** of 1,404 stored pages none matches, also not the 59 that carry a trace of one of these services.

## `no_crawl_domains`
Same shape and checks as `excluded_domains`. A domain in both lists, or below an excluded one, is refused.

| | `excluded_domains` | `no_crawl_domains` |
| --- | --- | --- |
| Requests, robots.txt and redirect targets included | none | none |
| Stored pages, `site-purge`, export, map, candidates | left out or removed | no effect |

The register readers now send `register-reader/1.0 (automated)`. The lines for the private pack are written, not committed.

## Limits
- **Not recognised by the direct client:** a challenge sent with a 5xx status, or as HTML in place of a PDF. The client drops those bodies before the check; `adapters/document_fetcher.py` was outside this item.
- **Page service and redirects:** a page that redirects to a barred site is dropped and its host ended, but the service has then asked the barred site once.
- The challenge marks come from knowledge of these services, not from a live page.
- `scripts/robots_diagnose.py`, a manual tool, reads neither list and would ask for robots.txt.

Callers: `_Crawler` and `_live_dossier_web` in `app/cli.py` use `FetchBarred`, `RefusedHosts`, `RefusalFetcher` and `refusal`; `RobotsPolicy` and `RefusalFetcher` use `challenge_mark`. Per run: one entry per refusing host.
Premises: all three held. Tests: `tests/test_refused_sites.py`; its refusal cases were run on the base first and failed.
