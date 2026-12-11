# PDFFILL-670: MinerU-parsed provider PDFs for the capability-map fill (round 670 / A2)

LR-04 follow-up for CAPMAP-582 (Op r669: heavy local compute only under a gpuqueue lease; judge
family differs from the extractor). Base eec3588. Aggregates only (D-003). Spend 0.1722 USD (cap 1.00).

## Setup (private, not tracked)

- Store: a copy of the FACTS-604 / CAPMAP-612 store (`.agent-runs/604/a1/m1.sqlite`, 22 in-scope
  map providers) and its pack copy, in `.agent-runs/670/a2/`. The pack already has
  `crawl.max_documents: 10`. Primary and served stores were not touched. Raw bodies go to the
  shared content-addressed raw store (`.agent-runs/raw-store`; a worktree path is refused by design).
- MinerU: the shared mineru-api on :8008 was down, so `scripts/mineru_serve.sh` ran on :8774 under
  `gq run -c cpu:8` (leases released after use).
- Models: extractor deepseek-v4-flash (family deepseek), judge MiniMax-M3.1-Flash (family minimax).

## Commands and results

| Step | Command | rc | Result |
| --- | --- | ---: | --- |
| before render | `landscape export` + `capability-map` (r571 items, r583 taxonomy) | 0 | see fill table |
| rechunk dry run | `landscape rechunk --entity <id> --dry-run` (the one in-scope entity with unparsed stored PDFs) | 1 | refused: 24 referenced chunks (assessed entities cannot be rechunked, by design) |
| crawl dry run | `landscape crawl --scope <pack> --dry-run` | 0 | plan printed |
| crawl 1 | `landscape crawl --scope <pack>` | 1 | 69 s; 26 entity units skipped (already done with this policy, max_documents 10); 1 unit retried: 12 ok, 4 PDF errors HTTP 409 (MinerU took GPU 0 and ran out of memory, see bug fix) |
| crawl 2 (fixed script) | same | 1 | 21 min 51 s; 15 ok, of which 7 PDFs parsed (51,239 chars, 22 chunks); 1 PDF parser timeout (`MINERU_TIMEOUT_S=900`) |
| bundles | `landscape dossier-sources --stored-only` | 0 | only 1 provider's stored PDFs changed; its r569 bundle (40 pages, 4 PDFs) plus 3 new PDF pages (2,968 tokens) |
| extract | `landscape dossier-extract --entity <id>` | 0 | proposed 24, grounded 23, accepted 16 (r571: 26/25/21); PDF-cited accepted 2 (r571: 6); 0.0678 USD |
| taxonomy | `landscape capability-taxonomy --items <merged>` | 2 | truncated at 16k output tokens, 0.0355 USD |
| taxonomy retry | same, `--max-tokens 32000` | 0 | 20 services, 45 sectors, 222 items assigned, 0.0634 USD |
| families | `landscape capability-taxonomy --families` | 0 | 8 families, 0.0055 USD |
| after render | `landscape export` + `capability-map` (merged items, new taxonomy) | 0 | see fill table |

Merged items: the r571 items with that provider's rows replaced (513 -> 511 rows, verified 380 -> 375).
Page counts per PDF were not recorded (MinerU logs progress only); parse time is the crawl wall time.

## Fill (23 providers, both renders with the base renderer)

| Grid | Before columns | Before fill | After columns | After fill |
| --- | ---: | ---: | ---: | ---: |
| Overall | 48 | 18.1% (200/1104) | 51 | 18.6% (218/1173) |
| Services | 18 | 19.1% (79/414) | 19 | 18.8% (82/437) |
| Sectors | 26 | 13.5% (81/598) | 28 | 14.9% (96/644) |
| Company facts | 4 | 43.5% (40/92) | 4 | 43.5% (40/92) |
| Accreditation | 0 | - | 0 | - |

The 18 extra filled cells come mostly from the new taxonomy call (45 sectors against 37; every
provider is re-labelled), not from the PDFs: the PDF change touches one provider, whose accepted
items fell from 21 to 16 on the re-extraction (LLM-built; run-to-run variance). A control render
(merged items with the old taxonomy) is not possible: the old taxonomy rejects the new item ids.

## Bug fix

`scripts/mineru_serve.sh` said "CPU by default" but MinerU picks a visible GPU: under a cpu-only
lease it loaded on a GPU already in use by another job and failed (CUDA OOM, HTTP 409 for 4 PDFs).
The script now exports `CUDA_VISIBLE_DEVICES=""` and `MINERU_DEVICE_MODE=cpu`
(`tests/test_mineru_serve.py::LauncherTests::test_forces_cpu_so_no_cuda_work_runs_outside_a_gpu_lease`, failing first).
Crawl 2 log: 0 cuda lines.

## Residuals

- The PDF premise was mostly already met: 21 of 22 providers had their PDFs (max_documents 10)
  stored and parsed by an earlier crawl (r569 bundles held 35 PDFs). PDF parsing cannot raise the fill
  much further on this provider set; the gaps are services/sectors named by too few providers.
- 1 PDF timed out on CPU MinerU at 900 s; that entity unit stays failed and is retried by the next crawl.
- Accreditation columns are 0 in both renders; FACTS-604 showed 2. Not investigated here.
- The FACTS-604 export figure (20.0%) differs from the before here (18.1%) because the export was
  regenerated from the store copy with the base code; before and after use the same code.
- Private render in `.agent-runs/670/a2/after/`; not published (non-goal).
