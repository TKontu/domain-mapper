# SITE-722: the purged site data, restored on copies (round 721 / A7)

Base c95c55c, main b63b3ae merged in. Aggregates only (D-003). 0 USD, offline, no model call. The executor changed no original; **the planner put the restored files in place on 2026-12-13:** 73 files, every checksum verified, and the map from the live files equals round 716 file for file.

**Result: the two sites of SITE-719 are back on copies in all 20 stores, with every page and chunk. Of the provider group of SITE-707 no page text was found; only 18 derived export rows survive.**
**The map from the restored copies is the map of round 716, file for file. The dropped provider row is back.**

## Recovered

| | Two sites (SITE-719) | Provider group (SITE-707) |
| --- | --- | --- |
| Pages | 100 of 100 | 0 of 36 |
| Chunks | 219 of 219 | 0 of 164 |
| Stores | 20 of 20; 6 lack a few later answers | none |
| JSON and JSON Lines files | 38 of 45 exact, 5 nearly, 2 not | 18 export rows, in 5 files |
| Stored search answers | 12 of 12, exact | none existed |
| Raw files | 10 of 77 | 0 of 10 |

- **Source:** older stores and exports that the purges did not reach. "Exact" means the sha256 recorded before the purge.
- **Stores:** 7 are exact copies, 7 have their rows put back and equal the recorded counts, 6 are short. 1,135 rows per store return with their original ids, and 2 rewritten rows get their old values. There was no id conflict, no other row changed, and integrity and foreign keys are sound. On the 7 stores with an exact copy, the script gives the same rows in every table.
- **Group:** the 18 rows come from the git history of the private pack. With them, 5 exports have their sha256 of before the first purge. One row holds two quotes whose page is lost; the executor left it out, the planner kept it, so the 5 exports are exact with all 18 rows. Quotes were not stored as pages.

## Not recovered

| What | Number | Effect |
| --- | --- | --- |
| Group: pages and chunks | 36 and 164 | Facts, services and sectors must be filled by hand |
| Group: assessments in the stores | 100 (16 survive as export rows) | A new export will not have them |
| Group: raw files | 10 | No new parse |
| Two sites: raw files | 67, of which 48 of the 100 pages | Text is complete; no new parse or page check |
| Two sites: answers asked again in round 719 | 2 to 3 in each of 6 stores | The earlier answers count again; 4 exports differ for this reason |
| Two sites: first pilot of the site statements | 2 files | None, the later run replaced it and is exact |

- Asking the 3 pairs again is estimated at 0.03 USD, at most 0.06. Not done.
- The two search records of the second site were replayed from the stored answers. The time of writing is lost; they carry the time of the last call.
- Not searched: storage snapshots (the operator found none of before 2026-12-12), the live database, and temporary files of other sessions.

## The map

| Cells | Comparable (of 1,150) | Whole (of 1,541) |
| --- | ---: | ---: |
| Value or listed | 303 | 344 |
| Checked, not listed | 15 | 134 |
| Blank | 832 | 1,063 |

- 23 rows. The group's export rows change no cell, with or without the row with quotes.
- With the search records checked by GRID-720, 13 of the blank cells say 'not disclosed', as that round found. The two restored records add none: none of their 9 pages has a raw file to compare.

## Open
- **The private pack still lists all four domains.** Since SITE-721 that only stops requests: the restored pages are used, and `site-purge` no longer exists.
- The restore script was run on the final store of ASSESS-720 too: 1,135 rows, no conflict; the result is `.agent-runs/721/live/assess/store-restored.sqlite`, sha256 `03f16a82f4946e9500aa4339f160e3f85c01c7ddee2167a223572e376d5195b2`.
- The private script that puts the files in place was tested on a copy only: killed midway and started again it finishes, and it refuses a changed original.
