# SITE-730: a resumed `site-columns` run keeps the statements of every provider

Round 731 / A2, base 1b697196. 0 USD: no model, no network. Aggregates only (D-003).

**Result: `site-columns --resume --entity X` now writes the latest outcome of every provider in `outcomes.jsonl` to `statements.jsonl` and `report.json`. Before, it wrote only X.** The cause was one filter after the run; it is gone.

- **Report:** with `--resume` the new block `resume` counts `selected`, `ran` and `kept`. The other counts cover the same providers as the file. `spend_usd` and `not_done` are still of this invocation only.
- **Kept providers whose text has changed:** their statements stay, since each has its quote, date and page digest, but the provider is named in `kept_text_changed` and in a warning. Every kept provider is checked, one provider's text in memory at a time, so nothing is left as "not checked". Kept providers whose last outcome has an error are named in `kept_in_error`.
- **`--search`:** `search.jsonl` already kept all providers. It now drops a record whose provider has no outcome (a stop between the two writes), so the two files agree. The provider is asked again later, from the answers already paid.
- **`dossier-extract --resume`:** not affected. It keeps stored providers that are not selected, and refuses if their bundle has changed. An existing test covers both (`test_resume_entity_filter_keeps_the_others`); no code change.

## Replay on a copy of the round 728 output and its store

| | `statements.jsonl` as that run left it | Rebuilt, 1 provider selected | Rebuilt, all 17 selected |
| --- | ---: | ---: | ---: |
| Providers counted in the report | 1 | 17 | 17 |
| Statements | 67 | 186 | 186 |

Nothing was asked, 0 providers have changed text, and `outcomes.jsonl` is unchanged. 10 of the 17 have a statement; the others were read without a find. Of the 186 rows, 159 are in the file that round 730 rebuilt by hand; the other 27 all belong to the cells it left blank by reading. The replay called the command with its model and database factories and sockets blocked, and with the two providers declared without a key.

**Cost and limits:** the check reads the text of all kept providers in each `--resume --live` run: 17 s for these 17 with a warm disk, up to 115 s on the first read. A run that asks a model was seen only with fakes in the tests.
