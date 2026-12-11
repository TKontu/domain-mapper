# UK01-NAME-657: title-form entity names from structured page data (round 657 / A2)

Item UK-01 (todo.md REGIONS-EST). Base 9273f3e. Spend: 0 USD (no LLM). Aggregates only (D-003).
No live requests: the dry runs replaced the Companies House transport with one that raises.

## Change

- `core/entity_name.py`: `is_title_form` (segments joined by `|`, en/em dash, middle dot, `»`
  or a spaced hyphen), `page_names` (JSON-LD Organization/Corporation/LocalBusiness/Company
  `name`, `@graph` included; `og:site_name`), `resolve_name` and the `entity_name_origin` table
  (old name, new name or none, origin, snapshot id, run id).
- Rules: schema.org first, then og:site_name. A source is used only when every page that states it
  agrees on one value and that value is not itself in title form. Otherwise the name is kept and
  flagged (`flagged:no-structured-name`, `flagged:conflicting-structured-names`); no title
  segment is ever guessed and there is no fuzzy matching.
- `landscape entity-names [--apply]`: reads raw bodies of each title-form entity's stored
  snapshots (blob store, no fetch), prints one line per entity (ids, origin and snapshot only, no
  names) and a count line; `--apply` opens a run, writes the name and one origin row per
  title-form entity (flags too).
- Tests: `tests/test_entity_name.py` (15, synthetic pages, offline).

## Dry run on a store copy

Store and pack copied from the r655/A1 copy into `.agent-runs/657/a2/` (private, untracked); raw
bodies from the shared raw store (344 of 749 snapshots have a body). A second copy was renamed with
`entity-names --apply`; `attributes-from-register --source ch_live` then ran as a dry run on
both copies with `ChApiRegister.named` wrapped to count GB names sent (scratch script).

| Measure | Count |
| --- | ---: |
| entities | 41 |
| title-form names | 17 |
| renamed from schema.org | 10 |
| renamed from og:site_name | 3 |
| kept and flagged (no structured name in stored bodies) | 4 |
| snapshots without a raw body (skipped) | 345 |
| renamed name is a segment of the old title | 8 of 13 |
| renamed name is not a segment (legal or native-language organisation name; checked privately) | 5 of 13 |

| GB names sent by `attributes-from-register --source ch_live` (dry run) | Before | After |
| --- | ---: | ---: |
| names sent | 4 | 4 |
| of which in title form | 2 | 0 |
| changed by the rename | - | 2 |
| count line `would_fetch` | 4 | 4 |

Both title-form GB names from UK01-DIAG-655 now go out as their stated organisation name.

## Residuals

- Not exercised live: whether the 2 renamed GB names now match Companies House needs one live
  `ch_live` run on a copy (the 2 non-UK names still cost one search each).
- 4 title-form names stay flagged: their stored bodies carry no structured name (one entity has no
  raw body at all). A rerun after a recrawl that stores raw bodies may resolve them.
- `entity-names` is a separate step; it is not yet run automatically after a crawl.
- The spaced hyphen counts as a title separator; a real name with ` - ` is replaced only if its own
  pages state a single structured name, and the origin row keeps the old name.
