# SPLIT-693: call splitting against pages (rounds 695 / A1 and 696 / A4)

Follow-up of RECRAWL-691. Base 48fba29. Aggregates only (D-003); every item, verdict and label is
LLM-built. **Result: call splitting adds 22 and 34 filled service cells (+5.0 and +7.8 points) under
two separate labellings; the re-crawled pages add 11 and 8. Sector gains from splitting (+33 and +19)
are indicative only, because sector labelling was unreliable. One run per provider, so run variance
is not excluded.** On the same baseline pages, 8 pages per call gave 1,399 verified items against 375 in one call per
provider (+1,024); the re-crawled pages added 164 more. Spend 4.8805 USD (cap 6); the fill was added
in round 696 / A4 for 0 USD.

## Input (private, gitignored `.agent-runs/695/a1/`)

Copies of the RECRAWL-691 store, pack, env and item files and of the baseline bundles; all sha256
matched, and the source store and source bundles were unchanged after the run. Extractor family
deepseek, judge family minimax, direct provider routes. No GPU work.

| Set | Pages | Extractor calls | Source |
| --- | --- | --- | --- |
| (a) | baseline, 692 | one per provider | existing (375 verified) |
| (b) | baseline, 692 | at most 8 pages each, 86 calls | **new, this run** |
| (c) | re-crawl, 758 | at most 8 pages each | existing, RECRAWL-691 (1,563 verified) |

Of the 692 and 758 pages, 49 and 57 are duplicates stored without text, which the extractor skips.

## Runs

| Step | llm_call rows (errors) | USD | Wall | Outcome |
| --- | ---: | ---: | ---: | --- |
| dry run | 0 | 0 | - | estimate 5.0839 USD |
| extract (b), 22 providers | 345 (20) | 4.6001 | 70 min 52 s | rc 0, no provider error |
| taxonomy 1, union of 3,272 items | 1 (0) | 0.1396 | 2 min 59 s | refused: 1 item under two service labels |
| taxonomy 2, same input | 1 (0) | 0.1408 | 2 min 56 s | refused: 2 items under two service labels |

`llm_call`: 4,165 rows / 45.7132 USD before, 4,512 rows / 50.5937 USD after (+347 rows, +4.8805 USD).
Extraction cost per set: (a) 1.7622 USD, (b) 4.6001 USD, (c) 5.2697 USD.

- **Failed groups:** 0 of 86. **Pages dropped:** 2, one provider over the input cap.
- **Judge failures:** 20 judge calls truncated at 4,000 output tokens (0.8332 USD). The built-in
  split retry recovered them; 0 grounded items left unjudged.

## Verified items

| 22 providers with a dossier | (a) | (b) | (c) |
| --- | ---: | ---: | ---: |
| Total | 375 | 1,399 | 1,563 |
| Min / median / max per provider | 7 / 16 / 23 | 3 / 72 / 102 | 6 / 79 / 106 |
| Service items | 225 | 908 | 994 |
| Business-model items | 150 | 491 | 569 |
| Accepted share of grounded items | 75.2% | 84.4% | 82.4% |
| Distinct pages cited | 186 | 409 | 455 |

| Difference | Items | Providers up / down / same | Min / median / max |
| --- | ---: | ---: | ---: |
| (b)-(a) call splitting, plus run variance | +1,024 | 21 / 1 / 0 | -4 / 56.5 / 86 |
| (c)-(b) pages, plus run variance | +164 | 14 / 8 / 0 | -43 / 4.5 / 60 |
| (c)-(a) both | +1,188 | 21 / 1 / 0 | -1 / 60.5 / 90 |

Without the provider re-extracted in PDFFILL-670: 359, 1,326 and 1,485 items; (b)-(a) is +967
(20 up, 1 down) and (c)-(b) is +159 (13 up, 8 down). The picture is the same.

So 86% of the extra items in (c) over (a) come with call splitting and 14% with the new pages. The
page effect is small and mixed: 8 of 22 providers have fewer items on the re-crawled pages. One run
per provider cannot tell it from run variance.

## Likely reason: the item limit is per call

The extractor prompt asks for at most 15 items per list **per call** (`MAX_ITEMS`). In (a), 19 of 22
service lists hold exactly 15 proposed items and one holds 16. In (b), 21 of 22 hold more than 15.
One call per provider was therefore cut by the limit, and splitting raises that limit along with
shortening the input. This run cannot say which of the two matters more. A higher limit in a single
call was not tested.

## Fill (round 696 / A4, 0 USD)

Both paid taxonomy answers covered the union of the three sets (3,272 items) and were refused because
1 of 1,928 and 2 of 1,944 distinct assigned service items were under two service labels. TAX-697 now
leaves such items without a service label, and `--from-raw` accepted both answers without a call.
The result is two independent labellings, T1 and T2, of identical input.

**Fixed columns** (the same for all three sets: labels with at least 2 providers in the union; 23
providers, one of them without a dossier):

| Filled cells | (a) one call | (b) split | (c) split, re-crawl | (b)-(a) split | (c)-(b) pages |
| --- | ---: | ---: | ---: | ---: | ---: |
| T1 services (437 cells) | 82, 18.8% | 104, 23.8% | 115, 26.3% | +22 | +11 |
| T1 sectors (690) | 59, 8.6% | 92, 13.3% | 96, 13.9% | +33 | +4 |
| **T1 both (1,127)** | 141, 12.5% | 196, 17.4% | 211, 18.7% | **+55** | **+15** |
| T2 services (437) | 75, 17.2% | 109, 24.9% | 117, 26.8% | +34 | +8 |
| T2 sectors (644) | 47, 7.3% | 66, 10.2% | 38, 5.9% | +19 | -28 |
| **T2 both (1,081)** | 122, 11.3% | 175, 16.2% | 155, 14.3% | **+53** | **-20** |

| Change | T1 cells gained / lost | T1 providers up / down / same | T2 cells | T2 providers |
| --- | ---: | ---: | ---: | ---: |
| (b)-(a) split | 77 / 22 | 14 / 4 / 4 | 69 / 16 | 13 / 4 / 5 |
| (c)-(b) pages | 69 / 54 | 14 / 5 / 3 | 46 / 66 | 5 / 11 / 6 |

Without the provider re-extracted in PDFFILL-670 the split gives +47 and +47, the pages +13 and -18.

**Own columns** (`capability-map` per set, facts and accreditation included, 75 filled cells there in
every set): 22.2%, 23.9% and 25.6% with T1; 20.0%, 21.8% and 24.5% with T2. Each set keeps other
columns here (39 to 49), so these percentages must not be compared with each other.

**Sector labels are unreliable in one large call.** T1 gives 251 items a sector, T2 118, and only 92
are in both. In T2 the share of items with a sector falls from 5.6% in the first eighth of the prompt
to 2.2% in the last; the prompt lists (a), (b), (c) in that order, so T2 counts too few sectors for
(c). T1 shows the opposite tendency (6.4% to 11.0%). The sector part of the page effect is therefore
not usable. Service labels are steadier: 76% to 99% assigned in every eighth of both.

Service items left without a service label: 5.8%, 6.1% and 8.4% (T1) and 3.6%, 5.0% and 8.9% (T2).

## Recommendation

**Should `--pages-per-call 8` become the default? Yes, with one caveat.** The basis is the service
cells: +22 and +34 on identical pages. Sectors point the same way (+33 and +19) but are indicative
only. It costs 2.8379 USD more per run of 22 providers (2.6 times): 0.08 to 0.13 USD per extra
service cell, 0.05 USD per extra cell with sectors, 0.0028 USD per extra verified item. Caveat: each
provider was extracted once per set, so the gain is not shown to exceed run variance; that 21 of 22
providers gained verified items makes variance alone an unlikely cause. No default was changed here.

**Crawling more pages is not supported as the next fill step.** Service cells rose by 11 and 8, less
than the split effect, for 0.6696 USD more in extraction, and one run cannot
separate that from variance. The combined +15 and -20 is driven by the unreliable sector labels.

Next steps:

1. Make 8 pages per call the default (code change, own item).
2. Test a higher item limit in a single call, which may give part of the gain for less.
3. Label in small batches with fixed labels (`--extend`, TAX-696) rather than in one call over
   thousands of items, and check whether sector labelling becomes stable.

## Confounds and residuals

- One run per provider and set; run-to-run variance is not measured.
- (a) is older: it was judged with a limit of 8,000 output tokens (4,000 in (b) and (c)), has one
  failed judge batch (8 grounded items unjudged) and one provider re-extracted on other bundles.
- Duplicates: rows with the same provider, kind and text but another URL are 0, 12 and 5 in (a), (b)
  and (c). Near-duplicates with other wording were not measured; part of the gain may be repetition.
- Fixed columns come from the union, so a label that only (b) or (c) supports counts as an empty cell
  for (a). That is the intended question (what the map gains), not a measure of accuracy.
- A filled cell means a grounded, judge-accepted statement with a label; label correctness was not
  checked by a person.
- Saved answers, item files and scripts are private (`.agent-runs/696/`). No assessment, nothing
  published.
