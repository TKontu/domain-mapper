# CAPMAP-615: private capability-map re-render (round 615 / A1)

Residuals closed: CAPMAP-613 and CAPMAP-614 "private re-render not run". Base e2a3bdf.
Spend: 0 USD (offline, no LLM, no fetch). Aggregates only (D-003).

## Inputs (private, not tracked)

Same as docs/runs/CAPMAP-612.md: FACTS-604 store copy and post-fill export, r571 items, r583
taxonomy; entity pages from a copy of scope-fa `review/m1` at 24b644f.

## Result

| Measure | Value |
| --- | --- |
| Entity pages (rubric) | 22; profile-only pages 0 |
| Columns considered / fill | 64 / unchanged from CAPMAP-612 (fill.json identical) |
| Map cells with sha256 in title | 40 (top-level capability-map.html) |
| Changed files | 18 (map, matrix, compare, site-shell map, 14 entity pages) |

The render's `pages.json` lists titles differently from the served one; it was not published
(as in CAPMAP-612). Published to scope-fa#24 (branch `proposal/r615-capmap-render`); loop manager
merges.

## Residuals

None for the renderer. The rendered `pages.json` differs from the served index (titles); left as is.
