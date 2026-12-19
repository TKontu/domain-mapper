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

## Live run GP-04

What a small live run of `scopes/_example` (country IE) reads from the pack at each step, and where a step
needs something that a pack cannot give. Read in the code at `fab455b` on 2026-12-19, before the run; nothing
below is fixed here.

| Step | Reads from the pack | Where |
| --- | --- | --- |
| Web search | segment ids, `excluded_domains` | app/cli.py:13248 |
| Recall | `title`; id, label and definition of the segment; countries of the layers; `excluded_domains` | core/recall.py:71-125 |
| Resolve | scope id, segment ids | app/cli.py:1717 |
| Crawl | scope id, `crawl`, `excluded_domains`, `no_crawl_domains` | app/cli.py:974, 1120 |
| Screen | `title`, `perspective`, id, label and definition of every segment | core/screen.py:48-88 |
| Understand | `offerings`, `formal_documents`, formal-notice flags of the criteria | app/cli.py:14214-14217, core/understand.py:280 |
| Assess | per criterion `question`, `statuses`, `retrieval_hints`, `requires`, `delivery`, `evidence_min`; status scale; scope `version` | core/retrieve.py:128, core/assess_staged.py:192, 651 |
| Support check | per criterion `question`, `statuses`, `conditions`, `requires`; definition and `not_this` of the offerings | core/support_check.py:475-571 |
| Export | criteria, `conditions` (which verdicts count), attribute ids, scope `version` | app/cli.py:5599 |
| Topic map | topic ids and labels, criterion ids and questions | core/topic_map.py:47-62 |

What was missing:

| No. | Step | Needed | What happens now | Where |
| --- | --- | --- | --- | --- |
| 1 | Web search | search terms per segment and language from `vocabulary.yaml` | no command reads the vocabulary; the caller copies each term into `--query` | app/cli.py:13248 (only a count in `validate`, 13211) |
| 2 | Web search | the country as a filter | `--country` only sets the search locale, and only together with `--language`; the caller writes the country's name into the query | adapters/searxng.py:200-208 |
| 3 | Screen and later | the country or layer that the run is for | the prompt names no country, and `--layer` of `crawl` and `screen` is only printed by a dry run; a provider from another country can become `in_scope` | core/screen.py:67, app/cli.py:669, 2046 |
| 4 | Assess | `applies_to` of the criterion | not read: every criterion is asked of every entity, also one for another segment; the scores and, for a cell without a stored answer, the mosaic apply it later | app/cli.py:6753, core/aggregate.py:77, app/mosaic.py:154 |
| 5 | Support check | conditions per status | one list per criterion, for every status: a `weak` answer that says the opposite of the rule (`public_terms`: "terms only on request"; `iso17100`: a claim without a certificate reference, and the `red_flag` of a withdrawn certificate) can never be confirmed, a `red_flag` stored wrongly on a quote that meets the conditions could be, and what `strong` asks beyond `standard` is not checked | core/scope_pack.py:299, core/support_check.py:521 |
| 6 | Support check | `requires` as a gate only | it also puts the offering's definition in front of the judge: a quote on a provider's certificate must then be about the required service "with every part of the definition", or the answer is unsure (`iso17100`) | core/support_check.py:475-495 |
| 7 | Export | which statuses need a second judge | fixed in the code by the ids `strong` and `red_flag`; a scale with other ids never gets the rule, one with these ids always needs `DM_JUDGE2_MODEL` | core/support_check.py:1278 |
| 8 | Topic map | a label per criterion, the status labels and colours, the rule | the column is the criterion id with spaces, the cell shows the status id, and the rule is left out | core/topic_map.py:47-62, 375 |
| 9 | Topic map | names and domains of the providers | the export carries only `entity_id`, and no command writes the file that `--providers-json` reads; the caller builds it from the store, else the rows read "Entity N" | app/cli.py:5329, 15815-15841 |
| 10 | Recall | a refusal of a country that no layer names | a layer with `*` lets any two capital letters pass, so the `global` layer of this pack switches the check off | core/recall.py:76-87 |

No. 3 to 6 change which cells are published or what they mean, so they matter when the run is read.

After the run (2026-12-19, docs/runs/GP-782.md): no step failed and `core/` was not changed. The caller had to
work around no. 1, 2, 7 and 9. No. 5 cost one of the five published cells that do not fully meet their rule:
"published but incomplete or undated" states that something is missing, and no quote can show that. No. 8 is
visible on the map. No. 3, 4, 6 and 10 did not visibly cost a cell; the withheld cells were not read.
`GAPS-782` (todo.md) takes up no. 3, 4, 7, 8 and 9.
