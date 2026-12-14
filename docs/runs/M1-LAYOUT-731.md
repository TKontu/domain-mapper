# M1-LAYOUT-731: new layout of the capability map pages

Round 731 / A3, after the operator's feedback of 2026-12-14. Layout only, 0 USD, offline, no model call. Aggregates only (D-003).

## What changed
- **Colour says where an answer comes from.** The state of a cell is computed once (`core.capability_map.cell_kind`) and is the new field `c` of the page data. Overview, matrix and compare show the same legend with counts. Each state has a pattern as well as a colour. Text on a tinted cell has a contrast of at least 4.5:1 in both themes (tested).
- **Operator statements** are a corner dot in the cell; the words are in the tip and the drawer. The sentence on the overview is short, the full one stays on the method page.
- **The overview is one table:** providers in rows with a sticky name, topics as narrow columns of 13 px boxes under their group, names written upwards. Filter, group-by, sort, search and highlight work as before; arrow keys move between cells, Enter opens the evidence. Rows are no longer grouped by country at the start.

## Checked on the real map (frozen inputs of the delivery)
| State | Cells |
| --- | --- |
| From the provider's own site | 192 |
| From another site | 12 |
| From a register (accreditation, business register, identifier) | 142 |
| Checked, not listed | 134 |
| Not disclosed | 0 |
| Operator statement only | 1 |
| Blank | 1,060 |
| All | 1,541 |

- The classes equal those of the method note's builder. Page data without `c` equals the delivered map on all three pages; `fill.json` is equal.
- All HTML together is 10% smaller, the overview 25%; compare and the plain table grow by 3%, the method page by 8 kB (shared style and script).
- Headless browser, light and dark, 1440 and 390 px: all 67 columns fit at 1440 px, no page is wider than the screen, no script error. The delivery builder accepts the new pages (draft build).

## Good to know
- A cell takes its strongest source: register, another site, own site. Without a known address of the provider, or without quote and receipt, it is "Source not known"; the real map has none.
- At 1440 px 2 topic names and 10 provider names are cut, on a phone 7 and 5; the full name is in the title.
- The matrix page had no sticky names and hid its group headings; both are fixed, as the operator took the first for granted. On phones the top bar of every site page now scrolls away.
- Entity pages use the same colours; no entity page was in this render. The delivered site is unchanged until it is built again.
