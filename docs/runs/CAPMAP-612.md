# CAPMAP-612: private capability-map re-render (round 612 / A1)

Residuals closed: CAPMAP-PAGE-603 and CAPMAP-611 "private render not re-run". Base 5628855.
Spend: 0 USD (offline, no LLM, no fetch). Aggregates only (D-003).

## Inputs (private, not tracked)

FACTS-604 store copy and its post-fill export (`.agent-runs/604/a1/`), items from r571/a7,
taxonomy from r583/a2. The render starts from a copy of scope-fa `review/m1` at 7afa7f4; commands
as in docs/runs/FACTS-604.md.

## Result

| Measure | Value |
| --- | --- |
| Providers | 23 |
| Entity pages (rubric) | 22 |
| Profile-only pages (CAPMAP-PAGE-603) | 0: every provider with verified items has a rubric page; the one provider without a page has no verified items |
| Columns / fill | 51 / 20.0% (235/1173), unchanged from FACTS-604 |
| Register receipts in the map | PRH source link and sha256 on register facts (pages/capability-map.html: 80 links, 11 distinct sha256) |
| Changed files | 14 (map, matrix, compare, 10 entity pages) |

Published to scope-fa#23 (branch `proposal/r612-capmap-render`); loop manager merges.

## Residuals

- Entity-page fact lines still show only `run_id` (now the register run, model dropped), not the
  register source link and sha256: the entity-page renderer does not use the fact receipt.
- The top-level `capability-map.html` shows the source link but no sha256; the site-shell copy under
  `pages/` shows both.
