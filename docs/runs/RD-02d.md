# RD-02d: causes of the two-judge non-agreement and an extractor fix (round 502, D-017)

**Input:** a copy of the RD-02c database (round 502 A2): `support_check` answers of judge 1
`deepseek-v4-flash` and judge 2 `MiniMax-M3.1-Flash`, prompt version `rd02-v1`, on 24 cells that
both judges answered. The original database was not opened for writing. Counts only (D-003); the
examples are paraphrased and name no entity or value.

Per-judge cell verdicts were recomputed with `core.support_check.cell_verdict`. They match RD-02c:
14 cells confirmed by both judges and 10 not agreed (4 refuted by both, 5 split
confirmed/refuted, 1 judge 1 unsure / judge 2 confirmed).

## Method

For each of the 10 cells, the stored value (status and rationale), every grounded quote and about
300 characters of chunk text on each side of the quote were read. Each cell got exactly one cause,
the one that decided its verdict:

- (a) extractor over-reach: the quote does not support the stored value.
- (b) quote span: the support is in the neighbouring text, outside the stored quote.
- (c) entity attribution: the quote is about another subject (a parent organisation, a product,
  or a customer), not the entity of the cell.
- (d) judge strictness: the quote supports the value and the refuting judge is wrong.

The classification was done by one LLM agent (this lane). No expert reviewed it.

## Causes

| Cause | cells | both refuted | split / unsure |
| --- | --- | --- | --- |
| (a) extractor over-reach | 7 | 3 | 4 |
| (b) quote span | 2 | 0 | 2 |
| (c) entity attribution | 1 | 1 | 0 |
| (d) judge strictness | 0 | 0 | 0 |
| **Total** | **10** | **4** | **6** |

Which judge did not confirm the cell (refuted or unsure), by cause:

| Cause | judge 1 only | judge 2 only | both |
| --- | --- | --- | --- |
| (a) | 2 | 2 | 3 |
| (b) | 2 | 0 | 0 |
| (c) | 0 | 0 | 1 |
| **Total** | **4** | **2** | **4** |

Within (a), 3 of the 7 cells have a stored status of `silent`, and they still keep the quotes the
extractor chose for the higher status that a gate dropped. Two came from the subject gate
("best quote subject is adjacent") and one from the verifier downgrade. A quote picked to show a
claim cannot support "not stated", so these cells can never be confirmed. All 3 are split cells.
Of the other 4 (a) cells, 2 hold a status lowered by the verifier while the rationale still
argues for the extractor's higher status, 1 claims a capability the quotes never mention, and 1
holds an extra quote that is not about the activity the criterion asks about. The first 3 are
refuted by both judges; the last is split.

Paraphrased examples:

- (a) A "no case studies stated" cell kept a quote describing a named customer project.
- (b) An accreditation quote is literal, but the scope that sets the status (which inspection
  type) is in the heading and sentences just before it.
- (c) Customer case titles of a whole research organisation were stored for one of its units.

## Fix (dominant cause a)

`core/assess_staged.py` `_silent`: an outcome stored `silent` (verifier downgrade, subject gate,
missing inventory/self quote, or the extractor's own silent) now keeps no quotes. A silent cell
then has no grounded evidence. Support check and export treat it as having no claim to check
(`unchecked`), not as a claim that its quotes fail to support. The verifier's reason and the
gate note are still kept in the rationale. Offline tests:
`tests/test_assess_staged.py::test_downgrade_to_silent_drops_quotes_of_the_discarded_status`,
`::test_subject_gate_silent_drops_quotes` (failing before the change, passing after).

## Before / after (counted, no re-judging)

The fix affects only stored silent cells. The 3 silent cells among the 10 would carry no quotes,
so the judges would not answer them. No cloud call was made: their old answers were simply taken
out of the count. No USD was spent.

| | cells with both judges | confirmed by both | refuted by both | split / unsure |
| --- | --- | --- | --- | --- |
| Before (RD-02c) | 24 | 14 | 4 | 6 |
| After the fix (counted) | 21 | 14 | 4 | 3 |

The fix takes effect on the next assess run. Existing rows keep their quotes until then. The
remaining 7 non-agreed cells are (a) 4, (b) 2 and (c) 1. Widening the quote span (b) and adding an
entity anchor (c) are left for later work.
