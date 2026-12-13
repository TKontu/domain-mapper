# ASSESS-724: answers of a unit that rest only on pages of the group are withheld by rule (round 725 / A2)

Base 580e517. Aggregates only (D-003). Readings are by an LLM (the executor), not an expert. Cost 0 USD, no model called.
**Result: `landscape export --publish-gate --unit-rows FILE` withholds an answer of a declared unit when none of its quotes is on a page of the unit, whatever the judges said.**
**The wrong answer of ASSESS-723 is withheld although its confirming verdicts are in the store. Three more answers of the same provider, published until now, are withheld too.**

## Part (a): the rule
Publishable answers of the 3 declared providers, by the page rule of `core/unit_rows.py`:

| Store | Publishable | All quotes on unit pages | Part of them | Only group pages | Quotes without page text |
| --- | ---: | ---: | ---: | ---: | ---: |
| handed over (`store-new`) | 8 | 4 | 1 | 3 | 0 |
| with the verdicts taken out of it (`store-run`) | 9 | 4 | 1 | 4 | 0 |

One declared provider has no publishable answer.

| Same 324 pairs | Answered | Publishable without the option | With it |
| --- | ---: | ---: | ---: |
| `store-new` | 77 | 67 | 64 |
| `store-run` | 77 | 68 | 64 |

- **The withheld answers, read:** the rule is right in all 4. They cite a case study, a claim of fast service, a claim of independence and a list of methods, each of the whole group. The claim of independence is the closest to too strict: it may hold for the unit, but no page says so.
- **Partly on group pages (1 answer):** it stays published with the reservation `unit_partly_group_evidence`, the status `mosaic` gives the same case. The export keeps all its quotes, because `mosaic --unit-rows` needs them to remove the group's quotes and the topic score. Read: right, its other quote names the unit.
- **Order:** the gate's own reasons come first. Only grounded quotes count, as for `origin`; register evidence always counts.
- **Reasons:** `unit_group_evidence`, `unit_no_page_text`, `unit_no_evidence`; each has a count in the summary.
- **Without the option** JSON and CSV are byte for byte those of the base. `--unit-rows` without `--publish-gate`, or with a store that is not a sqlite file, exits 2.
- **Consumers:** `mosaic`, the provider pages and `compare` now show these reasons in words; `compare` also shows the reservation. `capability-map` stopped with an error on any gated export, because of its summary line; fixed. Its map is the same from the plain, the gated and the unit-gated export.

## Part (b): the 6 answers where the readings differ
All 14 answers were read again strictly: 7 right, 6 unclear, 1 wrong, the counts of round 724. 4 of the 6 belong to the question on work at the customer's site.

- **What is missing:** in those 4, that the equipment had failed or was damaged; in 1 of them also that the work is on site. In the other 2, one of two named methods, and the use the question asks about.
- **The judge's prompt is too loose.** It sees the question and "offers this service", but neither the pack's definition of the service nor that every condition must be stated. It accepted 13 of the 19 quotes; the text it was given states every condition for none of them.
- **The question does not match the pack:** its wording is narrower than the definition. The rule that one accepted quote is enough is not the cause.
- **Proposal, for the operator:** show the judge the pack's definition and its exclusions, and let it confirm only when every part is stated. Expected by reading, not measured: 2 of the 6 become right, 4 are withheld, none of the 7 right ones is lost; 64 publishable become 60. Nothing was changed.

## Open
- 10 publishable answers belong to 3 providers whose name on the map looks like a unit of a larger body and that are not declared (LLM-read). Their quotes are on the unit's own site or page.
- An answer counts as partly on unit pages also when the judge accepted only its quote from the group page. No such case today.
- In a cell with a register result, `mosaic` and `compare` show that result in place of the reservation, as before. The 1 partly answer is such a cell.
- The option must be given: a gated export without it still publishes these answers.

Private: `.agent-runs/725/live/unit/` (`proposal.md`, `reading-strict-725.csv`, `exp/`, `measure.py`, `diff324.py`).
