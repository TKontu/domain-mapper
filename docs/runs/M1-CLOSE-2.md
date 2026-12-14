# M1-CLOSE-2: the frozen delivery of the M1 map

## Result (round 731, 2026-12-14)
**Delivered:** the capability map and its method note are on the review hub as `domain-mapper-m1` (static files, no server). 0 USD, offline, no model call. Figures are LLM-built, no expert.

| Check | Result |
| --- | --- |
| Map rendered anew with engine 1b697196a039 | every cell, the fill figures and the plain table equal the refresh's final map; only the phone layout differs |
| Frozen inputs (store, export, statements and nine more) | 12, unchanged by the render, digests in the manifest |
| `build.sh --final` | 12 files and the manifest, 30 inside links alive, no sentence waiting |
| Figures by other queries | 19 of 19 equal, and the page count of all 23 providers |
| Browser, files and as served, 1440 and 390 px | no outside request from the files, no script error, no page or card wider than the screen |
| Served files against the build | same digests (5 of 13 files compared) |

- **Content:** 346 of 1,541 cells known, 134 checked and not listed, 1 on the operator's word, 1,060 blank; 192 of the 346 rest only on the provider's own pages. 61 of 336 answers to the fixed questions can be published, 34 are held back.
- **The four cells left out by hand** (3 prices, 1 time) are blank on the delivered map.
- **The four sentences** that needed a judge were written by the planner (an LLM, no expert) from the records of the crawl and the refresh.
- **Digest of the manifest (SHA-256):** `0ac89ff5d134bb7f3faf78710fac717272b977c80b7d49eedaaa14819d46b090`. It holds the digest of every file and input. Git tag `m1-delivery` names the engine commit and this digest.
- **Where:** private, in `.agent-runs/731/live/`: `final/` (served), `frozen/` (inputs), `tool/` (builder as used), `render.sh`, `deliver.sh`. Both folders are read-only; the hub serves `final/` directly, so do not move or delete it.
- **Seen and left as it is:** on the map page the key calls the group of service columns "Other", and one cell shows a degree programme as its first quote although better statements lie behind it. Maintenance at most.

**Later the same day:** after operator feedback the hub serves the same data in a new layout (docs/runs/M1-LAYOUT-731.md), from `.agent-runs/731/live/m11/final`. The version described here stays frozen under its tag.

The rest of this note is the state before the final build.

## Prepared in round 728

Round 728 / A4, base 8c99a6c. 0 USD, offline, no model call. Aggregates only (D-003). **Nothing is deployed, tagged or linked on the review hub; the final build waits for M1-CLOSE-1.**

## What the delivery holds
- **The capability map:** a whole copy of the export. `index.html` leads to it. In the copy of the styled pages the tabs point to files, a tab without a page is removed, the note is linked and the flag form, which needs a server, is hidden.
- **`note.html`, the method and coverage note,** from the report template: what is covered, sources and their strength, how an answer gets on the map, what is held back, what public sources cannot tell, open gaps. Strength and limits are marked as LLM-built, no expert.
- **`figures.json`:** each figure of the note with the rule that computed it.
- **`manifest.json`:** size and SHA-256 of every file, its source, every input and every build script; engine commit and date.

## The command (private, in `.agent-runs/728/live/deliver/`)
```sh
# the first sqlite file must be the store that the map was rendered from
ENGINE=CHECKOUT ./build.sh [--final] MAP_DIR STORE... OUT
```
STORE also takes the gated export (`export --publish-gate --unit-rows`, JSON) and the pack's `rubric.yaml` and `scope.yaml`, recognised by content; other files are only hashed. `trial.sh OUT` is the trial with all paths.

It refuses: a missing input; an OUT that is not empty; a store still being written; a map page that differs from `fill.json`; a page quoted on the map that the first store does not hold; an export that fits no given store; a typed figure in the note; a dead link; anything loaded from outside.

**`--final` also refuses** a changed engine checkout and every sentence that waits for the final data. Four always need a named judge in `settled.json`, valid for one map digest: what the refresh changed, which providers keep older pages, which cells were left out by hand, and the main gaps. A missing export or `scope.yaml` is a fifth and sixth.

## Trial: the round 726 map
| Check | Result |
| --- | --- |
| Build | 12 files and the manifest, 5 inputs, 30 inside links alive, 4 sentences waiting |
| Same inputs twice | identical; with another date only the date and the digests that follow from it differ |
| Refusals tried | 8 of 8 right, `--final` with waiting sentences among them; with test sentences `--final` builds |
| Figures checked by other queries | 18 of 18 equal, and the page count of all 23 providers |
| Headless browser, files only, 1440 and 390 px | all tabs, the evidence panel and the links both ways work; no outside request, no script error |

The note says: 345 of 1,541 cells known, 134 checked and not listed, 1 on the operator's word, 1,061 blank; 191 of the 345 rest only on the provider's own pages. Of 336 pairs of question and provider 60 answers can be published, 17 are held back and for 259 nothing was found.

## Left open
- **The answers to the fixed questions are not on the map pages,** apart from accreditation; the note gives counts only.
- **Matrix page on a phone:** it has no viewport line, so it shows as a small desktop page. That is the renderer's, left as it is.
- The engine commit is the HEAD of ENGINE at the build; the map itself does not record which commit rendered it.
- A quote on another address than the provider's registered one can be its second site or another organisation; the note says that it cannot tell.

## Steps for the final build
1. After M1-CLOSE-1: render the map, leave out by hand the cell named in TEXT-725, export from the same store.
2. Run without `--final`, read the note, write `settled.json` with the digest that the command prints.
3. Run with `--final`, look at both pages, tag, then `review link` and the end of the old lane.
