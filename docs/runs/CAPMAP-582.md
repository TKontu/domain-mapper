# CAPMAP-582: buyer capability map (round 581 / A7)

Loop-manager ruling "Op r582 capability map" (operator 2026-12-09: the mosaic is too blank).
Parts (1)-(4) of the ruling; part (5) (non-FI registers) is a later lane. Counts only; inputs and
outputs are private and untracked.

## What was built

- `landscape capability-taxonomy --scope S --items items.jsonl --out taxonomy.json`: one
  extractor-model call (non-Anthropic; refused for an Anthropic extractor) proposes service and
  sector labels over the verified (accepted and grounded) dossier items. The prompt uses short refs
  (`n1`, `n2`...) that map back to stable item ids. Mechanical validation in
  `core/capability_map.py`: an unknown id rejects the whole answer (exit 2, nothing written), a
  service id may sit under one label at most, only `service` items can be services, and labels are
  deduplicated by whitespace and case with their ids merged.
- `landscape capability-map --items --taxonomy --export --out [--entity-pages] [--entity-names-db]
  [--before-mosaic]`: writes `capability-map.html`, the entity pages with a profile, and `fill.json`.
  - Rows are providers. Column groups: services ("offers", with the item's quote as hover and its URL
    as the link), sectors served ("serves"), company facts (country from a high/medium identifier
    and its source; every stored attribute key in export `facts` (founded, size, ownership, sites where the pack has them)), and
    accreditation (one column per criterion with a register check: `listed: <register>` with the
    scope as hover and the register PDF as the link; `checked, not listed` only with a high/medium
    identifier (LM r546); otherwise blank).
  - A column reaches the grid only when at least 30% of providers have a value (Op r545
    knowable-only, now applied to every group). Graded rubric criteria are not on the grid; they stay
    on the entity pages.
  - Profile: one paragraph at the top of each entity page, built by a fixed template from that
    entity's verified items (up to 2 business-model and 4 service items). Each sentence is a link to
    its item URL with the quote as hover and `data-item=<id>`. No LLM is used, so the cost is 0 USD.
  - Client-side filters (static HTML with a small inline script): service, sector, country,
    accredited.

## Run (M1, private render in `.agent-runs/581/a7/m1/`, store copy)

| Step | Result |
| --- | --- |
| Verified items in | 380 (out of 513 rows) |
| Taxonomy call 1 | output truncated at 16k tokens, 0.0366 USD |
| Taxonomy call 2 | rejected by validation: 1 unknown (mistyped hash) id, 0.0915 USD |
| Taxonomy call 3 (short refs) | accepted: 20 services, 37 sectors, 220 service items assigned, 0.0494 USD |
| Profile | template, 0 USD |
| **Total LLM spend** | **0.1775 USD** (cap 1.5) |

## Grid fill (non-blank cells / total cells)

Before: the current knowable-only mosaic grid (22 providers x 16 criteria). A cell counts as filled
when its state shows a value (evidenced, register listed or register not listed); `not_stated` and
not-applicable cells are blank.

| Grid | Providers | Columns | Cells | Filled | Fill % |
| --- | ---: | ---: | ---: | ---: | ---: |
| Before (rubric mosaic) | 22 | 16 | 352 | 75 | 21.3 |
| After, overall | 23 | 9 | 207 | 85 | 41.1 |
| After, services | 23 | 3 | 69 | 23 | 33.3 |
| After, sectors | 23 | 1 | 23 | 7 | 30.4 |
| After, company facts | 23 | 3 | 69 | 32 | 46.4 |
| After, accreditation | 23 | 2 | 46 | 23 | 50.0 |

Columns considered: 62. Excluded by the 30% rule: services 17, sectors 36, facts 0, accreditation 0.
There are 23 providers after against 22 before: one entity has verified dossier items but no
assessment rows, so it has no entity page. r603 CAPMAP-PAGE-603: `capability-map --entity-pages`
now writes a minimal linked page (`pages/<id>-profile.html`) for such a provider; not re-rendered.

## Residuals

- With 23 providers the 30% bar is 7 providers, so only 3 of the 20 services and 1 of the 37 sectors
  reach the grid. The full taxonomy is in the private file. A lower bar or a services-only
  exception would need a ruling.
- There are no dossier items of kind "sector". Sectors come from the same taxonomy call, which
  links each sector to the items that name it.
- The store has no size, ownership or sites values (`attribute_value` is empty) and the export `facts`
  carry two keys, so company facts are country plus those two columns.
- Item ids are derived (entity, plus a digest of kind, text and URL) because `items.jsonl` has no
  id field.
- The fill "before" figure counts `not_stated` cells as blank. They render as white cells with a
  "Not stated" label.

## Ruling LM r583: services and sectors by provider count (round 583 / A2, CAPMAP-583)

Loop-manager ruling (delegated under Op r471): service and sector columns no longer use the 30% bar.
A service or sector is shown when at least 2 providers offer it (`MIN_PROVIDERS`). These columns are
sorted by provider count, descending, with ties broken by label, and grouped under collapsible
service families. Facts and accreditation keep the 30% bar (`MIN_SHARE`). Graded rubric criteria
stay off the grid, on the entity pages.

- Families: `landscape capability-taxonomy --scope S --out taxonomy.json --families` adds a
  `families` mapping to an existing taxonomy file. It makes one extractor call (non-Anthropic, cap
  0.5 USD). The prompt uses short refs (`s1..` for services, `c1..` for sectors). Validation
  rejects unknown refs and any label placed in two families, and it deduplicates family labels by
  whitespace and case. Labels that no family names go under "Other". `capability-map` assigns
  services and sectors that are missing from the mapping to "Other" too.
- Render: the grid header has three rows: group, family, and column. Clicking a family header
  collapses its columns into a single count column, which shows how many of the family's services
  the provider offers. Clicking again expands it. Filters are unchanged. Facet values are now a
  JSON array in the `data-*` attribute, so labels that contain '|' can no longer split a facet
  (review note on #1091).
- Spend: one families call, 0.0064 USD, accepted on the first try. The run produced 8 families
  and none were needed for "Other".

| Grid (23 providers) | Columns before | Fill % before | Columns after | Fill % after |
| --- | ---: | ---: | ---: | ---: |
| Overall | 9 | 41.1 (85/207) | 49 | 19.1 (215/1127) |
| Services | 3 | 33.3 (23/69) | 18 | 19.1 (79/414) |
| Sectors | 1 | 30.4 (7/23) | 26 | 13.5 (81/598) |
| Company facts | 3 | 46.4 (32/69) | 3 | 46.4 (32/69) |
| Accreditation | 2 | 50.0 (23/46) | 2 | 50.0 (23/46) |

Excluded after the change: 2 of 20 services and 11 of 37 sectors (each has 1 provider). Fill %
falls because the ruling trades density for coverage. Filled cells rise from 85 to 215, and with
families collapsed the visible grid is 8 count columns plus 5 others.
