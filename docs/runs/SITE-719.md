# SITE-719: purge of two more barred sites (round 720 / A3 and planner)

> Replaced: by the ruling of 2026-12-13 stored pages of an excluded site stay in use and `site-purge` is gone, see SITE-721.md.

Ruling of 2026-12-13 (SITE-707 rule). Base 928ba8c. Aggregates only (D-003), 0 USD, no model call, no site opened.

**The originals in use are purged. The purge was first proved on copies; the planner then reviewed the list and ran it on the originals on 2026-12-13. Older run data is not purged yet.**
**Open: one of the two providers loses its map row. It has no public-register fact, and the map drops a provider without any fact.**

## What the purge removes

| Target | In the list | Concerned | Removed |
| --- | ---: | ---: | --- |
| Stores | 17 | 17 | 100 pages and 219 chunks each; 1,135 to 1,178 rows in all per store |
| JSON and JSON Lines files | 103 | 41 | 2,152 entries; 18 rewritten |
| Raw files in the shared store | 1,381 | 77 | 77 (none is used by a page of another site) |

- Per store also 129 to 132 assessments, 34 to 40 evidence rows, 7 briefs, 26 offerings and 37 to 40 work units. 2 assessments stay as holders of a confirmed register check.
- The list follows round 707: the directories of the map inputs, then the site statements, the store of TEXT-717, the search and the stores and exports of ASSESS-717. 48 of the 77 raw files are named by these stores, 29 by 3 older stores that are only read.
- **`site-purge` cannot see the stored search answers,** because that file holds no address: 12 answers, 1 outcome and 2 records go with a small private script, by stored keys, after the purge.

## Proof on the copies
- Before `--go`: every target was inside the copy directory, no link, no file shared with an original.
- A second dry run finds nothing. 1,967 sentences of the pages and of texts derived from them: 0 hits in the purged copies (the 3 older stores, which are only read, aside).
- The originals have the same checksums as before, and a new dry run on them gives the same list.
- The map from the copies is the one CRAWL-718 measured, file for file: 290 / 15 / 773 of 1,078 comparable cells, before that 303 / 15 / 832 of 1,150. 13 cells are lost and one column goes. Details: GRID-716.

## The run on the originals
- **Review before it:** in each of the 17 stores exactly 100 pages are on excluded domains; of 301 stores looked at, none uses one of the 77 raw files for a page of another site; all checksums were unchanged.
- **Result:** every store has 100 pages less and passes its integrity check, and a second dry run finds nothing. The map from the purged originals equals the one from the copies, file for file.
- **Copies made in the same round** (3 stores and 2 exports of ASSESS-719) were purged with a list of their own: 100 pages and 1,161 rows per store. The store that docs/runs/ASSESS-719.md names therefore has a new sha256, `557173c3ccd48691e16d9f51f4c44bf533850c2e56a2a8675d7e78c1fcaedd83`.

## The two rows
- **First provider: stays,** on two confirmed register checks and the register's scope lines. The provider of round 707 stayed in the same way; nothing was done for it.
- **Second provider: its row goes.** Its register check was never possible (country not known), so nothing public is stored. The map takes its rows from exports and accepted items and has no way to name a provider that must stay.
- With the row kept empty the map would read 290 / 15 / 822 of 1,127, whole 331 / 134 / 1,053 of 1,518 (a what-if, with one empty line added to the export).

## Left open
- **A code change or a register fact** for the second row, before the map is served.
- **Not cleaned by the purge, same directories:** 160 rendered map pages and 6 notes, tables and logs with such sentences. They need a deletion of their own.
- **Older data:** 252 stores outside the list hold such pages. This work did not change the served map.

Private, in `.agent-runs/720/live/site/`: `targets.json`, `dry.log`, `go.sh` (the exact command), `purge-go.log`, `purge-after.log`, `targets-a2.json`, `copies-go.log`, `other-files.json`, `stores-scan.json`.
