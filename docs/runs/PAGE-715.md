# PAGE-715: the method page says how the scope links were checked (round 716 / A2)

Base 11d6337. Aggregates only (D-003). Offline, 0 USD, no model call, no new judging.
**Result: with the field filled, the method page says: "Check of the links between accredited scope lines and columns: one LLM judge checked them; no qualified second judge confirmed them. No expert has
read them. Links judged: 834, of which not supported: 1." That one list item is the only difference from the round 715 map; the fill and every cell are equal.**

- **Field:** the `--scope-columns` file may have, beside `columns`, `"links_checked": {"judges": 1, "expert": false, "links": 834, "not_supported": 1}`. `judges` and `expert` are required; the two figures come together or not at all. `judges` counts only LLM judges that the maker of the file holds to be qualified.
- **Without the field** the page says that the file with the linking rules records no check. A malformed field stops `capability-map` with exit 2 before anything is written. No figure is fixed in code.
- **Seen on the real map** (23 providers, 67 columns, 1,541 cells: 345 with a value or listing, 134 checked and not listed, 1,062 blank), each compared file by file:

| Render | Files that differ | Text that differs |
| --- | --- | --- |
| Field filled, against round 715 | `pages/method.html` | the list item above, added |
| Field absent, against round 715 | `pages/method.html` | the list item "... records no check.", added |
| Without `--scope-lines`, against the base code | none | none |

- **Figures:** 834 and 1 are the first judge's ([SCOPE-713](SCOPE-713.md), [SCOPE-715](SCOPE-715.md)), LLM-built, no expert. The link that was not supported is still on the map, because the rules were not changed.
- **Left open:** (1) nothing ties the field to the rules, so whoever changes a rule must update or remove it; (2) the served map uses the private file without the field until it is replaced by the checked copy; (3) the page's first paragraph says that nothing is an expert judgment, which would need a change if `expert` is ever true.

Private, in `.agent-runs/716/live/page/`: `columns-v2-checked.json`, `site-checked/`, `site-nofield/`, `site-noscope/`, `site-noscope-base/`.
