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
| 3 | Screen and later | the country or layer that the run is for | the prompt names no country, and `--layer` of `crawl` and `screen` is only printed by a dry run; a provider from another country can become `in_scope`. Since round 785 `screen --layer` tells the model the countries of that layer (`crawl` still only prints it) | core/screen.py:67, app/cli.py:669, 2046 |
| 4 | Assess | `applies_to` of the criterion | not read: every criterion is asked of every entity, also one for another segment; the scores and, for a cell without a stored answer, the mosaic apply it later | app/cli.py:6753, core/aggregate.py:77, app/mosaic.py:154 |
| 5 | Support check | conditions per status | one list per criterion, for every status: a `weak` answer that says the opposite of the rule (`public_terms`: "terms only on request"; `iso17100`: a claim without a certificate reference) can never be confirmed, and what `strong` asks beyond `standard` is not checked; the `red_flag` of `iso17100` (a claim that cannot be found, or a withdrawn certificate) can never be confirmed either, while a `red_flag` stored wrongly on a quote that meets the conditions could be | core/scope_pack.py:299, core/support_check.py:521 |
| 6 | Support check | `requires` as a gate only | it also puts the offering's definition in front of the judge: a quote on a provider's certificate must then be about the required service "with every part of the definition", or the answer is unsure (`iso17100`) | core/support_check.py:475-495 |
| 7 | Export | which statuses need a second judge | fixed in the code by the ids `strong` and `red_flag`; a scale with other ids never gets the rule, one with these ids always needs `DM_JUDGE2_MODEL`. Since round 785 a scale with other ids can ask for a second judge with `further_two_judge_statuses` in `rubric.yaml`; whether a scale with these two ids may waive it stays open, as a decision for the operator (D-017) | core/support_check.py:1278 |
| 8 | Topic map | a label per criterion, the status labels and colours, the rule | the column is the criterion id with spaces, the cell shows the status id, and the rule is left out | core/topic_map.py:47-62, 375 |
| 9 | Topic map | names and domains of the providers | the export carries only `entity_id`, and no command writes the file that `--providers-json` reads; the caller builds it from the store, else the rows read "Entity N" | app/cli.py:5329, 15815-15841 |
| 10 | Recall | a refusal of a country that no layer names | a layer with `*` lets any two capital letters pass, so the `global` layer of this pack switches the check off | core/recall.py:76-87 |

No. 3 to 6 change which cells are published or what they mean, so they matter when the run is read.

What the run showed (round 782, [runs/GP-782.md](runs/GP-782.md); answers, judges and readings are all LLM-built):

- No step failed and `core/` was not changed. Of 49 cells 16 were published; 11 of these 16 (69%) meet their rule, one
  cell short of the 70% bar.
- The driver had to work around no. 1, 2, 7 and 9: it read the vocabulary itself, wrote the country into each query,
  knew the two status ids that need a second judge, and wrote the file with the providers' names.
- No. 5 cost one published cell: its rule states that something is missing, which no quote can show. No. 8 is visible on
  the map. No. 3, 4, 6 and 10 did not visibly cost a cell, but the withheld cells were not read.
- No published cell had a status that needs two judges, so no. 7 was not seen with a second answer.

## Second scope, pack

The pack of the second scope, from another field and private (D-003), was written for a first small run by following
[new-scope.md](new-scope.md), without any change to the engine. `landscape validate` accepts it from a directory outside
`scopes/`. Below is where the guide or the engine fell short while it was written, read in the code at `df9b6b0` on
2026-12-19. No live step has run on it yet, and nothing is fixed here. No. 1 to 10 above were met again where they concern
writing a pack (1, 2, 4, 5, 7, 8 and 10) and are not repeated.

| No. | Kind | Needed | What happens now | Where |
| --- | --- | --- | --- | --- |
| 11 | Guide | every field that a pack can set | the guide does not describe `offerings` and, of a criterion, `requires`, `delivery`, `answer`, `section`, `partial_cap` and `subject_gate`; nor `excluded_domains` and `no_crawl_domains` of the scope. They are found only in the code or in `_example` | core/scope_pack.py:177-179, 272-293, 354 |
| 12 | Guide | which step reads which text | not said. Screening reads title, perspective and segments; recall reads the title and one segment, not the perspective. A boundary written only in the perspective never reaches recall, so each segment definition has to repeat it | core/screen.py:67, core/recall.py:109 |
| 13 | Guide | which fields have an effect | `languages` and `subtypes` are read by no step; `discovery_target`, `rubric_depth` and `core` are only shown on pages. The guide lists them like the others, so a writer expects them to steer a run | core/scope_pack.py:52, 167; app/method.py:146, 210; app/market.py:256 |
| 14 | Guide and engine | status ids of the writer's own choice | `silent` and `na` have a fixed meaning in the code, like the two ids of no. 7. A scale without `silent` passes `validate`, but the prompt then asks for an answer that its own schema does not allow | core/assess.py:39-40, core/assess_staged.py:686 |
| 15 | Engine | a third answer for companies next to the boundary, kept apart from those outside it | screening knows in or out of scope (or borderline, or too little text). An adjacent company becomes `out_of_scope`, and only the free text of the reason can tell it from the rest; as a segment of its own it would be `in_scope` and go through the paid steps | core/screen.py:48-64, core/screen_store.py:123 |
| 16 | Engine | a rule that is met by one of several things | all conditions must be met, so "one of" has to stand inside the text of one condition. The stored answer then says that the condition is met; which of the things it was shows only in the copied words | core/support_check.py:544-582 |
| 17 | Guide | where a near miss has to be written | the extractor does not read the conditions, and the judge reads only the text of the stored status. A near miss must therefore stand twice, in the status texts and in a condition; the guide gives the first half of this and not what follows from it | core/assess_staged.py:649, core/support_check.py:567 |
| 18 | Guide | what a wrong entry in `priority_paths` costs | a path that does not exist uses up one of `max_pages`. The guide does not say so; it matters when the limit is small and the sites are not known yet | core/scope_pack.py:83-87 |
| 19 | Engine | pages of a provider on another host of its domain, such as a help or security site | only the main host, its `www` form and the host that the homepage redirects to are followed, and a pack cannot add one. Such a page is missing without a trace, and the cell reads "not stated" | app/cli.py:1186 |
| 20 | Engine | a dry run that shows that a step accepts the pack | `crawl`, `screen` and `assess` with `--dry-run` print their plan before they load the pack: a pack that `validate` refuses gets exit 0 | app/cli.py:706, 2091, 7108 |
| 21 | Engine | the number of queries, calls and the cost of discovery before it starts | no command gives it; the caller counts terms, segments and countries and takes the cost per call from an earlier run | app/cli.py:13270 |
| 22 | Engine | search results that are articles, directories or overviews, told apart from providers | each result becomes a candidate under the domain of its publisher, with the page title as its name. Nothing marks it until screening, so a list of found companies that is frozen before screening holds them too | app/cli.py:13339 |

No. 12 and 20 can mislead without a warning: the pack validates and the step runs, only with less than its writer
meant. No. 15 and 22 matter when the result of discovery is counted, no. 19 when "not stated" cells are read.
