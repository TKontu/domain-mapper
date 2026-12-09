# STYLE-597: restyled served review site

Round 597/A2, base cbd45a04848d1634d6a32e445cd2f21f75bccfd2. Op r597 (2026-12-09): the
capability-map content is good, its visual style is poor; restyle the served review as one site.
Cost 0 USD (no model calls; rendering only).

## What changed

- `core/review_site.py` (+ `review_site.css`, `review_site.js`, inlined into every page; no
  external resources): the site shell and its pages.
  - Top bar: product title, tabs Capability map / Mosaic / Matrix / Compare / Method, search
    (provider, service, topic family), light/dark toggle (remembered; defaults to the OS theme).
  - **Capability map** (`capability-map`): small multiples, one card per provider grouped by
    country (switchable to accreditation or none) with a count per group; each card is a grid of
    squares, one per map column in a fixed order, one row per topic family; provider name plus
    `+` to the entity page. Status legend with counts (offers/listed, inferred, not stated, n/a,
    unverified) and a topic key; clicking either highlights it across all cards. Filter
    (country / accredited / service / sector) and sort (A to Z, most filled).
  - **Matrix** (`capability-matrix`): the previous providers x columns table with its filters and
    family collapse unchanged, restyled without borders; every cell opens the drill-down.
  - **Evidence drill-down** (cards, matrix, compare): value and status, verbatim quotes with the
    claim's words highlighted, source URL, snapshot date and source tier, rule or model, judge
    model, verdict and reason, run id, register matches with check date and register digest, and
    the flag form for criterion-backed cells (accreditation). Hover shows value, quote snippet and
    source host.
  - **Compare** (`compare`): up to four providers, every column in topic order, only-differences
    toggle; cells open the drill-down. **Method** (`method`): column rule, source per group, state
    meanings with counts, model and prompt versions; statuses labelled LLM-built.
  - **Entity pages**: shell plus a "Capability map evidence" section after the profile: every
    topic family, each filled column with its quotes, source, snapshot date, tier, rule/model and
    judge, and the not-stated columns listed. The existing sections (all criteria with evidence,
    register notes, origin blocks, not-stated search receipts, questions to ask, flag forms) are
    kept as rendered.
  - **Mosaic**: shell and calm styling; clicking a cell opens its existing popover content and its
    flag form in the drawer (forms hidden inline, not removed).
- `core/capability_map.py`: `Cell.detail` (drill-down data, not compared/hashed); service and
  sector cells keep all supporting items' quotes (max 5) with model and judge; fact cells carry
  evidence quotes, tier, basis (`inferred` basis -> inferred state) and run/model; accreditation
  cells carry register matches, check date, digest, run id and criterion; `provider_facets`
  factored out; matrix cells gain `data-k`, rows `data-search`.
- `app/cli.py` `landscape capability-map`: writes and registers the four site pages; wraps the
  mosaic and entity pages. Production caller of every new public symbol.

## Evidence

Screenshots (untracked, private data) under `/work/domain-mapper/.agent-runs/597/a2/shots/`,
headless Chromium via playwright 1.56.0 (`.agent-runs/597/a2/shot.py`, the CAPMAP-593 method),
pages served by `app.review_server serve` from a scratch re-render
(`.agent-runs/597/a2/m1`, inputs as CAPMAP-PAGE-594: items 571/a7, taxonomy 583/a2, export
`scopes/fa/review/m1/export.jsonl`, names db copy of 583/a2):

| Shot | Shows |
| --- | --- |
| `before-map.png`, `before-mosaic.png`, `before-entity.png` | the site before |
| `after-map.png`, `after-map-dark.png` | cards, legend, topic key, controls; dark theme |
| `after-highlight.png` | topic-key highlight across cards |
| `after-drilldown.png` | hover tooltip and drill-down drawer of a square |
| `after-matrix.png`, `after-matrix-dark.png` | Matrix tab |
| `after-compare.png`, `after-method.png` | Compare and Method tabs |
| `after-mosaic.png`, `after-mosaic-drilldown.png` | Mosaic and its cell drawer with flag form |
| `after-entity.png` | entity page with capability evidence |

JS console/page errors on every captured page: 0. Real data: 23 providers, 49 columns; legend
201 offers/listed, 926 not stated, 0 inferred / n/a / unverified (no such cells in this map).

Offline tests: `tests/test_review_site.py` (shell, cards, legend counts, groups, drill-down data,
script-safe JSON, no external resources, matrix clickability, idempotent wrap, entity evidence,
compare, method, state mapping); `tests/test_capability_map_page.py` updated for the three new
registered pages.

## Residuals

- Grouping by segment is not offered: `capability-map` reads no scores file (segments live
  there); groups are country / accreditation / none. Follow-up: optional `--scores` input.
- The Mosaic tab keeps the rubric table (restyled, drawer drill-down), not small multiples; the
  rubric scale's own colours are softened, not replaced.
- Flagging from the drill-down works for criterion-backed cells only (accreditation); service,
  sector and fact columns are not rubric criteria, so the drawer points to the entity page's flag
  forms. The Compare and Method tabs are the capability-map versions; the rubric
  `landscape compare` / `landscape method` pages are not merged into the site.
- Tender awards: no award data in this review input, so entity pages show none.
- Quote highlighting marks words of five or more letters shared with the claim (or the whole
  quote for register/fact cells), not an exact span.
- Scale: every page embeds the full cell data (about 1.1k cells here); untested beyond a few
  hundred providers.
