# SITE-709: stored pages of an excluded domain reach no model and no embedding service (round 709 / A2)

> Replaced: by the ruling of 2026-12-13 stored pages of an excluded site stay in use and `site-purge` is gone, see SITE-721.md.

Base dde1db3. Aggregates only (D-003), 0 USD, no model call, no site opened.
**Result, on a copy of a real store with fake models: 89 prompts and 558 embedding inputs carried text found only on excluded pages
without the exclusion, none with it. A pack that excludes nothing has the same output, prompts and keys; only `index` has a new required option.**

## How

- The pages are hidden through the seam of SITE-708 (`hide_snapshots`); `presence-extract`, `entity-names`, `rechunk` and `index` got the filter in their own query.
- **`index` now requires `--scope`** (without it exit 2, as `candidates-load`). An optional one would still send everything when it is forgotten;
  no script calls `index`. It embeds every chunk of the store, of all scopes, except those on domains this pack excludes.
- Stored verdicts: `support-check` and `gold-pick` leave out the **whole cell** when one of its quotes is from an excluded page. Judged on the
  remaining quotes, such a cell could be stored as refuted. It is in no verdict count, also when it was judged before; stderr counts it and names `site-purge`.
- An entity with excluded pages only gets no row, no name flag and no work unit; `silent-audit` leaves its cells out instead of counting `no_evidence`.
- The key of `presence-extract` has the hidden snapshot ids when there are any: chunk count and highest id alone do not tell which pages were read.

## Every command that reads stored page text

| Command | State |
| --- | --- |
| `silent-audit`, `attributes-extract`, `attributes-candidates`, `presence-extract`, `entity-names`, `index`, `support-check`, `gold-pick` (with and without `--clean`) | this change |
| `rechunk` | this change; found by the search: it sends stored PDFs to the MinerU parsing service |
| `screen`, `understand`, `assess` | SITE-708 |
| `crawl`, `dossier-sources`, `dossier-extract` | SITE-707 |
| `capability-*` | left out: excluded from this assignment |
| `support-review`, `evidence-audit` | left out: they call no model; they write a sheet or report with stored quotes, which `site-purge` removes |
| `digest`, `search`, `snapshot-diff`, `reassess-plan`, exports, pages, `app.binary_review` | left out: no model; display |
| `scripts/phrase_recheck.py --embed` | left out: an offline diagnostic with a model in its own process; other scripts send page text only through the commands above |

## Check on real data

The store copy and the two excluded domains of SITE-708: 60 addresses, 114 snapshots, 776 chunks, of two entities. Changed on the copies only: all silent
cells under one run, old judge answers removed, both entities in scope, two test attributes. An input counts when it has an excluded chunk id or a line found on excluded pages only.

| Sent, and of it with excluded text | Without the exclusion | With it |
| --- | ---: | ---: |
| `silent-audit` prompts | 731, 71 | 684, 0 |
| `attributes-extract --all` prompts | 38, 4 | 35, 0 |
| `support-check` prompts | 132, 11 | 121, 0 |
| `gold-pick --clean` prompts | 59, 3 | 56, 0 |
| `index` embedding inputs | 6,752, 558 | 5,976, 0 |
| Excluded chunks embedded; cited by `presence-extract`; listed by `attributes-candidates` | 776; 2; 4 | 0; 0; 0 |
| Raw pages opened by `entity-names`; by `rechunk --dry-run`, its refusal of quoted entities switched off | 80; 114 | 0; 0 |

## Limits

- What earlier runs stored stays until `site-purge`: embeddings, attribute values, presences. A name that `entity-names` took from an excluded page stays even then, and prompts show it.
- The other quotes of a cell left out are not judged until `site-purge` has run.
- In a store with several scopes, `index` applies only the exclusions of the pack it is given.
- PostgreSQL, a real model and a real MinerU were not run. A page that another process stores after the start is not filtered.
