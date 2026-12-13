# TEXT-722: the 8 refused providers searched again on the repaired text

Round 723 / A2, base f4794ed. 0.4584 USD (cap 1.00), one leased local model. Aggregates only (D-003). Statements, answers and readings are LLM-built, no expert.

**Result: of the 8 cells that GRID-720 made blank, 1 is 'not disclosed' again, 0 get a value and 7 stay blank. 2 cells of another refused provider get the state for the first time. The map goes from 13 to 16 'not disclosed'; no other cell changes.**

## The 8 cells
| Outcome | Cells | Why |
| --- | ---: | --- |
| 'Not disclosed' | 1 | both models found no price, all comparable pages ok, reading agrees |
| Blank, left out by reading | 1 | the code allows the state, but the provider's stored terms say that prices stand in a brochure, possibly on its site; neither that nor a linked subdomain of its own is stored |
| Blank, page check | 6 | 3 providers still have 4 refused pages (TEXT-721), as expected |

In these 6 cells both models proposed nothing at all, so only the page check holds them back.
**3 of the 8 refused providers held no such cell:** the thin crawl, blank by hand before, and 2 others.

## All 16 cells of the 8 providers
| State now | Cells |
| --- | ---: |
| Value, as before | 2 |
| 'Not disclosed' | 3 |
| Blank: left out by reading | 1 |
| Blank: page check | 6 |
| Blank: a statement that the code cannot check | 4 |

- **The thin crawl** (5 pages) now passes. Its raw pages link to no page of the site that is not stored, so the crawl is complete as ruled in r718; its whole text was read.
- **The 4 uncheckable cells:** "next working day", which is a real answer; minutes or "under an hour", said of a product; a report every third month; "a few cents per day" in a maker's manual.

## The search
- 1,185 passages, 2.26 million characters; 131 extractor, 242 confirming and 5 judge calls, none failed; 48 minutes. Expected 0.84 USD, stop at 0.90; the theoretical upper cost was 49 USD, so the stop was the real limit.
- 46 statements proposed, 25 accepted, all in the 2 cells that already show a value. Nothing new goes in as a statement.
- Models and call sizes as in GRID-716. New folder: answers are keyed by model, purpose and the full prompt, so changed text is always asked again.
- Started through `scripts/llm_run.py` in a lane; the log ends with `unloaded` and the gateway then had no model loaded. The run was never stopped, so `--resume` was not exercised.

## The reading
For the 4 cells that the code allows, wide patterns of our own (amounts, currencies, price words, times with months and minutes, "next day") ran over the stored text and over the visible raw text that is not stored: 451 price hits, 1 time hit. All amounts and times were read in context; hits of words such as "charge" or "cost" without an amount were skimmed. No price or time of a service was found.

## The map
- With the old search file the current map comes out again, file for file.
- The render compares the searched text with its store. So it ran on the store of that map with only these 8 providers' text replaced. With the old search file that store gives the same pages; only the reasons in the report differ.
- With the merged file (18 records from GRID-720, 15 new): 344 value or listed, 134 checked, 1,062 blank, 1 operator statement of 1,541, as before; 16 of the blank are 'not disclosed'. 3 cells added, 0 changed, 0 lost. Not deployed.

## Left open
- **The map cannot show these 3 cells from the live store yet:** it needs the new text there (REPARSE-722). With the old text the state is refused, by design.
- **The state says nothing about pages that are linked but not stored.** One case was caught by reading, not by code. The 13 older cells were not checked for this.
- 18 pages of the 1 cell that came back cannot be compared with a raw page (11 PDFs or similar, 7 without a raw file); its text was searched.
