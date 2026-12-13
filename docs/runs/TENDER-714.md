# TENDER-714: the track record counts only awards that were won (round 714 / A1)

Base c6393ee. Run on 2026-12-13 with code af4e562, on a copy of the round 592 store. Aggregates only (D-003). Population: the 33 award rows
stored there, for 3 providers. Outcomes are read by rule from the notice files; no model and no expert.

**Result: of the 33 stored "awards", 17 were won and 16 were lost. The exported track record now shows the 17 (15, 1 and 1 per provider) and none
of the 16.** Each row agrees with the separate check made in TENDER-713.

| Run on the store copy | Won | Lost | Not known | New rows | Changed rows | Notice files fetched |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| First, `--apply` | 17 | 16 | 0 | 0 | 33 | 33 (all readable) |
| Second, `--apply` | 17 | 16 | 0 | 0 | 0 | 0 |

The content of the 33 rows was identical before and after the second run (same hash).

After the live run, type definitions moved between two modules to keep the import rule (adapters do not import core). The final code was checked offline
on the 57 notice files stored by TENDER-713, with the same 17 and 16 for these rows. It was not run live again.

## What decides
- The search field `winner-identifier` finds the notice, but it also lists losing bidders. The notice file decides: signed contract, its tender, the
  tendering party, its organisations. Any member of a winning consortium has won.
- **Won:** one of the provider's tenders is in a signed contract.
- **Lost:** none is, every signed contract names its parties, and one of them covers a lot the provider tendered for.
- **Not known:** everything else, such as a missing or broken file or no signed contract. These rows are stored, not exported, and checked again on the next run.
- The store gets one new empty column, `outcome`. Old rows read as not known until `tender-match --apply` has checked them.

## What the query still skips
**749 older award notices were counted but not read.** Notices from before November 2023 have no winner fields, so the query cannot find them. The count
covers the same codes, buyers in the five countries, 2021-12-13 to 2023-10-31. TENDER-713 counted 702 up to 2023-10-01.

## Limits
- At most 500 notice requests per run, 1 s apart, 10 MB per file, one file in memory. Reading stops after 5 failed requests in a row. The limit of 500
  was tested with invented files, not live.
- A dry run fetches notice files too, because it prints the same counts. It stores nothing, so a following `--apply` fetches them again.
- An old row is checked again only if its notice is still in the query result. All 33 were.
- A provider listed only as a subcontractor counts as not known.

## Cost
113 requests to the EU service (cap 150): 2 premise checks, 72 in the first run, 39 in the second. 0 USD, no model calls.

Private outputs: `.agent-runs/714/live/award/` (store copy, logs, export).
