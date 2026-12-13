# REPARSE-722: stored pages can be parsed again without losing answers

Round 723 / A4, base f4794ed9. 0 USD, offline, on a copy. Aggregates only (D-003). The answers are LLM-built, no expert.

**Result: `landscape rechunk --keep-answers` parsed all 41 providers again; plain `rechunk` refuses 21 of them. Every one of the 1,652 citations whose quote stood literally in its chunk still points to a chunk of the same page that holds it (597 of 1,670 citations moved); no reference points to a chunk that is gone.**
But the answers do not stay *current*: the text changed for 19 of 21 profiles. **Recommendation: wait for the next full crawl** (below).

## Rules
- **Unchanged chunk** (same text; only the text is embedded, not the heading path): keeps its row and id, so also its vector, citations and retrieval rows.
- **Citation with a quote:** moves to the new chunk of the same snapshot that holds the quote literally. More than one: the first in page order with the old heading path, else the first in page order.
- **Reference without a quote** (retrieval rows, `market_presence.evidence_id`): moves only to a chunk with exactly the same text. A retrieval row says what the model was shown, so a longer or shorter chunk would be wrong.
- **Otherwise** the old chunk stays behind the new ones and the citation is listed.
- One provider is one transaction, boilerplate removal included. `--dry-run` is the same transaction rolled back, so on SQLite it takes the write lock.

## Where chunk ids are stored
`evidence`, `assessment_retrieval`, `market_presence.evidence_id`, and in JSON `entity_brief.roles_json`, `offering.markers_json`, `offering.verifier_json`: all handled, also for profiles left on a merged provider. Not handled: `page_note` (places on a page; some old rows hold ids that no code follows) and free text of 33 answer rationales that name a chunk number. Boilerplate removal, also after a crawl, now spares chunks that only a profile or presence row cites.

## On the copy (1,584 snapshots, 6,778 chunks), checked by an own query
| | Total | In place | Moved | On a kept old chunk |
| --- | ---: | ---: | ---: | ---: |
| `evidence` quotes | 382 | 302 | 78 | 2 |
| Profile citations (three JSON columns) | 1,288 | 769 | 519 | 0 |
| Retrieval rows | 5,001 | 4,171 | 0 | 830 |

- 18 evidence quotes were not a literal part of their chunk before either; each still points to the same chunk with the same text. The 2 kept quotes are among them.
- Answers, verdicts, profiles and all other tables are the same but for those ids and `snapshot.parsed_chunks`. The dry run printed the same counts as the run and changed nothing; a second run changed nothing.
- 1,116 snapshots were parsed; 444 have no raw file and 24 do not parse without the PDF service. Present text changed on 842 snapshots of 34 providers.
- **Chunks:** 7,584 present and 266 kept old ones on 183 snapshots. Of the 3,849 old chunks on parsed pages 2,270 keep their text (59%; TEXT-721, older store: 1,571 of 3,042).
- **Vectors:** this store has none (`embedding` is JSON null, `embedding_model` NULL on every chunk), and neither has the store of TEXT-721: its "all embedded" is wrong. So 0 were reused and all 7,584 chunks are to embed; in an embedded store it would be 2,413. Real reuse is shown in tests with invented vectors.
- About 2 minutes for all; largest provider 1,028 chunks after the run; peak memory 177 MB.

## Kept old chunks are not searched
A parse numbers its chunks from 0 and stores their count in `snapshot.parsed_chunks`; boilerplate removal changes neither. So a kept chunk is one with `seq >= parsed_chunks`, without a schema change. NULL means never parsed this way, and nothing is hidden. Keyword and vector search, digest, input hashes, screening, neighbours, receipts, presence, snapshot comparison, dossier pages and `index` leave them out. Before the run all readers give the same values as the base code on all 39 providers with pages; after it, the same as with the 266 chunks deleted.

## Staleness and cost
Moving ids alone makes nothing stale: the digest and input hashes read no citation. Changed text does.

| By the code's own rules | Before | After | Rebuild, expected | Upper |
| --- | ---: | ---: | ---: | ---: |
| Stale profiles, of 21 | 2 | 19 | 1.00 USD | 5.57 USD |
| Answers with another input hash, of 324 | 0 | 296 | 2.48 USD | 8.08 USD |

Expected: mean logged cost per profile and per asked answer (261 of the 296; the rest is closed without a call). Upper for profiles: the plan of `understand`. `assess` has no estimate, so its upper uses the same cost module at the mean logged prompt size, 3 votes and a verifier call. A new profile can open or close questions.
**Why wait:** the run is free, but then nearly all answers are stale, and a crawl makes them stale anyway, with the new parser and also for the 444 snapshots without a raw file. Run it before that only right before a paid rebuild; the 2 profiles that are stale already are the first candidates.

## Left open
- Exercised on SQLite; the rules' tests also ran on a scratch PostgreSQL 16, not the full store.
- Do not run it beside `assess`, `understand` or `crawl`: a citation written meanwhile is not seen.
- Plain `rechunk` still refuses only for `evidence` and retrieval rows; a provider cited only by a profile loses those ids, as before.
- Stored source labels and quote contexts are not derived again. Offline probes in `scripts/` do read kept chunks.
