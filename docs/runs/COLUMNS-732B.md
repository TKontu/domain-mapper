# COLUMNS-732 (b): 19-topic preview render

Round 751, main `2356768`. 0 USD: no paid or local model call. Aggregates only (D-003); inputs and rendered pages stay under `.agent-runs/751/preview/` and are served as `domain-mapper-topic-preview` beside the delivered map. **Read by an LLM; not through the answer check; no expert judgment.**

## Command & inputs

- CLI: `uv run landscape topic-map --topics-json .agent-runs/751/preview/topics-19.json --fill-jsonl .agent-runs/751/preview/fill-enriched.jsonl --row-filter-topic <gate-topic> --entity-pages .agent-runs/731/live/m11/map/pages --out .agent-runs/751/preview/site`
- Input basis: 23 mapped providers × 19 adopted buyer-question topics in 4 categories from `.agent-runs/732/a1/fill.jsonl` (437 rows).

## Observed aggregates (`fill.json` & HTML checks)

| Metric | Count | Share / note |
| --- | ---: | --- |
| Providers | 23 | 23 entity pages rendered |
| Topics on map | 19 | 4 custom categories |
| Total cells | 437 | 23 × 19 |
| Known (LLM-read quotes) | 95 | 21.7% |
| Known (operator statements) | 4 | 0.9% (total known: 99 / 22.7%) |
| Mentioned, unclear | 42 | 9.6% |
| Blank / nothing found | 296 | 67.7% |
| Cells with `unverified_llm` notice | 137 | 95 known + 42 unclear |
| Parent-group evidence marks | 29 | `class="pg"` (+ 1 legend) |

- Preview banner (`class="banner"`) present on `capability-map.html`, `capability-matrix.html`, `compare.html`, and all 23 entity pages.
- Client-side topic row filter (`#rs-topic-filter`) present on `capability-map.html` and `capability-matrix.html`.
- Review hub link: `domain-mapper-topic-preview` (`--kind review`, beside `domain-mapper-m1`).

## Residuals

- `app/cli.py::topic_map_cmd` does not yet pass `banner=banner` to `review_site.render_method` (merged in parallel PR #1489); wire in next round.
- Off-map partition (`--off-map-keys` / `--drop-keys`) was unit-tested offline; live preview rendered only the 19 adopted topics.
- Answer + judge verification on all 23 providers (`COLUMNS-732` c) remains next (dry-run + 2-provider trial first, under 6 USD/run cap).
