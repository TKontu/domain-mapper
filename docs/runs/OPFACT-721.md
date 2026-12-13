# OPFACT-721: operator statements on the map (round 721 / A8)

Base c95c55c. Aggregates only (D-003). 0 USD, offline, no model call.

**Result: the first statement is on the map of round 720. It fills 1 cell and confirms 5, with 0 conflicts. No other cell changes.**
**Without the option all 7 output files are byte-identical to those of the base code and of round 720.** Not deployed.

| Whole map, 1,452 cells | Without | With |
| --- | ---: | ---: |
| Value or register listing | 331 | 331 |
| Operator statement only | 0 | 1 |
| Not offered (operator) | 0 | 0 |
| Checked, not listed | 134 | 134 |
| Blank | 987 | 986 |

The evidence of the 5 confirmed cells is unchanged, field for field.

**Deviation from the packet:** the operator added a second statement the same day. It confirms four more service cells, so the packet's "one confirmed" became five. The receipt is a fixed copy with digest 248ec42b...4fcb5 instead of 8b814c6a...5add.

## Choices the packet left open
- **Another value is not a confirmation:** if the operator states a value that differs from the one shown, both are shown and the cell is a conflict. The texts are compared, so "1 week" and "7 days" also conflict.
- **A column that the map does not show** stays hidden; the statement is listed in `fill.json`.
- **Register columns** are the accreditation groups, the country, and every fact column with a register receipt. A statement about one is refused.
- **Old figures `filled` and `pct`** count every cell that is not blank, so they include operator cells. `after_without_operator_statements` has the comparable ones.

## Separate tier: what was checked
Statements are applied after the columns are chosen. Only `capability-map` reads the file, and a test fails if other code does. No prompt, judge, label, gold, precision or export code refers to it. Map, matrix, compare and entity pages show date and receipt; the method page explains the source.

## Left open
- **No employees column exists on this map,** so such a statement is refused as an unknown column. The fuller sheet will need that column first.
- **Entity pages and 'not offered'** were seen only on the invented example: the real render has no entity pages and no `N`.
- The pages were run with a script, not looked at in a browser.
- **The later certificate list does not fit this format:** it would need the standard, certificate number, issuing body, scope, validity dates and the date of the check per row, and its own rule for accreditation columns, which refuse operator statements.

Private, in `.agent-runs/721/live/opfact/`: `statements.jsonl`, `render.sh` (all paths are arguments), `inputs.sh`, `compare.txt`, the three maps.
