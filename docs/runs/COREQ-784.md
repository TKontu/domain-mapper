# COREQ-784: how many answers meet their rule once the passage around the quote counts? (`COREQ-783` b)

Round 784, 2026-12-19, 0 USD. Aggregates only (D-003); cells, texts, readings and scripts stay under `.agent-runs/784/readings/` (gitignored).
**Answers, judge and readings are all LLM-built; no domain expert has checked them.**

## Result

**Counting the passage would help, most of all where the second scope got nothing, but it explains only 5 of the 16 right cells that today's judge does not confirm.**

| 92 cells with quotes | Quotes alone | Quotes with their passage |
| --- | ---: | ---: |
| Meet their rule | 33 | 40 |
| Partly | 31 | 23 |
| Fail | 28 | 29 |

| Today's judge (words of the quote only) against the readings with passage | Cells | Meet | of these confirmed | Partly or fail | of these confirmed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Example run (GP-782) | 26 | 14 | 12 | 12 | 4 |
| Second scope, what the products do (GP-783) | 6 | 4 | 0 | 2 | 0 |
| First scope, sample (QUOTE-781) | 60 | 22 | 12 | 38 | 0 |
| **Together** | **92** | **40** | **24 (60%)** | **52** | **4** |

## Method

- Guide, sample and file order were fixed and hashed at 17:37:09 UTC, before anyone read a cell. The definitions of "meets", "partly" and "fails" are those of round 781.
- Cells: all 26 of the example run with a stored value, the 12 of the second scope on what the products do, and 60 of the 120 cells of QUOTE-781, drawn with a fixed seed.
- Two LLM readers per set, in separate contexts, without the judge's answers or the publish state. They first decided every cell from the quotes alone and stored that, then opened the file with the heading, the text before the quote and the passage. Where they differ, the lower verdict counts.
- Agreement: new cells 29 of 32 in both steps (kappa 0.83 and 0.81), sample 57 and 56 of 60 (0.92 and 0.89), not stated 6 of 6.

## What it shows

- **Second scope:** of the 6 answers with quotes, 1 meets its rule by the quotes and 4 do with their passage. The judge had refuted all 4.
- **No verdict moved away from "meets"** when the passage was added. 7 cells meet their rule only with it. 3 cells of the sample fell from "partly" to "fails", because the passage shows that the words speak of something else.
- **Why 16 right cells are not confirmed:** 5 need words of the passage; 4 had no usable judge answer (`JUDGERETRY-783`); 7 meet their rule by the quotes alone and were refuted or left unsure all the same. A judge that counts the passage can directly win the first group only.
- **Not stated:** in 1 of the 6 cells the pages do meet the rule, in 1 partly, in 4 there is nothing. So for 5 of the 12 cells on what the products do, the proof stands on the stored pages, and none was published.

## Limits

- 92 cells, of which only 6 are from the second scope: its 4 of 6 is a sign, not a rate.
- The readers saw the same cell twice, so step 2 is not independent of step 1. Step 1 could not be influenced by step 2.
- 60 of the cells were read before, in round 781, from the quotes alone: 52 of 60 verdicts are the same now, 6 went from "partly" to "meets". Readers differ between rounds by about as much as the passage adds in this set, so compare a new judge only with the readings of this round.
- The sample holds only answers that had been withheld before round 781. The published cells of the first scope are not in it.
- The passages are what the judge is already shown. Other pages of the same site were not counted.

## Next

The pass rule for a judge that also accepts words copied from the passage and the heading (`COREQ-783` c), fixed before any call, with these readings as its reference: it has to confirm more than 24 of the 40 and at most 4 of the 52. Then one paid run, estimate first.
