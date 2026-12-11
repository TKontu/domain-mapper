# SHAREDPDF-679: the PDFFILL-670 timed-out PDF through the shared GPU MinerU (round 679 / A1)

LR-04 follow-up (Op r669 gq ruling, LM r670 shared-service correction). Base 6455490. Aggregates
only (D-003). Spend 0 USD: crawl only, no extraction (llm_call rows 3759 before and after).

## Setup (private, not tracked)

- Store and pack: copies of the PDFFILL-670 `m1.sqlite` and `pack/` in `.agent-runs/679/a1/`
  (source read-only). `RAW_STORE_DIR` = the shared absolute raw store, as in PDFFILL-670.
- MinerU: the shared mineru-api at `http://172.19.0.1:8008` (`/health`: healthy, v3.1.0, 0 queued),
  `MINERU_TIMEOUT_S=1800`. No local MinerU and no CUDA work were started by this lane.
- Lease: `gq run -c mineru -e 45m -n "domain-mapper SHAREDPDF-679"`, granted at once (no queue).

## Commands and results

| Step | Command | rc | Result |
| --- | --- | ---: | --- |
| dry run | `landscape crawl --scope <pack copy> --dry-run` | 0 | plan printed |
| crawl | `gq run -c mineru ... -- landscape crawl --scope <pack copy>` | 0 | 263 s wall (lease included); 26 entity units skipped (done), 1 unit retried: 16 ok, 0 errors |

PDFs in the retried unit: 8 parsed ok, 0 failed (PDFFILL-670 crawl 2 on CPU MinerU: 7 ok, 1 timeout
at 900 s, 21 min 51 s). Chunks from the 8 PDF snapshots: 32 (55,637 chars). Page counts are not
reported by the crawl.

**The timed-out PDF now parses**: same URL, ok, 3 chunks (4,347 chars), well inside the timeout.
The entity unit that stayed failed in PDFFILL-670 completes (crawl rc 0 instead of 1).

## Residuals

- The new chunks live only in the store copy; no bundle, extraction or render was redone (0 USD
  scope). Folding them into the served store is a separate decision.
- LR-04 has now been seen end to end with the shared GPU service under a `mineru` lease.
