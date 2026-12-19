# JUDGECUT-783: does limited reasoning make the paid judge cheaper without changing its verdicts? (`JUDGECUT-781`)

Round 783, 2026-12-19, lane `judge783` (14:53 to 15:02 UTC, exit 0). Engine: PR #1605 at `88c13fb`. Paid: **0.94 USD** (cap 2.05 per run).
**All verdicts are LLM-built; no domain expert has checked them.** Stores, replies and the rule written beforehand stay under `.agent-runs/783/judge-low/` (gitignored).

## Result

**The default stays.** With `support-check --reasoning low` every call was answered, at 70% less cost per answer, but one verdict too many changed.

| Condition, all three needed | Allowed | Seen | |
| --- | --- | --- | --- |
| Calls without an answer | fewer than at the default | 0 against 5 | met |
| Cost per answered quote | at least 20% lower | 0.0053 against 0.0175 USD | met |
| Changed cell verdicts, on cells with a verdict in both runs | at most 1 more than the judge's own variation (3) | 5 | **missed by one** |

## Method

- The same 45 grounded quotes in 26 cells of the public example run (docs/runs/GP-782.md), judge `MiniMax-M3.1-Flash`, three sets of answers: stored (round 782, default setting), a new run at the default, a new run with `low`. The new runs worked side by side on their own copies of the store.
- The judge's own variation is the difference between stored and the new default run.

| | stored | default | low |
| --- | ---: | ---: | ---: |
| Calls | 45 | 45 | 45 |
| Without an answer | 5 | 5 | 0 |
| Cost (USD) | 0.8409 | 0.6996 | 0.2385 |
| of it for failed calls | 0.2184 | 0.1734 | 0 |
| Output tokens (thousands) | 73.1 | 59.0 | 12.8 |
| Cells confirmed | 16 | 19 | 17 |
| Cells refuted | 6 | 5 | 7 |
| Cells unsure | 2 | 1 | 2 |
| Cells unchecked | 2 | 1 | 0 |

## What it shows

- **The judge differs from itself:** at the same setting 3 of 23 cells with a verdict in both runs changed. A single judge run is therefore uncertain at the edge, whatever the setting.
- **Direction of the changes from default to low:** three cells from confirmed to refuted, one from refuted to confirmed, one from refuted to unsure.
- **Beside the rule, not part of the decision:** of the 16 cells that two LLM readers read in round 782, `low` confirmed 15: all 11 that meet their rule, 3 of the 4 that meet it partly, and the one that fails. The cell it refuted is one of the partly met ones.
- **What can be used now:** `low` answered every quote that the default left without an answer. Repeating only those calls with `low` changes no answer that exists (`JUDGERETRY-783`).

## Limits

26 cells of one scope and one run per setting: one cell more or less decides the third condition. Agreement is measured, not correctness. Only this judge model was tested.
