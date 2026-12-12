# DOSSIER-571: entity dossier stage 2 (extraction, quote grounding, judge, m1 render)

Round 571 lane A7, 2026-12-08. Op r566 dossier, stage 2. D-003: counts and commands only; no
entity names or domains.

## What was built

`landscape dossier-extract` and `landscape dossier-render` (`core/dossier_extract.py`, `app/cli.py`).

1. Input: the stage-1 bundle of each entity (`<id>/pages.jsonl`, DOSSIER-569). Pages are packed
   priority first (URL matches a scope `priority_links` term), then in bundle order, up to
   `--input-cap` estimated tokens (default 100k). A page that does not fit is skipped.
2. One extractor call per entity (`DM_EXTRACTOR_MODEL`) returns business model items and service
   items. Each item has a statement, a verbatim quote and the number of the page it quotes. At most
   15 items per list. (Since PPC-697 the default is one call per 8 pages; `--pages-per-call 0` gives
   the single call described here, and the estimate counts 4 judge calls per extractor call.)
3. Grounding is mechanical: the quote must match the cited page text at tier 1 or 2 of
   `core.grounding.ground_and_locate` (exact or punctuation-normalised). Otherwise the item is
   dropped and counted.
4. A judge of another family (`DM_JUDGE_MODEL`, `model_routing.check_independence`) accepts or
   rejects each grounded item against its quote, in batches of 8. An unjudged item is not accepted.
5. Stored per item (`items.jsonl`, private): kind, statement, quote, page URL, retrieval UTC,
   page sha256, extractor model, grounding method, judge verdict, judge model and reason.
6. The estimate prints before any model call. The command exits 2 if the estimate is above
   `--max-usd` (default 6). (Since EST-698 it prints an expected cost next to this upper bound and
   exits 2 only if the expected cost times a margin of 1.12 is above `--max-usd`.) Both
   clients share one `RunSpend` and are hard-capped by `BudgetedLLM` at `--max-usd`.
7. `dossier-render` puts a "Business model & services" section into each `<id>-*.html` entity
   page. It renders only accepted, grounded items. A re-run replaces the section.

Offline tests: `tests/test_dossier_extract.py` (fake LLM: extraction, grounding, judge, batching,
error paths, packing, estimate gate, render).

## Page cap decision

The 40-page cap was kept. Stage 1 recorded sitemap URL counts only up to cap + 1 for the
15 capped entities, so a higher-cap re-estimate cannot be computed from stage-1 data without a new
live crawl. Under the rule "raise only if the re-estimate stays under 2 USD", the cap stays.
Recorded estimate at the cap: 4.73 USD upper bound (below), 1.77 USD actual.

## Run

On a copy of `.agent-runs/569/a1/m1.sqlite` in `.agent-runs/571/a7/` (gitignored).
Extractor `deepseek/deepseek-v4-flash`, judge `minimax/MiniMax-M3.1-Flash`. Rates from
`DM_MODEL_RATES`: 0.5/2 and 2/10 USD per Mtok in/out.

```sh
uv run landscape dossier-extract --scope scopes/<private> \
  --bundles .agent-runs/569/a1/bundles --out .agent-runs/571/a7/out --judge-max-tokens 8000
uv run landscape dossier-render --items .agent-runs/571/a7/out/items.jsonl \
  --pages <scope worktree>/review/m1/pages
```

Estimate printed before the run: 4.7319 USD upper bound. It assumes 16k extractor output and
2 judge calls of 8k output per entity.

| Measure | Value |
| --- | --- |
| entities | 22 |
| items proposed | 513 (0 malformed) |
| items grounded | 501 (12 dropped: quote not in cited page) |
| items judge-accepted (rendered) | 380 |
| entities with ≥1 accepted item | 22 of 22 |
| per entity: accepted min / median / max | 7 / 16.5 / 23 (proposed 7 / 24 / 29) |
| entities over the input cap | 1 (2 pages left out by priority packing) |
| judge batches failed (truncated at 8k output) | 1 (its items stay unjudged, not rendered) |
| model calls (main run) | 93 (1 error) |
| tokens in / out (main run, from `llm_call`) | 742,453 / 220,321 |
| actual USD, main run | 1.7656 |
| actual USD, lane total (incl. 3 smoke runs) | 1.9955 |

Smoke findings: Kimi k2.6 and MiniMax both sometimes used a whole 4-8k output budget, probably on
reasoning, and truncated. Judging in batches of 8 kept this to 1 truncated batch in the main run.
DeepSeek once truncated at 8k output, so the extractor limit is 16k.

## Residuals

- 1 judge batch truncated. Its items are unjudged and not rendered. A re-run of that one entity
  would recover them.
- The judge checks quote-to-statement support only. It does not check freshness or whether a
  service is still offered.
- Token counts in the estimate are a heuristic (`ceil(chars / 4)`).
- Private scope PR (review/m1 entity pages) is open; the loop manager merges it.
