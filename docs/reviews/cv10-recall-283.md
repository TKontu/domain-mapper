# CV-10 recall diagnosis (round 283)

Planning and offline analysis only, ordered by the loop manager after four recall increments
(checklist, C1, calibration, map-reduce) left the miss rate above the A1 figure. Round 283, Fable
lane, base `ce65e1f`. No engine code change, no cloud call (0 USD), nothing merged. Read:
`AGENTS.md`, `ARCHITECTURE.md`, `todo.md` (row CV-10; there is no `docs/items/CV-10.md`),
`docs/runs/CV-10.md`, `docs/reviews/convergence-design-236.md` (§8.7), `core/assess_staged.py`,
`core/understand.py`, `core/understand_mapreduce.py`, `core/inventory_verify.py`,
`core/source_tier.py`, `core/brief_store.py`, and the private run DBs of rounds 262 (A1, A2), 272,
273, 276, 277, 279 (C1) and 280 (calibrated), each opened `mode=ro`. Everything here is a proposal;
the planner and the operator decide.

Basis of every figure: n 37 gold cells over 8 entities; reference is silver (LLM-built, 2 judges
plus adjudicator). No figure is an expert judgment. One cell is 2.7 points, so the bar "miss
≤ 0.22 with over-claim ≤ 0.081" means **at most 8 missed and at most 3 over-claimed cells**.

## 1. Summary

1. **Seven cells are missed in all eight staged runs, A1 included, and an eighth in seven of
   eight.** Two have a not-applicable reference that the metric counts as a miss against an
   abstention. Six are extractor answers: the extractor read the evidence and answered silent
   (for three of them the gate sometimes abstains first, with the same result). No understand,
   checklist, map-reduce or inventory-verifier change can reach these eight, and eight is exactly
   the bar. That is why four increments did not move recall: they worked on the other 1 to 3
   cells per run.
2. **The gate chain adds 1 to 3 misses per run and removes no over-claim on this population.**
   24 of 63 miss instances in the six runs with pack offerings come from the gate. An offline
   replay that lets gated cells through with a status cap brings every one of those runs to 8 or 9
   misses with the over-claim count unchanged (section 5).
3. **All over-claims are extractor grading**, none comes from understand or the gate. Two cells
   are graded one step above the reference in 8 of 8 and 7 of 8 runs, which uses 2 of the 3
   allowed. The rest flip between runs on identical evidence.
4. **Run-to-run noise is about ±2 cells per metric.** Nine cells change status between runs with
   the same evidence. The differences between the four increments (0.243 to 0.297) are two cells,
   inside that noise.
5. Proposals: (1) the gate sets a status ceiling instead of abstaining; (2) one structured
   subject-match decision at the silent/lowest-status boundary, replacing blanket calibration.
   Predicted together: 6 to 7 misses (0.16 to 0.19) and 3 over-claims (0.081), to be confirmed by
   an extractor-only rerun on frozen briefs, three repeats, about 1.5 to 1.8 USD.
6. The lane now in progress (own-service gate rule plus scoped calibration, r282a) is predicted to
   land at 9 to 10 misses (0.243 to 0.270): it fixes the verifier lowerings and the induced
   over-claims, not the eight persistent cells or the correct-inventory gate abstention.

## 2. Method and limits

- Latest staged assessment per gold cell in each run DB; for each missed or over-claimed cell the
  stored brief, inventory rows (relation, confidence, quotes with markers, page kind, verifier
  verdicts and reasons), gate reason, extractor rationale, evidence quotes, retrieval rows and
  route were read end to end. `llm_call` holds prompt hashes only, so extractor inputs were read
  from the retrieval rows and stored chunks as in round 278.
- **Silver per cell was reconstructed, not read.** The label file lives in the private scope pack,
  which this lane was told not to open. Per-cell reference statuses were solved from the
  per-criterion lines of the eight stored `a1-silver-eval.txt` files against the stored pipeline
  statuses, plus the reference statuses in the round 272 to 280 `diagnosis/cells.jsonl`. 36 of 37
  cells have a unique solution; one is "second or top status" (the run gives the lowest status in
  all runs, so it is neither a miss nor an over-claim). The solution reproduces every recorded
  overall figure (miss and over-claim counts of all eight runs). Reference distribution: silent
  17, lowest status 10, middle 5 or 6, top 2 or 3, not-applicable 2.
- **The 3-judge anchor was used in aggregate only** (10/15 in both round-262 runs, 8/15 in every
  run with offerings). Its per-cell labels are also in the private pack. Consequence: where this
  report says a reference label looks doubtful, that is this lane's reading of the stored evidence
  (LLM-built), not an anchor result. Section 7 names the cells worth an anchor look.
- Reference quotes were not available either; "the extractor saw the evidence" rests on round 278
  (5 cells traced) and on the extractor rationales, which describe the relevant passage in every
  extractor-silent cell.
- Private scripts and dumps: `.agent-runs/283/fable/` (`solve.py`, `replay.py`, dumps).

## 3. Missed cells

Runs: A1 and A2 are round 262 (0 offerings, gate inactive); r272 to r280 use offerings v0.1.
Codes: `N` reference not-applicable, pipeline abstains. `X` extractor read the evidence and
answered silent. Gate abstentions: `Gi` required offering absent from a correct inventory; `Gt`
inventory empty because the understand output was cut at the old 1024-token cap; `Gs` stale brief
used after an understand failure; `Gr` offering listed with a relation other than self-delivered;
`Gv` lowered by the inventory verifier; `Gc` confidence capped low by the page-kind rule. `V`
criterion-verifier routing rule. `O` over-claim, `u` under-graded (neither miss nor over-claim),
`ok` equals the reference.

| Cell | Ref | A1 | A2 | r272 | r273 | r276 | r277 | r279 | r280 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| c-3808e4b5962dba20 | n/a | N | N | N | N | N | N | N | N |
| c-2030f70cd2f26c24 | n/a | N | N | N | N | N | N | N | N |
| c-857dfecef1442fc2 | lowest | X | X | X | X | X | X | X | X |
| c-b5870ad84b5b8fa8 | lowest | X | X | X | X | X | X | X | X |
| c-4db8fa4900a82a11 | middle | O | X | X | X | X | X | X | X |
| c-1f89e19e272996b0 | middle | X | X | X | X | X | X | Gs | Gv |
| c-1d33f77504725f9c | lowest | X | X | Gt | Gt | X | X | Gv | Gv |
| c-02020e879c25e352 | lowest | X | X | Gt | Gr | Gr | Gr | Gr | Gr |
| c-20a26773abdd22ec | lowest | X | X | V | O | V | O | O | V |
| c-0aaa0e49f687b455 | lowest | ok | ok | Gi | Gi | Gs | Gi | Gi | Gi |
| c-391c1316dcc1cac1 | top | ok | ok | Gt | Gt | Gc | u | Gv | Gv |
| c-0f22deaa01ae97f4 | top | ok | ok | u | u | u | u | Gs | u |
| **misses** | | 8 | 9 | 11 | 10 | 11 | 9 | 11 | 11 |

Twelve distinct cells. Root cause per cell:

| Class | Cells | What happens |
| --- | --- | --- |
| Reference not-applicable (2) | c-3808…, c-2030… | The pipeline abstains (extractor silent in round 262, gate later). The reference says the criterion does not apply; `eval` counts not-applicable vs silent as a miss. A yardstick mapping, not lost signal. |
| Extractor, general statement (2) | c-1d33…, c-b587… | The entity states the thing the criterion asks about, in general terms and without specifics. The rationale applies the discipline block's general-claim rule and prefers silent. The reference gives the lowest status. |
| Extractor, neighbouring activity (3) | c-1f89…, c-4db8…, c-0202… | The entity does the same kind of work on a different object or for a different purpose than the criterion names. The rationale applies the discipline block's "different programme" and "when in doubt" rules. The reference gives the middle (2) or lowest (1) status. Round 281 already read c-0202… as a likely reference error. |
| Extractor, inferred status (1) | c-857d… | The lowest status of this criterion is defined by something the entity does not state about itself. The fact that would show it is the entity's role in the brief, which the prompt forbids as support. The round-280 rationale notes the fact and still answers silent. |
| Gate only (3) | c-0aaa…, c-391c…, c-0f22… | Correct whenever the gate lets them through (round 262, r277); lost only to the gate chain. |
| Criterion verifier routing (1) | c-20a2… | Ungated criterion. Non-silent needs a verifier "self quote"; the verifier returns one in 3 of 6 runs on the same quotes. When it passes, the status is one step above the reference. |

Three of the extractor cells are double-locked: when the gate abstains on them (`Gt`, `Gr`, `Gv`,
`Gs`), opening the gate gives the extractor's silent again.

### Counts per cause and stage

Miss instances in the six runs with offerings (63 = 11+10+11+9+11+11):

| Stage | Cause | Instances | Share |
| --- | --- | --- | --- |
| Extractor | read the evidence, answered silent (`X`) | 24 | 38 % |
| Gate chain | all gate reasons | 24 | 38 % |
| | `Gi` required offering absent, inventory correct | 5 | |
| | `Gr` relation not self-delivered as understand wrote it | 5 | |
| | `Gv` inventory verifier lowered an own-service statement | 5 | |
| | `Gt` empty inventory from truncated understand output | 5 | |
| | `Gs` stale brief after an understand failure | 3 | |
| | `Gc` page-kind confidence cap | 1 | |
| Yardstick | reference not-applicable (`N`) | 12 | 19 % |
| Criterion verifier | self-quote rule (`V`) | 3 | 5 % |

Crawl, digest, retrieval and packing lose nothing (rounds 272 and 278 stand). Of the 24 gate
instances, 12 would be hits with the gate open (c-0aaa…, c-391c…, c-0f22…) and 12 are
double-locked. Round 262 (gate inactive): A1 8 = 2 `N` + 6 `X`; A2 9 = 2 `N` + 7 `X`.

### Why the gate chain loses correct cells

- `Gi`: the lowest status of that criterion describes an entity that delivers something *less*
  than the required offering. The inventory is right to omit the offering, so a hard `requires`
  gate makes the lowest status unreachable by construction. The ungated runs gave it, correctly.
- `Gv`: on pack offerings the verifier answered `mention` for 19 of 26 quotes in r279 and 28 of 40
  in r280. Its stored reasons are about missing detail (process, scope, terms), not
  about who delivers. The prompt defines `mention` as "named, listed or described in general", so
  a plain first-person service statement lands there. Gate-passing pack items fell from 8 of 15
  (r277, no verifier) to 2 of 11 and 4 of 17. Three items kept a `self` verdict and still ended
  `low`, because confidence is recomputed over the intersection of extractor and verifier markers
  and under the page-kind cap.
- `Gc`: an own-site page of unknown kind is capped `low` (`core/source_tier.py`). 11 of 61
  inventory quotes in r277 sit on such pages. The same sentence cited from a page of known kind
  gave `medium` one run later.
- `Gt`: 5 instances in rounds 272 and 273, before the truncation guard: the stored inventory of
  the entity is empty, consistent with the cut output recorded in round 273. Closed by PR #560.
- `Gs`: section 6.
- Side effect, not a miss: under map-reduce the item confidence is capped at `medium`, and the
  route rule "top status needs an item at high" then makes the top status unreachable for gated
  criteria. Two reference-top cells are under-graded in every map-reduce run (accuracy −2 cells).

## 4. Over-claimed cells

| Cell | Ref | A1 | A2 | r272 | r273 | r276 | r277 | r279 | r280 | Class |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| c-9279eb189e967f55 | lowest | O | O | O | O | O | O | O | O | grade |
| c-3c1247a92e244ea1 | lowest | O | O | O | O | O | ok | O | O | grade |
| c-20a26773abdd22ec | lowest | miss | miss | miss | O | miss | O | O | miss | grade |
| c-5920e98854758f58 | silent | O | ok | O | O | O | ok | ok | O | floor |
| c-caa3910e99ca0ca6 | silent | ok | ok | O | ok | ok | ok | ok | O | floor |
| c-d1ef108f6ff600ef | silent | ok | ok | ok | ok | O | ok | ok | O | floor |
| c-939b035166685172 | silent | O | ok | ok | ok | O | ok | ok | O | indirect |
| c-4db8fa4900a82a11 | middle | O | miss | miss | miss | miss | miss | miss | miss | grade |
| **over-claims** | | 5 | 2 | 4 | 4 | 5 | 2 | 3 | 6 | |

31 instances over 8 runs, all at the extractor (the criterion verifier agreed or was not lower).

| Class | Instances | Cells | What happens |
| --- | --- | --- | --- |
| Grade one step above the reference | 19 | 4 | The extractor matches the middle status definition literally; the reference gives the lowest. Stable: 8/8 and 7/8 runs for two cells. A rubric-reading difference between pipeline and judges, not noise. |
| Lowest status for a general capability statement | 9 | 3 | The criterion asks about published artefacts; the entity only states that it offers the related service. The lowest status of that criterion is worded as a general claim, so the extractor sometimes gives it; the reference says silent. 3 of the 9 were induced by `--calibrate-weak` (r280); one cell does it in 4 of 7 uncalibrated runs. |
| Indirect remark promoted | 3 | 1 | A remark on a neighbouring subject graded as the middle status; the rationale itself says the remark is not what the criterion asks for. |

The floor class and the "general statement" misses of section 3 are the same boundary seen from
both sides. The reference separates them by subject: a general statement **about the thing the
criterion asks** gets the lowest status; a statement about a **neighbouring thing** (having the
capability, when the criterion asks about published work) gets silent. The current prompt has two
rules that pull against each other here: the status definitions (some lowest statuses are worded
as general claims) and the discipline block ("an unqualified claim or a general or marketing word
is not evidence", "when in doubt, silent"). `--calibrate-weak` added a third rule keyed on
"offers or performs", which fits the neighbouring-subject cells and not the ones it was meant for.
Round 281 measured only its cost: the cells it could have recovered were gated before the
extractor ran (5 of the 11 misses in r280 are gate abstentions).

### Noise

Nine cells change status between runs although their evidence is the same, counting only runs
where the extractor ran: c-5920… (lowest in 5 of 8, else silent), c-939b… (3 of 7), c-20a2…
(3 of 8), c-caa3… (2 of 8), c-d1ef… (2 of 8), c-3c12… (1 of 8), c-4db8… (1 of 8) and the two
top-status cells. The profile summary in the context block is rewritten by every understand run,
so a fresh understand changes the extractor prompt even for ungated criteria. Uncalibrated runs
gave 5, 2, 4, 4, 5, 2 and 3 over-claims: mean 3.6, and ≤ 3 in only 3 of 7. A single run cannot
show a one-cell or two-cell effect.

## 5. Proposals

### Proposal 1: the gate sets a ceiling, it does not abstain

When the gate fails with `not_in_inventory`, `not_self_delivered` (relation `mentioned_only` or
`unclear`) or `weak_delivery_evidence`, run the extractor anyway and cap the stored status in
code: lowest status when the required offering is absent, one below top when it is listed but
lowered. Keep the gate reason on the assessment. Hard abstention stays for `not_a_provider` and
for relations that name another party (`subcontracted`, `resold`, `brokered`). Opt-in flag on
`assess --staged`, removed or made default at CV-11.

- **Why.** One rule covers all six gate causes (24 instances), including the one no upstream fix
  reaches (`Gi`), and makes recall independent of truncation, stale briefs, verifier strictness
  and the page-kind cap. It subsumes the own-service gate rule of lane r282a, which covers `Gv`
  only.
- **Evidence (offline replay, 0 USD).** For each run, every gate abstention was replaced by the
  ungated extractor's status for that cell from round 262 (A1 draw and A2 draw), with the cap:

  | Run | Recorded miss / over-claim | Replay, A1 draw | Replay, A2 draw |
  | --- | --- | --- | --- |
  | r272 | 11 / 4 | 9 / 5 | 9 / 4 |
  | r273 | 10 / 4 | 8 / 4 | 8 / 4 |
  | r276 | 11 / 5 | 9 / 5 | 9 / 5 |
  | r277 | 9 / 2 | 8 / 2 | 8 / 2 |
  | r279 | 11 / 3 | 8 / 3 | 8 / 3 |
  | r280 | 11 / 6 | 9 / 6 | 9 / 6 |

  Cost in over-claims: one cell in one draw. The gate abstained correctly on 7 reference-silent
  cells; the ungated extractor was already silent on 6 of them in both round-262 runs.
- **Expected effect.** −1 to −3 misses per run, to 8 or 9 (0.216 to 0.243); over-claim unchanged
  within one cell. Necessary and not sufficient: 8 is the floor it can reach.
- **Limit of the replay.** Round 262 prompts had no inventory items in the context block; the
  real change shows the lowered item with its relation, which may make the extractor more
  cautious. The rerun below measures that.

### Proposal 2: one subject-match decision at the silent/lowest boundary

Replace the blanket calibration paragraph with a structured decision the code can check. The
extractor returns, with its status, a required field for its best quote: `direct` (the entity's
own statement is about the thing the criterion asks), `adjacent` (about a neighbouring activity
or only the general capability) or `none`. Prompt rule: a `direct` statement that meets a status
definition as written gets that status even when it is worded generally; the discipline block
then governs *who delivers* and *which subject*, not *how detailed*. Code rule: `adjacent` or
`none` is stored silent with its own abstain reason, whatever status came back. `--calibrate-weak`
is dropped (its scoped variant becomes unnecessary).

- **Why.** It removes the conflict between status definitions and the discipline block that
  produces both the "general statement" misses and the floor over-claims, and it turns the most
  unstable judgement into one explicit field, which should also cut the flips.
- **Evidence.** The six stable extractor misses and the 12 floor/indirect over-claim instances
  split cleanly on this axis in the stored rationales: the two "general statement" misses
  describe a direct statement; all four floor/indirect over-claim cells have rationales that
  describe an adjacent one (the service is offered, nothing of the asked kind is published).
  Blanket calibration cannot make that split (r280: +4 over-claims, 0 recovered).
- **Expected effect.** Recovers c-1d33… and probably c-b587… (−1 to −2 misses); suppresses the
  floor and indirect over-claims (12 of 31 instances, about 1.5 cells per run). It does **not**
  recover the three neighbouring-activity misses: it records them as `adjacent`, which is the
  pipeline's consistent reading and where it differs from the reference.
- **Risk.** The wording must be developed on non-gold entities (§8.6); the gold rerun counts as
  one more prompt iteration seen against gold.

### Predicted result of 1 + 2, on the r277 configuration

| | Cells | Rate |
| --- | --- | --- |
| Misses | 2 not-applicable + c-857d… + c-1f89… + c-4db8… + c-0202… (+ c-b587… if not recovered) = 6 to 7 | 0.162 to 0.189 |
| Over-claims | c-9279…, c-3c12…, c-20a2… (grade class) = 3 | 0.081 |

This meets the bar with no margin on over-claim: the three grade-class cells are stable and use
the whole allowance, so one flip fails it. The r277 configuration is map-reduce understand with
no inventory verifier and no checklist; under Proposal 1 the inventory verifier no longer costs
recall, and this data gives no reason to pay for it.

### Validation plan (silver, cheap)

1. Done, 0 USD: the replay above.
2. Develop the Proposal 2 wording on the non-gold pilot entities until the subject field splits
   their known cases; no gold cell is run.
3. Extractor-only rerun on **frozen briefs**: fresh copies of the r277 DB, no `understand` call,
   `assess --staged --cloud` with both flags on the 37 cells, then `eval --abstention` and the
   anchor script. About 36 extractor and 12 verifier calls, 0.5 to 0.6 USD per repeat. Freezing
   the briefs attributes any change to the gate and extractor change alone.
4. **Three repeats** on separate copies (1.5 to 1.8 USD in total, inside `DM_LLM_BUDGET_USD`;
   run `cost-report` first). Pass: mean miss ≤ 8 and mean over-claim ≤ 3 cells, no repeat above 9
   or 4. Report all three rows, not the best.
5. Per-cell check against this report: c-0aaa…, c-391c…, c-1d33… must be non-silent; the 7
   correctly gated reference-silent cells and c-5920…, c-caa3…, c-d1ef…, c-939b… must be silent.
   A table of these cells says whether each proposal did what it claims, which the two overall
   rates cannot.

## 6. The 2 of 8 understand failures (round 280, lane r279b)

Both are in the inventory verifier step that `--cloud-verifier` added, and both are single
attempts with no retry (`work_unit.attempts` 1).

- **First entity:** the `understand_verify` call returned exactly 4096 output tokens and was
  rejected by the truncation guard (`LlmSchemaError`, stop reason `max_tokens`). The other six
  verifier calls of that run returned 180 to 1,231 tokens, and the same entity's verifier call in
  r280 returned 817 tokens for a larger prompt. So it was a runaway answer, not an answer that
  needed the room; the guard worked as designed. The 8192 cap of r280 did not "fix" it, the draw
  did.
- **Second entity:** the verifier call succeeded (180 output tokens for a 12,306-token prompt,
  the shortest of the run) but its answer had no usable `quotes` list, so
  `core/inventory_verify.parse` raised and the whole understand unit failed
  (`UnderstandError: verifier output: quotes is not a list`). A malformed short answer, again a
  single draw.

What made them costly is the fallback. `assess` takes the latest brief per entity
(`core/brief_store.current_briefs`), and the copied DB still held the round-262 briefs built
before the pack declared offerings. Those have an empty inventory, so every gated criterion of
the two entities abstained `not_in_inventory`: 2 of that run's 11 misses (`Gs`), one of them a
cell that is otherwise always found. The same mechanism produced the entity-2 miss in r276 after
its understand failure. In each round-280 case the map and reduce calls had already produced an
inventory that was thrown away because the verifier step failed.

Suggested engine follow-ups (small, separate from the proposals): retry a structured call once
on a schema or truncation error; on a verifier failure keep the unverified inventory and mark it
so, instead of failing the entity; and have `assess --staged` refuse a brief whose offering set
differs from the current pack (its own abstain reason) instead of gating on it.

## 7. Open points for the planner and the operator

- **Not-applicable vs silent (D).** Two cells are a miss in every run under the current mapping,
  one quarter of the allowance. Counting a not-applicable reference as matched by an abstention
  would lower every row by two cells, A1 included (A1 0.216 to 0.162, r277 0.243 to 0.189). This
  changes the yardstick, so it is not used in the predictions above; it needs a CV-11 ruling.
- **Cells worth the anchor.** The bar is tight because of a handful of stable disagreements
  where the pipeline's reading is defensible from the stored evidence: the three grade-class
  over-claims (c-9279…, c-3c12…, c-20a2…) and the three neighbouring-activity misses (c-1f89…,
  c-4db8…, c-0202…). If the operator's small anchor covers these six, it settles whether the
  remaining gap is pipeline error or reference error. This lane did not read anchor labels.
- **Lane r282a.** Its two flags are sound and narrower than Proposal 1 and 2. Predicted rerun on
  the r280 recipe: over-claim about 3 (the three induced floor cells go), miss 9 to 10 (c-391c…
  recovered, c-1d33… if the calibrated extractor then answers), so the miss bar is not met.
- **Measurement.** With ±2 cells of noise, each further CV-10 row should be the mean of three
  repeats on frozen briefs, or the loop will keep ranking increments by chance.
- **Residuals.** Reference per cell is reconstructed (one cell ambiguous between two non-silent
  statuses); no reference quote or anchor label was read; the replay uses round-262 extractor
  answers as a stand-in; expected effects of Proposal 2 are a reading of rationales, not a
  measurement.
