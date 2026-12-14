# M1-CLOSE-2: one command for the frozen delivery (prepared, trial only)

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
