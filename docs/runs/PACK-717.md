# PACK-717: one long text piece no longer drops the evidence after it (round 718 / A3)

Base 9d4d1b1. Aggregates only (D-003), offline, 0 USD, no model call.
**Result: 36 of 311 stored answers on the map (12%) lost evidence that would have fitted. The limit for a change was more than 5, so packing now skips a piece that does not fit and goes on.**
**No answer has changed yet.** Of the 36, only 2 gain a piece that contains a search word of the question, and none of the 24 'silent' ones does. Expect few changed answers.

## The count

The rule and the limit of 5 were written before counting (sha256 `896543d9...`). Population: the latest answer per provider and question. The rank order is stored, so it was not rebuilt.

| | Map store | Round 717 certificate store |
| --- | --- | --- |
| Latest answers | 341 | 341 |
| Counted (rank order stored) | 311 | 311 |
| Lost a piece that fits | 36 | 37 |
| Pieces / characters now added | 41 / 73,557 | 43 / 81,151 |
| Answers where an added piece ranks above one that still stays out | 15 | 16 |

- The 36 cover 13 providers and 16 questions: 24 silent, 5 not stated, 5 stated, 2 weak.
- 30 answers have no stored rank order and are not counted: 6 had no pages, 7 were closed before the question was asked, 17 store none.
- **Check:** packing again with the old rule gives the stored number of left-out pieces for 179 of 179 answers that store it. The other 132 counted answers store no number; for them the limit of 12,000 characters is assumed.
- With the new rule all counted answers stay within 12,000 characters. As before, the line breaks between pieces are not counted; with them one answer of the 36 comes to 12,001.

## The change

`pack_chunks` skips a piece that does not fit. Rank order, the header cost and the true count of left-out pieces stay. A top piece that is too long is still cut and used alone: the cut piece fills the limit, so nothing could follow it (1 of 311 answers).

| Caller | What changes |
| --- | --- |
| Question extraction (single, staged, batch, presence) | more pieces where a long one was in the way; a batch can split into more calls, its own limit holds |
| Verification | single path packs the same input with the same function, so it sees the same pieces (new test); staged path gets the extractor's pieces |
| Neighbour context (option) | gets only the room left, so a real piece now goes first |
| Attribute extraction | same rule; no such run in the map store, so no count |
| Silent audit (limit 8,000) | no edit there; 62 of 268 cells would see more (73 pieces; ranking rebuilt by keyword search; 14 cells not rebuilt) |
| `gate_attrition.py` | assumed that packed pieces are the top ranks; fixed. It packs again by the new rule, so it now counts answers it cannot confirm (29 of 40 on the map store) |

## Resumed runs

- The stored input hash does not contain the packing rule. **A finished answer stays finished: a rerun skips it and keeps the old evidence.** Only new, failed or changed units use the new rule, so a resumed run can hold both kinds.
- Telling them apart: pack again and compare with the stored number of left-out pieces. Answers without that number are older than this change.
- The version was not raised on purpose: that would reopen every answer and pay for all of them, while 12% are touched. ASSESS-717 must reopen its chosen pairs on its store copy.
- Model replies are not cached, so no old reply can meet a new prompt.

Private, in `.agent-runs/718/live/pack/`: the rule, scripts, counts, and `map-pairs.csv` and `cert-pairs.csv` (the pairs for ASSESS-717, with a mark where an added piece has a search word).
