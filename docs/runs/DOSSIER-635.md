# DOSSIER-635: entity 14 dossier re-run (r630 split retry check)

Round 635 lane A1, 2026-12-10. Follow-up to DOSSIER-571 (entity 14 had 1 judge batch truncated,
its items unjudged) and r630 (PR #1176: a failed judge batch is retried in halves, down to single
items). D-003: counts and commands only; no entity names or domains.

## Run

At base `385be1a`. Same models and rates as DOSSIER-571 (extractor `deepseek/deepseek-v4-flash`,
judge `minimax/MiniMax-M3.1-Flash`). Database is a copy of the r571 sqlite file in
`.agent-runs/635/a1/` (gitignored).

```sh
uv run landscape dossier-extract --scope scopes/<private> --bundles .agent-runs/569/a1/bundles \
  --out .agent-runs/635/a1/out --entity 14 --judge-max-tokens 8000 --max-usd 0.5 [--dry-run]
uv run landscape dossier-render --items .agent-runs/635/a1/out/items.jsonl \
  --pages <scope-fa clone>/review/m1/pages
```

Dry-run estimate: up to 0.2190 USD (cap 0.5).

| Entity 14 | r571 (before) | r635 (after) |
| --- | --- | --- |
| proposed | 24 | 22 |
| grounded | 24 | 22 |
| judge-accepted | 14 | 22 |
| unjudged (failed batch) | 1 batch (up to 8 items) | 0 |
| errors | 1 | 0 |
| tokens in / out | 31,645 / 4,792 | 32,312 / 11,374 |
| actual USD | 0.0414 | 0.0723 |

Calls (llm_call table, this run): 1 extractor call, 3 judge calls (batches of 8, 8, 6), all
status ok. Failed calls: 0. Split calls: 0.

## Findings

- Accepted items rose from 14 to 22 and errors are 0, so the entity 14 page was re-rendered.
- **The r630 split retry did not run.** The extraction was fresh and proposed 22 items (not 24).
  No judge batch was truncated (largest judge output 2,520 tokens, limit 8,000). So the split
  retry path is still checked only by offline tests. The gain comes from the new extraction, not
  from the retry.
- `dossier-render` rewrites the section on every page in the directory. With a one-entity items
  file it blanked the other entities' sections (39 pages touched). The other 38 pages were
  restored by hand, so the scope PR changes only the entity 14 page. Residual: a single-entity
  re-render needs an entity filter, or else items merged with the earlier run's file.

## Publication

Scope-fa PR: proposal/r635-dossier-e14 (scope-fa #27), 1 page changed. The open note is posted
for the loop manager to merge.
