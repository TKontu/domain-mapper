# UK01-DIAG-655: why the 4 GB names found no Companies House match (round 655 / A1)

Item UK01-DIAG-655 (todo.md REGIONS-EST, UK-01). Base 1fafe18. Spend: 0 USD (no LLM). Aggregates
only (D-003). One live process (adapter `_http_get`, DELAY_S 0.6), company search only; no
profile, officers, PSC or filing history. Primary and served stores and scopes/fa not touched.

## Setup (private, not tracked)

Store and pack copied from the r653/A3 copy into `.agent-runs/655/a1/`. A dry run of
`attributes-from-register --source ch_live` with `ChApiRegister.named` wrapped (scratch script)
recorded the names sent for GB presences: 4 (would_fetch 4, as in r653). One live scratch run then
searched those 4 names plus 2 hand-trimmed variants of the title-form names and kept the top 20
titles of each response in untracked scratch. Count line: `requests 6` (round total 6, limit 12).

## Miss classes (4 GB names)

| Class | Names | Detail |
| --- | ---: | --- |
| suffix/variant (UK, (UK), GROUP, HOLDINGS) | 0 | no near miss differs only by a suffix token |
| wrong query name: page title (`topic \| brand`) | 2 | entity name is a web page title, not a company name |
| not a UK company (Finnish `Oy` legal form) | 2 | no UK title equal or near; GB presence comes from page text |

Trimmed brand variants (diagnostic only, not a rule): 1 of 2 had exactly one exact normalized
match among the returned titles; the other had none.

## Outcome

The cause is not in `named` / `normalize_name`: no miss would be fixed by a precise suffix rule,
so no matching change was made (no fuzzy matching, ambiguity still means no match). The misses
come from entity names upstream (title-form names) and from GB presences on non-UK companies.

## Residuals

- Entity names in title form (`topic | brand`) reach the register name path; fixing them belongs to
  entity naming, not register matching. Trimming to a brand segment is a heuristic and was not added.
- GB site presences on foreign legal entities make one wasted search each; a pre-filter on foreign
  legal forms (Oy, AB, GmbH, ...) could save requests but would not add matches.
- Request total this round: 6 of 12; second live run not used.
