# SCOPE-713: links between accredited scope lines and columns, checked by a judge chosen on controls (round 713 / A1)

> Note of round 715: the links between accredited scope lines and columns were checked by one LLM judge only (1 of 834 not supported, 0.1%, 95% interval 0.0-0.7); no qualified second judge confirmed them, and no expert has read them ([SCOPE-715](SCOPE-715.md)).

Base 9c6508b. Aggregates only (D-003). Every verdict is LLM-built, no expert. Rules are numbered by their place in the private rule file (v2 of round 709).
**Result: not passed under the rule set beforehand, because one of its three conditions could not be checked. The first judge supports 833 of 834 current links (0.1% wrong, 0.0-0.7;
limit 5%) and meets every limit, also on the held-out half (1 of 398). The second check needs a qualified judge of another family, and none of the five other candidates qualified.
Two that did not, asked for comment, disagree: 0 of 300 and 25 of 300 not supported. No rule needs a correction, one pair is dropped, and no map cell is gained or lost.**

**Premises, both true:** rule file v2 has 25 columns; the render gives 469 of 1,495 filled cells (309 of 1,104 comparable). The 904 pairs of round 709 less the 70 of the removed term (rule 7) are 834 links.

## Choice of the judge (rule and controls stored with sha256 before the first call)
125 controls, three shuffled passes. Known-wrong: 25 old near-by labels, 33 new harder ones, 12 pairs of rule 7 that both judges of 709 did not support. Known-right: 35 chosen by hand, 20 that both judges
of 709 accepted. The 12 and the 20 rest on verdicts of candidates A, B and C's own families (circular for them). Hand-chosen ones are by an Anthropic model. A judge qualifies with at most 5% errors on
each side, with and without the circular controls, and unanimous passes on at least 95%. The share of current links accepted played no part. Errors under each judge's own combination:

| Candidate | Wrong accepted: not circular, all | Right refused: not circular, all | Unanimous | Qualifies |
| --- | ---: | ---: | ---: | --- |
| A deepseek-v4-flash, reasoning on | 1 / 58, 1 / 70 | 0 / 35, 1 / 55 | 123 / 125 | yes |
| B the same, reasoning off (judge of 709) | 3 / 58, 11 / 70 | 7 / 35, 9 / 55 | 94 / 125 | no |
| C MiniMax-M3.1-Flash, low effort | 2 / 58, 6 / 70 | 0 / 35, 1 / 55 | 109 / 125 | no |
| D kimi-k2.6 | no answer within the output limit; its cap of 0.30 USD was used up | | | no |
| E local gemma-26b | 10 / 58, 20 / 70 | 2 / 35, 4 / 55 | 92 / 125 | no |
| F local qwen3.8-27b | 2 / 58, 2 / 70 | 3 / 35, 5 / 55 | 103 / 125 | no |

Without the circular controls, C is unanimous on 87 of 93 (93.5%) and still fails. Passes combine as in 709 (both yes): the controls of A gave no reason to change, so there is no second set of figures.

## Census of the 834 links by judge A (two passes; limits of SCOPE-708, 95% Wilson)
| | Not supported | Limit |
| --- | ---: | --- |
| All links | 1 / 834, 0.1% (0.0-0.7) | 5%, upper end 10%: met |
| Without the main provider | 1 / 326, 0.3% (0.1-1.7) | 10%, upper end 15%: met |
| Held-out half | 1 / 398, 0.3% (0.0-1.4) | met |
| Held-out, without the main provider | 1 / 155, 0.6% (0.1-3.6) | met |
| Without the 49 links used as known-right controls | 1 / 785, 0.1% (0.0-0.7) | met |

- Rules with 20 links or more (1, 2, 3, 4, 5, 8, 25): 0 refused of 720. The other 18 have 2 to 14 links: 1 of 114, in rule 18 (1 of 11, not flagged). No provider fails.
- The passes agree on all 834. Of 58 known-wrong controls mixed into the same batches, 56 were refused (limit 55).
- The judge of 709 did not support 93 of these 834 (11.2%); judge A supports all 93. B, the same model without reasoning, refuses 7 of 35 right controls, which points to judge noise behind most refusals of 709 outside rule 7.

**Correction:** no rule fails or is flagged, so no rule was changed and no link added; SCOPE-710 was not needed. The held-out figure after correction is therefore the one above. One pair is dropped (rule 18, held-out half, refused twice).

## Second check of the 833 remaining links: comment only
Same seeded sample of 300 (107 without the main provider), with the 58 known-wrong controls. Under the rule set beforehand these figures cannot make the links pass.

| Judge | Controls refused | Not supported | Without the main provider |
| --- | ---: | ---: | ---: |
| C, both passes yes | 55 / 58 | 0 / 300, 0.0% (0.0-1.3) | 0 / 107, 0.0% (0.0-3.5) |
| F, majority of three | 56 / 58 | 25 / 300, 8.3% (5.7-12.0), over the limit | 19 / 107, 17.8% (11.7-26.1), over the limit |

F refuses 5 of 55 known-right controls (9.1%), about its share here, and is unanimous on only 235 of 300. C supports all 25 links that F refuses. This suggests, but does not prove, that F's refusals are its own noise.

## Map before and after (the dropped pair left out by a private script)
469 of 1,495 filled in both (309 of 1,104 comparable): 0 gained, 0 lost. One cell goes from 7 accredited lines to 6.
- **Accredited columns** (17, from the links): 41 accredited cells and 119 "checked, not listed", unchanged. All 41, and the 16 service cells with register lines, keep at least one link that judge A supports; 13 of the 57 rest on one link.
- **Accreditation columns** (2, from the register listing, no link involved): 24 of 46 filled, 9 of them listed; unchanged.

## Recommendation and what is missing
- Keep rule file v2. To close the item: a qualified second judge on the stored sample. Candidate D would need a higher output limit; at the 0.08 USD a call seen here, controls and sample (57 calls) cost over 4 USD.
  Or a planner or operator decision to accept the first check with this gap named.
- Follow-up only if more pairs are refused later: `capability-map --scope-refused FILE` (label and sha256 of the line's judged fields), read in `core/scope_lines.py` and honoured by `apply_scope`, with a count in `fill.json`. For one pair it is not worth building.

## Limits
1. Judge A accepted one wrong control of rule 4 and one of rule 20 in both passes. Rule 4 has a broad label, so its 0 of 93 is weaker evidence than the rest.
2. A and the judge of 709 are the same model with another setting, so a bias of that model would not show. E and F were added after the cloud candidates failed (F by an amendment written before any census verdict was read); more candidates make a lucky pass likelier, and none passed.
3. The check says that a line fits its label, not that lines without a link are right (SCOPE-710). One country's register, status of 2026-12-08.

Cost: 1.7393 USD of 2.00 (choice 0.7560, census 0.6545, comment 0.3289), all in the spend log; local runs 0 USD under shared `gq` leases. No defect in rule application found; no code changed.
