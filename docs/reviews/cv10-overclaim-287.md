# CV-10 over-claim variance and class-d silence diagnosis (round 287, A1)

Base: main 4db2906. This is a read-only analysis of the round-286 rerun (lane r285b,
`--staged --gate-ceiling --subject-match --cloud`, frozen briefs, 3 repeats). No code was
changed, nothing was rerun, and no LLM or network calls were made.

Basis: silver n 37 (LLM-built labels), metrics from `core/eval_metrics.py` (over-claim means
auto is non-silent and the reference is silent or lower; miss means auto is silent and the
reference is a positive status, so silent against a reference `na` is not a miss). The source DB
sha was the same before and after the run, and each repeat used its own copy. Cells are named
by id hash. Criteria are named only by a neutral kind.

## 1. Over-claimed cells per repeat

| cell | criterion kind | ref | rep1 | rep2 | rep3 | stage that produced it | stability |
| ---- | -------------- | --- | ---- | ---- | ---- | ---------------------- | --------- |
| c-9279eb189e967f55 | independence statement | weak | standard | standard | standard | extractor standard, verifier agreed (accept, high), ceiling not triggered | stable 3/3 |
| c-20a26773abdd22ec | failure-type coverage | weak | standard | standard | standard | extractor standard, verifier agreed (accept, high) | stable 3/3 |
| c-1d33f77504725f9c | in-house lab method | weak | standard | standard | standard | extractor standard, verifier agreed (accept, high) | stable 3/3 |
| c-02020e879c25e352 | on-site service | weak | weak (ok) | silent (miss) | **standard** | rep1: extractor standard, verifier lowered it to weak. rep2: subject gate silenced it (`not_self_delivered`, class c). rep3: extractor standard, verifier agreed (high) | repeat-specific |

- Repeats 1–2: 3/37 = 0.081. Repeat 3: 4/37 = 0.108. The whole difference is one cell,
  c-02020e879c25e352.
- None of the over-claims is above `standard`, so `false_strong_rate` is 0 in every repeat. The
  gate ceiling never fires on them, because it caps the top status only.
- Rep1 assess failed (rc 1) for one cell, c-f893f45b1d81402c (accreditation, ref standard).
  Repeats 2–3 scored it standard (agrees with the reference). It is not an over-claim in any repeat.

### Why repeat 3 over-claimed

c-02020e879c25e352 is a borderline cell. Its evidence is indirect: the entity uses partners
and visits for maintenance, and does not clearly inspect failures on site. All three repeats
packed the same evidence (packed 5, omitted 2), but the cell got three different outcomes from
three different stages:

1. Rep1: the extractor proposed standard and the verifier pulled it down to weak. This matches
   the reference.
2. Rep2: the subject-match gate judged that the best quote's subject was adjacent and silenced
   the cell.
3. Rep3: the extractor proposed standard, the quote passed the subject gate, and the verifier
   agreed at high confidence.

So the frozen inputs do not make the result stable. The extractor's quote choice decides
whether the subject gate fires, and the verifier's lowering is not reproducible. This is
**sampling variance on one cell, not a regression in a seam**. Over three repeats this cell
produced 1 correct result, 1 miss and 1 over-claim.

### The stable floor of 3

The three stable over-claims are systematic. The extractor and the verifier agree on standard
at high confidence in 9/9 runs, and the silver label says weak. Either the rubric boundary
between weak and standard is read differently by the assess prompts and the silver builder, or
the silver label is wrong. Both are LLM-built, so this report cannot tell which. No current
flag (ceiling, subject gate, verifier lowering) acts on a standard-vs-weak disagreement when the
two stages agree.

## 2. The class-d misses

The diagnosis lists 9 class-d cells in rep1 and 10 in repeats 2–3. Two of them,
c-3808e4b5962dba20 and c-2030f70cd2f26c24 (both AI-method kinds), have reference `na`. Under the
cv10-na ruling they count as correct abstentions, not misses. The diagnosis tool still prints
them as class d ("not an evidence miss"). So the number of **evidence misses is 7 in rep1
(0.189) and 8 in repeats 2–3 (0.216)**, which matches the reported miss rates.

Rep1 evidence misses grouped by cause:

| cause | cells | n |
| ----- | ----- | - |
| subject-match gate (`subject_not_direct`) silenced a case-history quote | c-c6709bf4bef0e09f, c-7d4f9c59e1119c40 | 2 |
| understand inventory gap (`not_in_inventory`): the offering was never listed | c-0aaa0e49f687b455 | 1 |
| extractor silent although the digest has evidence (`not_addressed`) | c-857dfecef1442fc2, c-1f89e19e272996b0, c-4db8fa4900a82a11, c-b5870ad84b5b8fa8 | 4 |

Changes across repeats:

- c-3c1247a92e244ea1 (failure-type coverage, ref weak) was weak in repeats 1–2. In rep3 the
  subject gate silenced it (`subject_not_direct`), which adds a rep3 miss.
- c-7d4f9c59e1119c40 moves from the subject gate (repeats 1–2) to extractor `not_addressed`
  (rep3). It is a miss either way.
- c-02020e879c25e352 is the rep2 class-c miss described in §1.

Three of the 7 rep1 misses are case-history criteria (c-c6709…, c-7d4f…, c-b587…). Two of those
are silenced by the subject gate. Case-history evidence describes work for a client by nature,
so the gate's "subject is adjacent" test is misfiring on this kind of criterion.

## 3. Conclusion: variance or systematic

- **Over-claim:** the floor of 3 is systematic (3 cells, 9/9 runs). The 0.081 → 0.108 step is
  variance (1 cell, 1/3 runs). On this evidence the ≤ 0.081 guard is at the noise edge, not
  clearly broken.
- **Miss:** the floor of 7 is systematic (the same 7 cells in all repeats). Up to +1 per repeat
  comes from variance in the subject gate on borderline cells (c-02020… in rep2, c-3c12… in
  rep3). The subject gate causes both the systematic case-history misses and part of the
  variance.

## 4. Proposed changes (ranked)

1. **Exempt case-history criteria from the subject-match gate** (seam: `--subject-match`
   gate in staged assess). Make it a per-criterion opt-out in the rubric for criteria whose
   evidence is client work by nature. This changes rubric semantics, so it needs a
   `docs/decisions.md` entry before implementation.
   - Expected effect: miss −2/37 (c-c6709…, c-7d4f…, from 0.189 to about 0.135). Over-claim
     changes by 0 to +1, because those cells have positive references (weak and standard).
   - Confirmation: 3 repeats on the same frozen briefs. Pass if miss ≤ 0.162 in every repeat and
     over-claim is no worse than this rerun's per-repeat values.
2. **Check the stable over-claim floor before changing any prompt** (seam: silver labels for
   the standard-vs-weak boundary, then the verifier lowering rule). Put the 3 stable cells
   (c-9279…, c-20a2…, c-1d33…) through the 3-judge anchor procedure. If the judges say standard,
   fix the silver labels (over-claim 0.081 → 0.000 with no code change). If they say weak, the
   next change is a verifier prompt that states the weak/standard boundary for these kinds.
   - Confirmation: the anchor verdicts, then the same 3-repeat rerun.

For c-02020e879c25e352 alone: variance only, no change. Do not tune for a single borderline cell.

Not proposed yet: the 4 extractor `not_addressed` silences and the 1 inventory gap. They need a
per-cell check of where the evidence sits in the digest compared with the packed chunks, which
is a separate diagnosis.

## Artifacts read (private, not copied)

`.agent-runs/285/rerun/{src-sha-before,src-sha-after,rc,start}.txt`;
`rep{1,2,3}/{cells.tsv,silver-eval.txt,diagnosis.txt,diagnosis/cells.jsonl,rc.txt,assess-*.txt}`;
`.agent-runs/285/scripts/r285b_rerun.sh`; the private silver labels file named in that script.
