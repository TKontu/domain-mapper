# New scope guide

This guide takes you from an empty directory to a scope pack that `landscape validate --scope <dir>`
accepts. The models that define every field live in `core/scope_pack.py`; the complete public
reference pack is [`scopes/_example/`](../scopes/_example/). See also
[ARCHITECTURE.md §3](../ARCHITECTURE.md#3-scope-pack).

## 1. Keep a real pack private

Only `scopes/_example/` is tracked in this repository. A real pack is its own private repository,
cloned to `scopes/<name>/`, which is gitignored here. Never copy its content, names or findings into
this repository, its commits or PRs (decision D-003). Details: [scopes/README.md](../scopes/README.md).

```sh
mkdir scopes/<name> && cd scopes/<name> && git init
```

## 2. Pack files

A pack is a directory of YAML files. Two are required; the rest are optional and default to empty.
Every model forbids unknown keys, and ids must be unique within their file.

| File | Required | Purpose |
| --- | --- | --- |
| `scope.yaml` | yes | Identity, perspective, segments, market layers, languages, crawl policy. |
| `rubric.yaml` | yes | Status scale and topics (mosaic rows) holding criteria (cells). |
| `vocabulary.yaml` | no | Search terms per segment and language for discovery queries. |
| `sources.yaml` | no | Discovery channels, registers and verification sources. |
| `attributes.yaml` | no | Structured attributes (int, float, enum, bool, date, str) per entity. |
| `profiles.yaml` | no | Weight profiles keyed by topic or criterion id. |
| `views.yaml` | no | Output view configuration (`id`, `label`, `kind`, `options`). |
| `seed/` | no | Seed entities; illustrative only, not yet loaded by the engine. |

### `scope.yaml` (model `Scope`)

Required: `id`, `version`, `title`, `perspective`, `segments` (at least one), `layers` (at least
one). Optional: `purpose`, `languages`, `crawl`, `presence_terms`, `formal_documents`.

- Segment (`Segment`): `id`, `label`, `definition`; optional `subtypes`.
- Layer (`Layer`): `id`, `countries` (at least one), `discovery_target`
  (`exhaustive` | `near_exhaustive` | `notable`), `rubric_depth` (`full` | `core`); optional `label`.
- `countries` of a layer: `landscape screen --layer <id>` tells the model that the run is for these
  countries. An entity whose page states no link to one of them (located there, or serves customers
  there, also as part of a region or worldwide) is then out of scope, but only when the page itself
  shows that it belongs elsewhere; when the page does not tell, the country does not decide. A layer
  with `"*"` adds nothing, and an unknown layer id is refused. The option does not filter entities. **An entity has one screening status for the
  whole scope:** the last screening decides, whatever layer it was for. A later run for another layer,
  or for none, silently keeps that status; add `--rescreen-changed` to ask again.
  The new verdict then replaces the old one.
- `crawl` (`CrawlPolicy`): `max_pages` (1–50, default 1), `priority_paths` (absolute paths),
  `discover_links` (default false), `priority_links` (up to 100 literal terms, default none =
  off: discovered links with a term in path or anchor text are fetched first, for at most half of the
  discovered-link budget while others wait; `term*` also matches longer words), `max_documents` (0–50, default 0 = off: same-site PDF links
  fetched beside the page budget; needs `MINERU_URL`).
- `presence_terms`: uppercase two-letter country code → non-empty list of terms.
- `formal_documents`: up to 100 literal terms, same rules as `priority_links`, default none = off. An
  own-site PDF with a term in its file name or its title (first heading, on page 1) is stored as
  evidence of tier `formal_document`, which can establish `high` confidence on its own; other PDFs stay
  `marketing_page`. Use terms that name the kind of document (terms, price list, certificate), not
  words a brochure title may hold. A term that gives or takes a label runs `understand` and `assess`
  again for the entities with such a document; run `understand` first.

Minimal file:

```yaml scope.yaml
id: my_scope
version: 0.0.1
title: My landscape
perspective: Who is looking at this landscape, and why.
segments:
  - id: segment_a
    label: Segment A
    definition: What makes an entity belong to segment A.
layers:
  - id: home
    countries: [XA]
    discovery_target: exhaustive
    rubric_depth: full
```

### `rubric.yaml` (model `Rubric`)

Required: `status_scale` (at least one `Status`) and `topics` (at least one `Topic`).

- Optional top-level `version` (string): joins each assess unit hash when set; bump it when
  `status_scale` ids or labels change so stale assessments re-run once (PV-03).
- Two judges: `landscape export --publish-gate` publishes the statuses `strong` and `red_flag` only when
  two different judge models confirm them, in every pack that has them. The optional top-level
  `further_two_judge_statuses` (list of ids of `status_scale`) adds statuses to these two, for example
  the top status of a scale with other ids; it cannot take the two out. `silent`, `na` and
  `not_stated` are refused, because they are never published. `landscape entity-merge` weighs cells by
  the same rule. The field decides only what is published: changing it makes no stored answer stale,
  and nothing is asked or judged again.
- Status: `id`, `label`, `value` (number or `null`), `color`.
- Topic: `id`, `label`, `criteria` (at least one); optional `segments` (empty means all).
- Criterion: `id`, `question`, `applies_to` (at least one segment id), `statuses` (status id →
  description); optional `label`, `retrieval_hints`, `verify_with`, `evidence_min` (default 1), `core`.
- `label` (a non-blank single line): the column heading of the criterion in `landscape topic-map`;
  without it the heading is the id with spaces. It is display only: adding or changing one makes no
  stored answer stale, and topic-fill rows with the old heading still match. The map also shows the
  criterion's rule with each value: the question and the text of each status, under the status labels
  of `status_scale`.
- `applies_to`: the segments that the criterion is for. The scores leave the criterion out for an
  entity in none of them (a topic's `segments` narrows it in the same way). The mosaic marks the cell
  as not applicable only when no answer is stored; an answer stored earlier stays visible in mosaic,
  export and topic map and is not refreshed with `--applicable-only`.
  `landscape assess` still asks every criterion of every entity by default; with `--applicable-only` it
  leaves out those that do not apply to the segments of the entity's latest screening and prints how
  many (`not_applicable N`). An entity without a segment that the pack knows is asked everything, a
  `--criterion` named on the command line that does not apply is refused, and stored answers are never
  deleted. Add `--dry-run` with `--all` or `--entity` to see the counts first, without a model call.
- **Write a rule that a quote can meet.** Each status text and each condition asks only for what a
  quote can show in its own words, never that something is missing: no quote shows that a document is
  "incomplete", "undated" or "without a reference", so such a cell cannot be confirmed. Ask for what
  is stated ("terms are published and give a date") and leave the rest to the status for not stated.
  The reason, with the cells where this went wrong: [runs/GP-782.md](runs/GP-782.md).
- **Ask what the provider mainly does.** Each segment needs at least one question on the main
  function of its typical provider; without it the map cannot show what a provider is chosen for
  (seen in [runs/GP-783.md](runs/GP-783.md)).
- Optional `accepts_formal_notices` (boolean, default `false`) and `formal_notice_max_age_years`
  (integer ≥ 1, default 5; read only with the flag) (SO-09): for the offerings the criterion
  `requires`, a `third_party` quote whose source date is at most that many years old may establish
  confidence `medium`, never `high`; an undated or older one stays `low`. Wrong types fail
  validation.
- Optional `conditions` (list of non-blank single-line strings): the conditions of the criterion's
  rule. `landscape support-check` then has the judge answer each condition separately for every
  quote and copy the words of the quote that meet it. A condition without words that stand in the
  quote (case, spacing and punctuation may differ) is not met, and a quote supports the cell only
  when all are met; the chunk only tells who and what the quote is about, and the stored value does
  not change this. So write conditions that one quote can show in its own words. The extractor does
  not read them: after adding or rewording one, run `support-check` again; nothing has to be
  assessed again. The store keeps the judge's answer and the copied words per condition, and
  `landscape export --format json` gives them with each judged quote (`evidence[].conditions`: the
  number and `text` of the condition, the `answer` that counts, the `words`), for the current
  wording and the judge named in `support_judge`. A quote has no `conditions` when no
  such answers are stored for it, or when only another judge than that one answered for it. Only
  the words of a "yes" are sure to stand in the quote. `support-check --proof passage` is a trial: it
  also accepts whole words of the chunk and of the context before the quote. It asks only about
  criteria with `conditions`, and its answers count only in that command, not in the export.

Segment and status references must name ids declared in `scope.yaml` and `status_scale`.

Minimal file:

```yaml rubric.yaml
status_scale:
  - {id: meets, label: Meets, value: 1, color: green}
  - {id: silent, label: Not stated, value: null, color: white}
topics:
  - id: topic_a
    label: Topic A
    criteria:
      - id: criterion_a
        question: Does the entity publish the thing this criterion asks about?
        applies_to: [segment_a]
        statuses:
          meets: Published and current.
```

With these two files the pack validates. Add optional files as you need them.

### Optional files

- `vocabulary.yaml` — `entries`: each `id`, `terms` (language → list of terms), optional `segments`.
- `sources.yaml` — `sources`: each `id`, `role` (`discovery` | `register` | `verification`),
  `adapter`; optional `countries`, `access`, `licence`, `params`, `tender_query` (`cpv`, optional
  `countries`, `years`). See "Verification source" below.
- `attributes.yaml` — `attributes`: each `id`, `label`, `type` (`int` | `float` | `enum` | `bool` |
  `date` | `str`); optional `unit`, `values` (for enum), `applies_to`, `query_terms`,
  `register_field`. Optional `implied_practices`: each `id`, `criterion`, `attributes`.
- `profiles.yaml` — `profiles`: each `id`, `label`, `weights` (topic or criterion id → number).
- `views.yaml` — `views`: each `id`, `label`, `kind`; optional `options`.

Copy the shape from the matching file in `scopes/_example/`, then replace its content with yours.

### Names on the topic map

The rows of `landscape export` carry only entity ids. `landscape topic-map --scope <dir> --rows-json
<rows> --names-from-store --out <dir>` takes the providers' names and domains from the store
(`DM_DATABASE_URL`, read-only) where they are missing: what `--providers-json` gives wins, then the
rows, then the store.

### Verification source

`landscape verify-claims --scope <dir> [--check-date YYYY-MM-DD]` checks the current assessments of
each criterion with `verify_with` against a register file in the pack and stores one `claim_check`
row per check. It uses no network and changes no status. The source entry in `sources.yaml`:

- `id`: the criterion's `verify_with`. `role`: `verification`. `adapter`: `accreditation_csv`.
- `access` and `licence`: both required. Record the source's terms first; without them the file is
  not opened and every claim is `not_checkable`.
- `params.path`: the CSV file, relative to the pack directory; absolute paths, `..` and links that leave
  the pack are refused.
- `params.complete` (default false): true only if the file holds every entry for all of the source's
  `countries` (`"*"` is every country), withdrawn and suspended ones too. Only then can a missing name be `not_found`.
- `params.scope_filter` (optional): criterion id → text. For that criterion an entry counts only if its
  `scope_text` contains the text (case-folded); others are listed in `details_json.other_scope_ids`. Use
  it when one file holds entries of several standards. A criterion without a term takes any entry.

The file is UTF-8 CSV with exactly this header, one entry per row:

| Column | Content |
| --- | --- |
| `register` | Name of the register; required. |
| `register_id` | Entry id, unique in the file; required. |
| `organisation` | Full name as registered; required. |
| `country` | Two-letter code, or empty. |
| `status` | `active`, `suspended` or `withdrawn`. |
| `scope_text` | Scope of the entry, or empty. |
| `valid_from`, `valid_until` | `YYYY-MM-DD`, both days included, or empty for no bound. |
| `source_url` | Public page of the entry; required. |

A wrong header, a bad cell, a repeated id or a blank line stops the command with the row number.

| Outcome | When |
| --- | --- |
| `confirmed` | An entry with the same full name is active and valid on the check date. |
| `contradicted` | Entries with the same name exist; all are withdrawn, suspended or expired. |
| `not_found` | No such entry, and the file is complete for a country where the entity has an `hq` or `site` presence. |
| `not_checkable` | Everything else; `details_json` holds the reason. |

Names are equal after folding case, accents, punctuation and spaces. `X` and `X Ltd` are different names.
An entry in another country than the entity's known ones does not count. Countries come from
`landscape presence-set` and `landscape presence-extract`.

## 3. Check it offline

Both commands run without network or database:

```sh
landscape validate --scope scopes/<name>    # exit 0 and a summary; 1 invalid; 2 missing
landscape schema --out .schemas             # JSON Schemas for editor autocompletion
landscape schema --file rubric.yaml         # print one file's schema
```

`landscape validate` prints the first error as `<file>: <field path>: <message>`.

Core genericity (no `_example` domain words in `core/`) is checked by a test; see [genericity-log.md](genericity-log.md).
