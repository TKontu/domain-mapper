# UNIT-699: assessments of unit rows count only the unit's own pages (round 699 / A2)

Follow-up of UNIT-698. Base fc21d22. Aggregates only (D-003), 0 USD, no model call, no network.
**Result: in one private render, none of the 1 and 8 criteria that rested on group pages still shows
a status, quote or score on the entity pages or in the mosaic. The map is unchanged: 258 of 1,035
(24.9%) filled.** Nothing was published.

## Rule

`landscape mosaic --unit-rows FILE` reads the same private declaration as `capability-map` and uses
the same page rule and page-text reader. It is applied when the pages are rendered; the store and the
export file are not changed. For a declared row:

- Evidence counts when its page is on the checked list or the stored text of its own snapshot names
  the unit. If that snapshot has no text, an identical snapshot of the page is used. Register evidence
  always counts.
- A criterion without counting evidence shows as not stated, with the reason "the stored evidence is
  about the group, not the unit". There are separate reasons for a page without stored text and for a
  status that has no evidence at all.
- A criterion with part of its evidence keeps its status and shows only that part. The cell says that
  the status may rest on the removed part. This run has no such criterion.
- The rationale, confidence, search receipt and origin go with the removed evidence. Silent criteria
  without evidence also lose their rationale and receipt, because both describe pages that nobody
  tied to the unit.
- Topic scores of the affected topics are not shown. They are not recomputed.
- Of the facts, only register values are shown. All facts of the two rows are register values today.
- Register outcomes stay.

## Excluded

| | Criteria excluded | Evidence rows excluded | Without stored text | Topic scores withheld |
| --- | ---: | ---: | ---: | ---: |
| Provider 1 | 1 of 18 | 2 of 2 | 0 | 1 of 10 |
| Provider 2 | 8 of 17 | 15 of 15 | 0 | 6 of 10 |

## Before and after

"Before" is the same render with the mosaic made without the rule.

| | Before | After |
| --- | ---: | ---: |
| Provider 1, disclosed criteria | 3 of 16 | 2 of 16 |
| Provider 2, disclosed criteria | 8 of 16 | 1 of 16 |
| Excluded quotes found on any of the 28 pages | 17 of 17 | 0 of 17 |
| Map cells filled | 258 of 1,035 | 258 of 1,035 |

- What stays disclosed comes from the register: 2 criteria of provider 1 and 1 of provider 2. One more
  criterion of provider 2 now counts as "register checked, not listed"; before, it counted as
  evidenced because of its group-based status.
- Only three pages differ: the two entity pages and the mosaic. In the mosaic the 20 other provider
  rows are identical; the disclosure rate in 7 column headers is lower. `--knowable-only` drops the
  same columns as before.
- The map page is byte-identical to the UNIT-698 one, so `capability-map --entity-pages` keeps the
  rule when it is fed with the new pages.
- Without the option, the mosaic and 39 entity pages are byte-identical to those of the base commit.

## Other pages

| Page | Shows the assessments of these rows |
| --- | --- |
| Map, matrix, compare and method pages of the render | no |
| `landscape compare` (not in this render) | yes: statuses, quotes and scores; has no `--unit-rows` |
| `landscape market` (not in this render) | no statuses or scores; uses segments, countries and offerings |
| `landscape matrix` (not in this render) | no; shows the stored offerings |

## Residuals

- `landscape compare` should not be used for a declared row until it has the same option.
- The offerings, segments and screening verdict of the two rows also come from group pages. The
  abstain reasons of the silent criteria ("not in the inventory", "not addressed") rest on them and
  are still shown; they claim nothing about the unit.
- `capability-map` cannot tell whether the entity pages and the mosaic it is given were made with the
  rule. `mosaic` must be run with the option first.
- `mosaic --review-root` keeps existing entity pages. It warns when one belongs to a declared row;
  `--refresh-own` rewrites the pages that mosaic wrote.
- `capability-map` does not filter a fact filled from a page, while the mosaic now hides it.
- A name on a page does not prove that each statement on the page is about the unit.
