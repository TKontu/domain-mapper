# COLUMNS-732 (c): Verified 19-topic capability map delivery

Round 758, main `1342e4e` (rendered at base `e9be912`). 0 USD for rendering and publication (total paid spend across all 23 providers in rounds 755–757: **2.8407 USD**, under the 6.00 USD/run cap). Aggregates only (D-003); rendered static pages stay under `.agent-runs/758/c/site/` and are served on the review hub as `domain-mapper-topics` (`--kind review`), replacing the unverified preview `domain-mapper-topic-preview` (marked `done`). **All model verdicts are LLM-built (no expert judgment).**

## Inputs & verification basis

- **Extraction (`assess --extractor-model`, rounds 755–756):** `deepseek-v4-flash` over the 19 adopted buyer-question topics (`rubric_version: 0.0.2-topics19`) across the 21 mapped entities with an M1 brief (`0.4586 USD` trial on 2 providers + `0.7437 USD` remaining-21 extraction).
- **Independent judge verification (`support-check`, rounds 755–757):** `MiniMax-M3.1-Flash` (`max_tokens: 4096`), 234/234 calls ok on the combined 21-entity store, **0 errors, 0 unchecked** (`1.6384 USD` remaining-21 judge batches; `2.8407 USD` total across all 23 providers).
- **Subsidiary separation (operator feedback 2026-12-16, private pack PR #37):** the calibration-only subsidiary is marked calibration-only in the provider list and kept in `--unit-rows` so all 14 parent-group claims remain withheld (`unit_group_evidence`, 0 published cells).
- **Two entities without M1 brief:** included via `--providers-json` so all 23 providers appear on the map (blank on model cells; operator statements preserved).
- **CLI:** `uv run landscape topic-map --topics-json .agent-runs/751/preview/topics-19.json --rows-json .agent-runs/758/c/rows.jsonl --providers-json .agent-runs/758/c/providers.json --row-filter-topic <gate-topic> --title "Verified 19-Topic Capability Map (COLUMNS-732)" --banner "..." --out .agent-runs/758/c/site`

## Observed aggregates (`fill.json` & export counts)

| Metric | Count | Share / note |
| --- | ---: | --- |
| Providers on map | 23 | 28 HTML pages rendered (overview, matrix, compare, method + 23 entity pages + index) |
| Topics on map | 19 | 4 custom categories |
| Total cells | 437 | 23 × 19 |
| Published (judge-verified) | 75 | 17.2% (`unverified_llm: false`) |
| Operator statements | 4 | 0.9% (preserved from preview) |
| Total filled cells | 79 | 18.1% (vs 99 / 22.7% unverified LLM preview) |
| Blank / withheld / n/a | 358 | 81.9% (includes 19 refuted, 14 `unit_group_evidence`, 5 unsure, 269 n/a, plus 2 unbriefed entities) |
| Core providers (gate topic filled) | 3 | 20/57 cells filled (35.1%) |

- Verification banner (`class="banner"`) and client-side topic row filter (`#rs-topic-filter`) verified present on `index.html`, `capability-map.html`, `capability-matrix.html`, `compare.html`, and `method.html`.
- Review hub: `domain-mapper-topics` (`--kind review`); `domain-mapper-topic-preview` marked `done`.

## Next

- `COLUMNS-732` is closed. Per operator ruling `M1-CLOSE-3` (2026-12-16), work now shifts to **M2** (discovering more real core providers).
