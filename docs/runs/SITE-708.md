# SITE-708: stored pages of an excluded domain stay out of `screen`, `understand` and `assess` (round 708 / A2)

> Replaced: by the ruling of 2026-12-13 stored pages of an excluded site stay in use and `site-purge` is gone, see SITE-721.md.

Base 4dd9da3. Aggregates only (D-003), 0 USD, no model call, no site opened.
**Result, on a copy of a real store with fake models: of the prompts of the three commands, 58 carried text of the excluded pages without
the exclusion and none with it. Retrieval rows of excluded chunks: 180 without, 0 with. A pack that excludes nothing has the same keys as before.**

## How

- One seam: `latest_snapshot_ids` (`core/snapshot_store.py`), through which all three commands select pages. While one of them runs,
  the snapshots whose `url` or `final_url` is on an excluded domain are treated as not stored. An older page of the same address counts again.
- The addresses (with `--entity`, of that entity) are read once, streamed, without text; stderr counts those excluded, without names.
- Keys: the page part of every key is computed without the excluded pages, so a result that rested on one has another key. An entity
  without such pages keeps its keys, also when the pack gains an exclusion. Values of the base are fixed in `tests/test_excluded_stored.py`.
- Two cases where the key alone was not enough are run again: a unit from before SD-04, and a key done once before the excluded page came.
- `assess --staged` puts the brief into the prompt. A brief that may rest on an excluded page is refused: exit 2, or with `--all`
  `skipped brief-with-excluded-pages`. `understand` rebuilds it. A brief from before the page was stored stays in use.
- An entity with excluded pages only: `skipped`, no row, no work unit, no silent verdict.
- `candidates-load` without `--scope` exits 2 (`Missing option '--scope'`). No script called it; two test files did.

## Every command that reads stored page text

| Command | State |
| --- | --- |
| `screen`, `understand` (long, map-reduce), `assess` (flat, `--neighbours`, `--staged`, `--batch`, `--all`, hybrid, reranked) | this change |
| `crawl`, `dossier-sources`, `dossier-extract` | SITE-707 |
| `silent-audit`, `attributes-extract`, `attributes-candidates` | left out: not in this assignment. They select through the same seam; each needs one call |
| `presence-extract`, `entity-names` | left out: same; they select by entity, so they also need the filter in their own query |
| `support-check`, `support-review`, `evidence-audit`, `gold-pick` (`--clean` calls a model) | left out: they read the chunks quoted by stored verdicts; those verdicts must go first (`site-purge`) |
| `index` | left out: no `--scope`. It sends every chunk to the embedding service; retrieval in `assess` does not use the excluded ones |
| `digest`, `search`, `snapshot-diff`, `reassess-plan`, `rechunk`, diagnostics in `scripts/` | left out: no model and no verdict, and most have no `--scope` |
| `export`, `offerings-export`, `attributes-export`, `assessments`, `scores`, `scores-export`, `app.binary_review` | left out: they show stored rows and quotes; `site-purge` removes those |
| `capability-map`, `mosaic`, `compare`, `scope-lines` with `--db` | left out: page text only to check whom a document names; `capability-*` belongs to A3 |

## Check on real data

A copy of a store (39 entities with pages) and a private copy of the pack that also excludes two domains: one of two sites of entity A, and the only
site of entity B. Together 60 addresses, 114 snapshots, 776 chunks. Fake models recorded the prompts. A prompt counts when it has an excluded chunk id or a line found on excluded pages only.

| Prompts, and of them with excluded text | Without the exclusion | With it |
| --- | ---: | ---: |
| `screen --rescreen-changed`, all entities | 38, 1 | 37, 0 |
| Entity A: `understand`, `assess` staged, flat and `--batch` | 29, 29 | 28, 0 |
| Entity B: the same | 28, 28 | 0, 0 (skipped, no row) |
| `assess --all --batch`, the rest | 442, 0 | 442, 0 |
| Retrieval rows written, and of them of excluded chunks | 1,557, 180 | 1,446, 0 |

The old brief of A was from before its excluded pages were stored, so it stayed in use; the refusal of a brief is shown by tests only.

## Limits

- Verdicts, briefs and facts already stored from an excluded page stay until `site-purge`; exports still show them.
- The excluded ids are written into the SQL. Tested with 35,000 for one entity; SQLite limits a statement to about 1 MB.
- After a change of options, an entity with excluded pages may be assessed once more than needed.
- PostgreSQL was not run. The excluded pages are listed when the command starts; one that another process stores after that is not filtered.
