# DOSSIER-569: entity dossier stage 1 (sources, token report, cost estimate)

Round 569 lane A1, base e901260, 2026-12-08. Op r566 dossier, stage 1. **No model calls, 0 USD.**
D-003: aggregates only; no entity names or domains.

## What was built

`landscape dossier-sources` (`app/dossier_sources.py`, `core/dossier.py`). Per entity of a status
(default `in_scope`):

1. Pages already in the store: latest snapshot per URL, text rebuilt from its chunks. Reused from the
   crawl: HTML-to-Markdown, PDF text layer and entity boilerplate removal.
2. Live own-site sitemap pages not yet stored. Sitemaps come from robots.txt `Sitemap:` lines, else
   `/sitemap.xml` or `/sitemap_index.xml`, following one index level with at most 5 child sitemaps.
   Pages matching a scope `priority_links` term come first. Consent, login and job links are dropped.
   robots.txt is respected, one request at a time per host (1 s minimum, or the `Crawl-delay`).
   HTML goes through Firecrawl; PDFs are fetched directly and their text layer is read.
3. Each page is cleaned (`core.content_cleaner` structural junk plus `core.page_boilerplate` blocks)
   and deduplicated within the entity: exact match, near match (64-bit simhash over word 5-shingles,
   distance ≤ 3), and blocks already emitted.
4. Output: `<id>/pages.jsonl` holds url, retrieved UTC, sha256, kind, origin, tokens before/after
   and the cleaned text. `<id>/bundle.md` is the dossier input. `entities.jsonl` and `report.json`
   are written alongside. Pages stream to disk.

Premise found: core crawl had no sitemap support (added here). PDF text and boilerplate removal
existed and are reused. Only 227 of 521 in-scope raw bodies are present in the raw store, but the
chunk text covers 513 snapshots, so stored pages are rebuilt from chunks.

## Run

On a copy of `.agent-runs/560/a2/m1.sqlite` in `.agent-runs/569/a1/` (gitignored). Page cap: 40
per entity.

```sh
DM_DATABASE_URL=sqlite+pysqlite:///.agent-runs/569/a1/m1.sqlite \
  uv run landscape dossier-sources --scope scopes/<private> --out .agent-runs/569/a1/bundles --page-cap 40
```

| Measure | Value |
| --- | --- |
| entities (in_scope) | 22 |
| pages kept in bundles | 643 (692 emitted: 268 stored + 424 live from sitemaps; minus 49 duplicates dropped) |
| PDFs | 35 (counted among emitted pages, includes dropped ones) |
| duplicate pages dropped | 49 |
| failed fetches / robots-skipped | 1 / 7 (robots-skipped not recorded in report.json; unverified) |
| entities capped at 40 pages | 15 |
| entities without usable sitemap pages | 7 (stored pages only) |
| tokens before cleaning | 997,599 |
| tokens after cleaning and dedupe | 624,733 (−37 %) |
| tokens per entity after: min / median / p90 / max | 1,500 / 25,789 / 43,584 / 105,029 |
| entities over the 100k input cap | 1 (truncated to 100k in the estimate) |

Tokens are a heuristic: `ceil(chars / 4)`, with no tokenizer.

## Cost estimate for the dossier pass

One pass per entity on `deepseek-v4-flash` (non-Anthropic cloud model). Price: 0.5 / 2.0 USD per
Mtok in/out, the configured `DM_MODEL_RATES` as recorded in docs/runs/M1-05.md (2026-12-07), set at
or above list price. Per entity: input = min(tokens, 100k) + 2k prompt; output = 8k.

**Estimate: 0.68 USD for 22 entities** (input ≈ 0.33 USD for 0.66 Mtok, output ≈ 0.35 USD for 22 × 8k).
Spend in this lane: 0.

## Residuals

- Token counts are heuristic; the real tokenizer may differ by ±20 %.
- 15 of 22 entities hit the 40-page cap; a higher cap would raise tokens for those.
- 1 entity is above 100k tokens after cleaning and needs truncation or a priority order.
- Near-duplicate detection is per entity only; boilerplate repeated across entities stays.
