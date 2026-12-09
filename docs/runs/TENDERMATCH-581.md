# TENDERMATCH-581: TED awards matched to entities as a track record (r581/A6)

Loop-manager ruling r581 (on TEDLIVE-581): match award winners to scope entities by business
id, then name; report matched awards per entity as a track record (award date within the last
5 years), source tier `third_party`. Offline work; no live request was made.

## What was built

| Part | Where |
| --- | --- |
| Pack config: `tender_query` (`cpv` 8 digits, optional `-check`; `countries` ISO alpha-2; `years` 1–20, default 5) on a source with `adapter: ted_api` (required there, refused elsewhere) | `core/scope_pack.py` `TenderQuery` |
| Example entry `example_tenders`: CPV 79530000 (already public), no country | `scopes/_example/sources.yaml` |
| Pure matcher: checkable identifier first, then normalized name (NFKC casefold, punctuation, bracketed notes, leading/trailing legal forms oy/oyj/ab/ltd/gmbh/…); a name shared by >1 entity is `ambiguous`, never stored | `core/tender_match.py` `match_award` |
| Window: on/after the same calendar day `years` back, not in the future | `window_start`, `in_window` |
| Store: additive table `tender_award_match`, unique `(entity_id, notice_id)`, `source_tier` `third_party`, receipt = notice id + notice URL + fetch UTC + source id + run id | `TenderAwardMatchRow` |
| CLI: `landscape tender-match --scope PACK [--apply] [--limit N]` (dry run default) | `app/cli.py` `run_tender_match` |
| Export: JSON `track_record` = count, newest award (notice id, date, buyer, URL), tier | `run_export`, `track_records_many` |

Count line: `awards N outside_window N matched_by_id N matched_by_name N ambiguous N unmatched N
stored|would_store N`; each ambiguous notice is named on stderr with its candidate entity ids.

## Winner identifier

Neither the TED v3 fixture nor TEDLIVE-581 / FILL5-578 document a winner business-id field, so
`adapters/ted_api.py` is unchanged and the production caller passes no winner ids:
`matched_by_id` stays 0 until a confirmed field is added (residual). The matcher already
supports ids and is tested with them.

## Not done here

- Private CPV list and the live M1 run: a later private PR + lane (scopes/fa untouched).
- CSV export and mosaic pages do not show the track record (JSON export only).
- A dry run on the real CLI still issues the TED query (read-only, public); tests inject a fake
  transport, so no test makes a live request.
