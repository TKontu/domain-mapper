# Genericity log (GP-01, GP-02)

`tests/test_core_genericity.py` loads the domain terms of `scopes/_example/` through
`core/scope_pack.py` (segment, topic, criterion, vocabulary entry, attribute and profile ids, plus
vocabulary terms) and scans `core/**/*.py` and `app/**/*.py` (GP-02) for them, case-insensitive and word-bounded. Every hit
must be listed in `tests/fixtures/core_genericity_allowlist.toml`; unlisted hits and stale entries
fail. This table must agree with the allowlist entry for entry.

Verdicts: `generic-keep` (a generic word that merely coincides with an `_example` term) or
`leaked-follow-up` (domain logic in core; becomes a Phase 5 "Refactor any leaked domain logic" row).

| File | Term | Verdict | Note |
| --- | --- | --- | --- |
| `app/cli.py` | `terms` | generic-keep | local name for serialised `presence_terms` |
| `app/market.py` | `certification` | generic-keep | names the ARCHITECTURE §10 statistic "certification share" the page does not compute |
| `core/keyword_search.py` | `terms` | generic-keep | BM25 query terms |
| `core/presence_extract.py` | `terms` | generic-keep | `presence_terms` schema field |
| `core/retrieve.py` | `terms` | generic-keep | docstring on tokenised query terms |
| `core/scope_pack.py` | `terms` | generic-keep | vocabulary / presence terms schema fields |
| `scripts/example_m1_run.py` | `agency` | generic-keep | offline harness driving the _example pack; uses its segment/vocabulary ids |
| `scripts/example_m1_run.py` | `freelancer_network` | generic-keep | offline harness driving the _example pack; uses its segment id |
| `scripts/example_m1_run.py` | `iso17100` | generic-keep | offline harness driving the _example pack; uses its criterion id |
| `scripts/example_m1_run.py` | `public_terms` | generic-keep | offline harness driving the _example pack; uses its criterion id |
| `scripts/example_m1_run.py` | `terms` | generic-keep | offline harness driving the _example pack; uses its topic id |
| `scripts/live_m1_run.py` | `agency` | generic-keep | neutral seed chunk text for the live smoke run; not domain logic |
| `scripts/live_m1_run.py` | `terms` | generic-keep | neutral seed chunk text (terms of service) for the live smoke run; not domain logic |
| `scripts/live_m1_run.py` | `translation agency` | generic-keep | neutral seed chunk text for the live smoke run; not domain logic |
| `core/presence_extract.py` | `certification` | generic-keep | incidental-context marker in `INCIDENTAL_MARKERS` (UK01-INCID-663); a generic boilerplate cue, not domain logic |
| `core/site_columns.py` | `certification` | generic-keep | names a kind of third party in the general rule text of the turnaround prompt (GRID-708); generic word, coincides with an _example id |
| `core/site_columns.py` | `terms` | generic-keep | plain English (terms for payment, terms of payment) in the rule texts of the turnaround and price prompts (GRID-708); coincides with the _example topic id |

No leaked domain logic found at round 175 (core/) or round 176 (app/) or round 177 (scripts/).
