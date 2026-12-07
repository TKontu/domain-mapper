# RD-02f: quote context for the support check (round 504, D-017 cause b)

RD-02d found 2 of the non-agreeing cells where the stored quote was literal but the scope that
sets the status sat in the heading or sentence just before it (cause b). This change stores that
context next to the quote and shows it to the judge. Offline only: no cloud or LLM calls, 0 USD.

## Rule

- `core.quote_context.quote_context(chunk_text, span, heading_path)`: the chunk's nearest heading
  (last `heading_path` element, at most 120 chars) plus up to one preceding sentence before the
  quote's grounded span (sentence boundaries `.`, `!`, `?` or a newline), joined by ` | `, capped
  at 300 chars (the sentence keeps its end). None when the quote is not located or both parts are
  empty.
- The literal quote is unchanged and stays the only grounding input.

## Where it applies

- `record_assessment` (flat and `--staged` assess) fills the new nullable `evidence.context`
  column for grounded quotes with a span; `migrate_additive` adds the column to existing
  databases. Ungrounded quotes and older rows stay NULL.
- `support_check.iter_items` reads it, and `build_prompt` adds a "Context before quote" block
  inside the untrusted-evidence fence when it is set. Rows without context get the same prompt as
  before, so answers recorded under `PROMPT_VERSION` `rd02-v1` stay valid; no version bump.
- Applies from the next assess run; no rebuild of stored cells (Op r481).

## Tests

`tests/test_quote_context.py`, 5 tests: heading plus preceding sentence; no heading, no prefix
or no span; the 300-char cap; `record_assessment` stores the context with the literal quote and
the support-check prompt carries both; prompt unchanged without context.
