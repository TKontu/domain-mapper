# SITE-707: excluded domains, and removing what is held from them (round 707 / A1)

> Replaced: by the ruling of 2026-12-13 stored pages of an excluded site stay in use and `site-purge` is gone, see SITE-721.md.

Operator ruling 2026-12-12. Base b80c341. Aggregates only (D-003), 0 USD, no model call, no site opened.
**Result, on copies: after the 36 stored pages and everything derived from them are removed, the private map has the same 308
of 1,104 filled cells. No cell is lost or changed, and every output file is identical. The provider stays with its cells,
which already rested on registers and other sites. The originals are not changed; the planner runs the deletion from the reviewed list.**

## Exclusion

`excluded_domains` in `scope.yaml`: domain, reason, date. It covers subdomains, by whole labels. Refused addresses are counted on
stderr, without names. The entries for the private pack are a patch, not committed.

| Path | Covered by |
| --- | --- |
| `crawl`: `--url`, homepage, priority paths, links, documents | checked before robots.txt and before the fetch; an entity on an excluded domain gets no work unit |
| robots.txt of `crawl` and `dossier-sources`, and its redirects | excluded host never asked; a redirect to one disallows the sender |
| Page redirects (HTML) | final address checked before anything is stored (see Limits) |
| Document and sitemap redirects | target checked before it is requested |
| `dossier-sources`: stored pages, sitemaps, sitemap pages | skipped |
| `dossier-extract` | bundle pages skipped before the prompt; a bundle with no other page is not run |
| `web-search`, `recall`, `candidates-load --scope` | not printed or saved; without `--scope` the last one says that it did not check |

No other command fetches a provider page.

## `landscape site-purge`

A dry run writes a target list (rows per table, sha256 of every input and blob). `--go` takes targets from that list only, and
refuses if an input changed. One transaction per store, foreign keys checked before the commit, then `VACUUM`. The rules are in `app/site_purge.py`.

| Per store (9 stores, all alike) | Removed |
| --- | ---: |
| Pages / chunks | 36 / 164 |
| Assessments / their evidence / retrieval rows | 100 / 12 / 391 |
| Briefs / offerings / page notes / screen results | 5 / 14 / 27 / 3 |
| Work units (not `crawl`) | 53 |

- 2 assessments stay because each carries a confirmed register check: now silent, "no pages", with a neutral rationale. 4 register facts stay.
- 5 export files: 16 rows removed and 2 rewritten in each. Item, label and verdict files held nothing from the pages; they are not written.
- Shared raw store: 34 files. Only 10 belong to the 36 pages; 24 are from older crawls, found through 3 older stores that are only read (`--reference`).
- `run` and `llm_call` rows stay. Checked: they hold times, counts, hashes and fixed error messages, no page text.
- Finished `crawl` units stay, so that a pack without the exclusion does not fetch the pages again.

## Check on the copies

640 sentences (422 from the pages, 218 from texts derived from them) and both domains were searched byte for byte, also in JSON spelling,
in all copied stores, files and raw blobs and in the new map.

- **Sentences: 0 hits.** 87 more sentences also stand on pages of other sites that stay (mostly cookie notices); those were not searched.
- **Domains: 14 files**, of which 9 stores, 4 raw files and 1 page bundle. What is left is the provider's domain and candidate rows, and
  register or third-party pages that give the address of the group. The new map has none.
- A second dry run on the copies finds nothing. The checksums of the originals are unchanged.

## Older data, counted only, for the operator

| Outside the target list | Run directories | Worktrees | Private pack |
| --- | ---: | ---: | ---: |
| Stores with such pages | 200 | 37 | 0 |
| Other files with sentences of the pages or of derived texts | 574 | 382 | 12 |
| Raw files with such sentences, outside the shared raw store | 56 | 0 | 0 |
| Files that only name a domain | 272 | 160 | 6 |

Most of the other files are rendered pages and exports; a few hits may be text that other sites share.

## Limits

- The page fetcher service follows redirects itself. A page that redirects to an excluded domain is dropped, but the service has asked for it.
- `screen`, `understand` and `assess` read what a store holds and do not check the exclusion; a store must be purged first.
- `site-purge` handles SQLite, JSON and JSON Lines, not PostgreSQL, Markdown or HTML.
- The entity, its domain and its 2 candidate rows (search results) stay as the identity of the provider.
- Only the group domains met so far are listed. File system snapshots and backups were not looked at.
