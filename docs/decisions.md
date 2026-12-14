# Decisions

Append-only record of operator rulings and architecture decisions.

## D-002 — Planners merge only through the merge guard (2026-11-24, operator)

Adopted from the same standing merge delegation used by the operator's other Reconcile-loop
projects; the number is kept so `scripts/merge_guard.py` and the round prompt cite one decision.

- **Ruling:** the round planner merges any PR whose current head passed independent review
  (`/review-round`), passed the configured gate, and is mergeable, following `/merge-round`.
  Raw `gh pr merge` is denied in `.claude/settings.json`; the only merge path is
  `python3 scripts/merge_guard.py PR --head FULL_REVIEWED_SHA`.
- **The guard checks:** the PR is open, not a draft, mergeable, targets the default branch and
  still has exactly the reviewed head. It merges with `--match-head-commit` and re-reads the PR to
  confirm the merge.
- **Still the operator's:** PRs that change `docs/decisions.md`, `ARCHITECTURE.md`,
  `.agent/config.toml`, `.claude/*` or `scripts/merge_guard.py` (the guard refuses these); PRs
  that decide a (D) or (H) item (the guard cannot see this, so
  the planner parks them as owed). Executors never merge their own work.
- **Why:** in an earlier project, reserving every merge to the operator parked approved PRs, so main
  stopped moving and the supervisor halted ("main unchanged across 3 rounds"). The guard keeps
  routine merges moving without giving planners a raw merge command.
- **Carried in:** `[policy] merge_authority` in `.agent/config.toml` and the round prompt in
  `scripts/round_supervisor.py`.

## D-003 — Public generic engine, private scope packs (2026-11-24, operator)

- **Ruling:** this repository is public and contains only the domain-agnostic engine, its docs,
  the workflow pack and the illustrative `scopes/_example/`. It must not declare or hint at any
  real scope's focus domain. Each real scope pack is its own private repository, cloned into the
  gitignored `scopes/<name>/`.
- **Consequences:** tracked files, commit messages, PR titles/bodies and handoffs use
  domain-neutral words; scope-specific backlog, research, seed lists and source catalogues live in
  the scope repository. Lane worktrees link a private scope from the main checkout
  (`scopes/README.md`).
- **Carried in:** `.gitignore`, `AGENTS.md`, `scopes/README.md`.

## D-004 — Search backend: self-hosted SearXNG (2026-11-25, operator)

- **Ruling:** discovery search uses the existing self-hosted SearXNG instance through its JSON API.
  No paid search API for now.
- **Consequences:** the endpoint lives only in the gitignored `.env` as `SEARXNG_URL`;
  `.env.example` carries a placeholder. A SearXNG implementation of the AD-05 `Search` adapter is
  a normal backlog item. Live searches run only when an item assigns them; the offline gate uses
  fakes.
- **Carried in:** `.env.example`, `todo.md` (Phase 0 search-backend row).

## D-005 — Raw storage: content-addressed filesystem blob store (2026-11-25, operator)

- **Ruling:** raw fetched bytes go into a content-addressed filesystem store behind a blob-store
  interface. MinIO stays an optional later backend of the same interface.
- **Consequences:** the store root comes from `.env` `RAW_STORE_DIR`, defaulting to the gitignored
  `data/raw/`. Blobs are keyed by the body's sha256 (as recorded on the `snapshot` row, CR-01), so
  identical bodies are stored once. Implementing the interface and filesystem backend is a normal
  backlog item.
- **Carried in:** `.env.example`, `todo.md` (Phase 0 raw-storage row).

## D-006 — Layering rule and governance ratchets (2026-11-26, operator direction; drafted by planner, owed to operator)

- **Ruling:** `core/` holds domain-agnostic engine logic and must not import concrete adapters;
  `adapters/` implement core interfaces and must not import `core/`; the CLI composition root lives
  in `app/`. Every public symbol has a production caller or an allowlisted "unwired by design" row.
- **Consequences:** enforced shrink-only in the local gate by
  `scripts/check_import_direction_ratchet.py` (GV-01) and `scripts/check_reachability_ratchet.py`
  (GV-02); allowlists only shrink. The configured gate type-checks `core` and `app`.
- **Carried in:** GV-01..GV-04 rows in `todo.md`, `.agent/config.toml` `[verification]`.

## D-007 — Real scope: LLM-built stub engine pack for M1 (2026-11-27, operator)

- **Ruling:** the planner drafts a stub engine pack (rubric v0) for the private real scope with an
  LLM, built from that scope's own README and research, and labelled LLM-built. It is used for the
  serial real-provider M1 run of about 20 candidates. The domain expert's rubric v0.1 replaces it
  before anything is published.
- **Consequences:** the pack is committed only in the scope's private repo under `scopes/<name>/`
  (gitignored here, D-003). This repo carries no domain words, names or findings from it. M1
  outputs go to a gitignored directory; the run record here stays neutral.
- **Carried in:** `HANDOFF.md` operator rulings, `todo.md` (M1 run row).

## D-009 — Staged entity understanding before criterion assessment (2026-11-29, operator direction and ruling; drafted by a planning lane, merged by the operator)

- **Context:** the operator observed that per-criterion keyword retrieval plus extraction
  over-claims: a page that contains a general word is read as proof that the entity delivers the
  specific thing. Direction: reason top-down from long input, converge to what the entity actually
  offers, then judge criteria. Design: `docs/reviews/convergence-design-236.md` (separate PR).
- **Ruling (option a, operator 2026-11-29):** stage 7 becomes 7a entity brief, 7b offering inventory (relation,
  quotes, rule-based confidence, blind per-quote verifier) and 7c criterion assessment gated on the
  inventory, with abstention reasons and source ceilings, as now written in `ARCHITECTURE.md`. It
  is built behind a flag. Making it the default is a second decision, taken on the gold v2
  comparison (design section 8), measured as set out under *Evaluation labels* below.
- **Options not taken:** (b) gate only, inventory from retrieved chunks, no long input; (c) keep
  the flat chain and tighten the prompt and verifier per criterion, no schema change.
- **Consequences:** optional pack keys `offerings` and criterion `requires` / `delivery` (a pack
  without them is assessed as before); new append-only tables `entity_brief` and `offering`; new
  columns `assessment.abstain_reason`, `assessment.entity_brief_id`, `evidence.offering_row_id`;
  the verifier no longer sees the extractor's status; cloud spend for 7a/7b stays under
  `DM_LLM_BUDGET_USD` with a cumulative pre-flight, and a local map-reduce path writes the same
  records. Offering lists and their word traps are pack content (D-003); the engine holds none.
- **Adoption rule (operator 2026-11-29):** design section 8.7 as proposed: over-claim rate at most
  half of B0; false-strong rate at most B0 and at most 0.05; miss rate at most B0 + 2; κ at least
  B0; inventory precision at least 0.9 at medium confidence and above.
- **Evaluation labels (operator 2026-11-29, minimum human review; supersedes the first ruling's
  "yes" on design 8.4):** the operator labels at most about 15 gold v2 cells, a fixed stratified
  anchor subset named by the planner, and no offering inventory. Silver labels for all gold v2
  cells and the offering inventory come from blind LLM judges run as Claude Code lanes (two
  independent judges, an adjudicator on disagreement), each marked LLM-built. Silver counts for
  adoption only if κ(judge, operator) ≥ 0.7 on the anchor. The 8.7 rule is computed on silver
  labels plus that anchor check; its inventory rule uses silver inventory labels.
- **Increments:** each CV item ships behind the flag and is hill-climbed on silver labels with a
  train/validation split, the operator anchor held out as test; a change is kept only if the
  metrics improve, and each iteration is recorded. Cloud API spend stays within
  `DM_LLM_BUDGET_USD` = 25; judging prefers Claude Code lanes (no API spend).
- **Carried in:** `ARCHITECTURE.md` (sections 1, 2, 3.2, 4 stage 7, 5, 6, 7); proposed backlog
  items CV-01 to CV-13 in the design review, to be entered in `todo.md` by the planner.

## D-008 — EQ-03 rank 3: in-process embedding and rerank models behind an optional extra (2026-11-29, operator via loop manager; drafted by planner, owed to operator)

- **Ruling:** EQ-03 rank 3 takes option (b) of `docs/items/EQ-03.md`: embedding and rerank models
  load in-process (for example a multilingual embedding model on CPU), installed only through a uv
  optional extra (`[embed]`). No embedding base URL is required. CPU by default.
- **Consequences:** the default install, local gate and CI stay light and do not install the extra.
  Unit tests use fakes behind the existing embedder/reranker adapter interface, which keeps a later
  local HTTP service (option a) possible. An opt-in live check runs only with the extra installed.
  Implementing the extra and adapters is a normal backlog item under EQ-03 rank 3.
- **Carried in:** `docs/items/EQ-03.md` rank 3, `todo.md` EQ-03 row.

## D-011 — CV-10 per-criterion subject-gate opt-out (2026-11-30, operator approved cv10-subject-optout; drafted by planner, owed to operator)

- **Ruling:** a rubric criterion may set `subject_gate: false`. Under `assess --staged
  --subject-match` such a criterion is not silenced with `subject_not_direct`; its extraction goes
  to the criterion verifier as without the gate. Intended for criteria whose evidence is client
  work by nature (case histories). Default `true`; the field is left out of canonical JSON at the
  default, so existing unit hashes are unchanged.
- **Consequences:** which criteria opt out is pack content (D-003). Measured by a 3-repeat rerun
  on the frozen r277 briefs: pass if miss ≤ 0.162 in every repeat and over-claim no worse than
  the round-315 per-repeat values (docs/reviews/cv10-overclaim-287.md §4).
- **Carried in:** `docs/items/CV-10-SG.md`, `todo.md` CV-10 row.

## D-012 — Amendment to D-009: miss rule judged on the mean of repeats (2026-12-01, operator via loop manager; drafted by planner, owed to operator)

- **Ruling:** design section 8.7 rule 2 (miss rate) is judged on the mean of the 3 repeats of a
  configuration, not on every repeat. Rules 1 (over-claim and false-strong guards) and 3 (κ) are
  unchanged and still hold in every repeat.
- **Consequences:** a configuration whose repeat-to-repeat miss varies can still qualify when its mean
  meets the bar. An adoption candidate is a record, not a switch: making the staged chain the
  default remains a second operator decision under D-009(a) (CV-11).
- **Carried in:** `docs/runs/CV-10.md` (round 329 section), `todo.md` CV-10 row.

## D-013 — CV-11 — staged chain becomes the default (2026-12-01, drafted by planner, owed to operator)

- **Context:** D-009(a) built the staged chain behind `--staged` and made the default a second
  decision on the gold v2 comparison. Under the D-012 mean rule the round 319 configuration meets
  §8.7 rules 1-3 on silver (docs/runs/CV-10.md "Round 329"); evidence table, exact configuration
  and rollback in `docs/items/CV-11.md`. Silver is LLM-built and its anchor κ is below 0.7.
- **Options:** (a) adopt: `assess` defaults to staged with `--gate-ceiling --subject-match
  --conjunct-cap --quote-vote 3`, the `--staged` opt-in is removed, `--no-staged` restores the flat
  chain; whether `--cloud` also becomes the default is part of this choice. (b) keep the flag:
  the staged chain stays opt-in until the silver anchor check (κ ≥ 0.7) or a confirming run.
  (c) close: keep the flat chain and drop the CV-10 flags.
- **Depends on:** D-011 (per-criterion subject-gate opt-out, PR #629).
- **Ruling:** owed to the operator.
- **Carried in:** `docs/items/CV-11.md`, `todo.md` CV-11 row.

## D-014 — Op r470 rulings: M1 done criterion, SO-04, SO-09 (2026-12-05, operator via loop manager; recorded by planner)

- **Ruling (a):** the private scope's discovery-terms proposal (SO-05) is merged in the scope pack.
- **Ruling (b), M1 done criterion, no fill target:** about 20 entities in scope under the repeatable
  screen; every non-silent cell opens a grounded quote and every silent cell opens a "searched, not
  found" record; false-silent ≤ 0.20 on the 15 anchor cells plus a silent-audit sample; over-claim
  ≤ 0.081.
- **Ruling (c), SO-04:** option B: a basis mark on values plus an inference record, built in steps
  (basis column first). Sub-questions (ceiling rule, inferred values in scores, manual mark) are
  proposed by the planner, each with a recommended default.
- **Ruling (d), SO-09:** Q1 = 1B: public award notices count for track record (an award, not a call;
  names the entity; at most 5 years old). Q2 = 2C: ownership is an attribute beside the unchanged
  independence criterion.
- **Not ruled:** SO-07 (planner prepares a one-letter question).
- **Priorities:** scope coverage toward about 20 entities; deeper own-site crawl with the merged
  terms; then the award-notice channel (1B) and the register attribute.
- **Carried in:** `HANDOFF.md` operator rulings, `todo.md` SO-04/SO-07/SO-09 rows.

## D-016 — Redesign roadmap and Op r483 rulings (2026-12-06, operator via loop manager; recorded by planner)

- **Roadmap adopted:** loop-manager redesign plan (private advice file, 2026-12-06): honest mosaic
  (five cell states, search receipts, disclosure rate, RFQ list); binary support checks; register
  states; pack indicators and a rule layer; fact table with per-source local extraction in shadow
  mode; per-criterion cutover with cloud for adjudication only. Retrieval and pack-cap tuning is
  ruled out (GA-01: 0 and 2 of 27 cells lost there).
- **O-1:** binary "quote supports value" counts with rule-of-three upper bounds replace the D-014
  numeric thresholds; over-claim is judged on all non-silent cells.
- **O-2:** ARCHITECTURE.md moves to facts / indicators / rules; D-013 becomes moot.
- **O-3 defaults:** turnaround and price are disclosure-only; a bare register entry earns
  'standard'; 'strong' needs a register entry plus a matching own formal document.
- **Op r483 (1):** the 15 ordinal anchor labels are replaced by a binary review page (~60 support
  checks on non-silent cells, plus false-silence strata readings), served on the review server.
- **Op r483 (2), O-4:** agents may fetch public register data and look up business identifiers from
  public registers within their terms; such identifiers are stored with a source receipt
  (register, URL, date). No unsourced hand-set identifiers. A real register file and its terms
  stay owed.
- **Owed:** O-5 human readings (~8 + ~15 cells), on the binary review page.
- **Carried in:** `HANDOFF.md`, `todo.md` CE-01 / BR-01 / RD-00 rows.

## D-017 — Op r493 no-review: precision by design (2026-12-06, operator via loop manager; recorded by planner)

- **Supersedes** the human-review parts of D-014, Op r483 (1) and O-5: the operator does no binary
  review and no labelling. The review page is no longer needed (reused for flagging or stopped).
- **(1) Precision first:** a cell is published as a finding only when it is grounded verbatim and
  confirmed by the independent local support check (a judge of another model family than the
  extractor). Refuted, unsure or unchecked cells are withheld and shown 'unverified' with their
  reason, never as a status. The causes of the RD-02 refuted cells are fixed. Each run reports a
  model-judged (LLM-built) precision figure. 'strong' and 'red_flag' need two-judge agreement.
- **(2) Auditable:** every published value carries its origin (source tier, URL, snapshot id and
  date, verbatim quote, rule or model and version, run id), exported and clickable.
- **(3) Production flagging:** a per-cell 'report an issue' control on the mosaic and entity page
  stores cell, reason, note and time in a triage queue the loop works (recheck, downgrade, fix rule).
- **M1 acceptance:** about 20 entities, five cell states, traceable origin on every value,
  model-judged precision reported, flagging live.
- **Carried in:** `HANDOFF.md`, `todo.md` RD-00 / CE-01 / BR-01 rows.

## D-018 — Support judge checks the stated fact; caps are a separate limit (2026-12-07, loop manager under Op r471 autonomy; recorded by planner)

- **Context:** the Fable M1 acceptance check (round 512) found most refutations in M1 run B came
  from the gate ceiling / partial cap lowering a cell's status to a rung whose text states a
  different fact than the quote; the support judge then judged the capped text.
- **Ruling:** the support judge checks the fact the quote states (the pre-cap claim). Caps stay as a
  separate, displayed confidence limit on the cell and never change the fact text being judged.
- **Order:** (1) finish judges (cell filter, second judge on the withheld strong/unchecked cells,
  a second-judge 'unsure' withholds); (2) apply this ruling and re-judge the capped cells;
  (3) gate-aware mosaic and entity page (withheld cells 'unverified', full origin incl.
  prompt_version, per-cell flag control on the review server). Then assess the remaining in-scope
  entities, fix the extractor errors, and re-run M1 acceptance.
- **Carried in:** `HANDOFF.md`, `todo.md` RD-00 row.

## Op r545 knowable only (2026-12-08, operator; drafted by executor, operator-owned per D-002)

- **Context:** LM r530 rubric ruling; the M1 review showed whole columns of "not stated" for
  criteria no provider in scope discloses through any available source.
- **Ruling:** a criterion, presence column or fact column is shown in the mosaic, entity pages,
  export and disclosure rows only if at least one in-scope provider has evidence for it from an
  available source (own site, formal documents, register, other public channel). Columns with no
  provider evidenced are left out of the published review and out of disclosure n/N.
- **Storage:** nothing is deleted or flagged; the rule is computed at render time
  (`landscape mosaic --knowable-only`), so a column returns once any company discloses.
- **Carried in:** `todo.md` RD-00 row, `docs/runs/M1-545.md`.

## LM r653 SC-06 cloud default sampling (2026-12-10, loop manager under Op r471; drafted by planner, operator-owned per D-002)

- **Context:** SC-06's acceptance asks for two repeats at temperature 0. The cloud screen backend
  refuses any temperature parameter, and the standing cloud-only ruling excludes a local temp-0
  rerun. Round 651 ran two cloud repeats (runs 1427/1428, 0.96 USD): both bounds held, 37 of 38
  entities agreed (PR #824, `docs/runs/SC-06.md` section 5).
- **Ruling:** (D) item takes the recommended option (Op r471): SC-06 is accepted on the cloud
  model's default sampling; temperature 0 is dropped from its acceptance.
- **Reason:** the cloud model refuses temperature 0, so the rule as written cannot be met on the
  only permitted backend.
- **Effect on reproducibility:** verdicts are not deterministic; a rerun on identical text may
  differ (1 of 38 did here). Repeatability is shown by agreement across repeats, not by identical
  output, and any rule that leans on screen verdicts states the repeat agreement it rests on.
- **Carried in:** `todo.md` SC-06 row, PR #824.

## LM r697 A row named after a legal unit counts only that unit (2026-12-12, loop manager under Op r471; drafted by planner, operator-owned per D-002)

- **Context:** two in-scope providers are named after a national legal unit, but nearly all their stored pages
  describe the international group. 28 of the 202 filled service and sector cells of the map
  come from those two rows (IDENT-697, PR #1285, `docs/runs/IDENT-697.md`).
- **Ruling:** the recommended option is taken (Op r471). A row named after a legal unit counts only
  that unit's own pages and register records. Group-level pages do not fill the unit's cells: the 28
  cells are dropped, and the 11 cells from the unit's register identifiers are added.
- **Optional:** group evidence may be kept as a separate note labelled as the group's, never as a cell.
- **Effect on fill:** the fill figure falls, because the dropped cells did not describe the provider in the row.
- **Carried in:** `todo.md` UNIT-698 row.

## Op 2026-12-12 Site terms that bar data collection are honoured (operator, relayed by the loop manager; drafted by planner, operator-owned per D-002)

- **Context:** the terms of one provider group's site bar collecting its data. The store held 36 of its
  pages, and no new crawl was allowed until a ruling (UNIT-700, open item site-terms-r701).
- **Ruling:** the terms are honoured. The 36 stored pages are deleted with every item and map cell derived
  from them, and the group's domains go on a crawl exclusion list.
- **The provider stays on the map** from public registers only: trade register, accreditation register, filings.
- **Effect on fill:** cells that rested on those pages become empty. That is the intended result.
- **Carried in:** `todo.md` SITE-707 row.

## Op 2026-12-12 Order of the next coverage work (operator, relayed by the loop manager; drafted by planner, operator-owned per D-002)

- **Ruling, in this order:**
  1. Parse the accreditation body's public scope documents into capability columns. They are authoritative
     and exist for every accredited provider.
  2. Parse the iXBRL financial statements of the open register API for revenue and employees, at 0 USD.
  3. Draft a grid redesign as a decision PR for the operator: keep the columns that public sources can fill,
     and show those that no public source can fill (price, turnaround) as 'not disclosed', not as gaps.
- **Conditions:** public sources only; a paid step is estimated first and stays under 6 USD; local compute
  only under a `gq` lease.
- **Known limit of (2):** FINSTMT-683 found digital statements for 0 of 13 company ids, and no personnel
  count in the API's described content. The item therefore repeats that free check before anything is built.
- **Carried in:** `todo.md` SCOPE-707, FINSTMT-707 and GRID-707 rows.

## Op PROPOSED: price and turnaround as columns, 'not disclosed' only after a search (PROPOSAL awaiting the operator; 2026-12-12; drafted by executor 708/A4, operator-owned per D-002)

- **Status:** PROPOSAL. Nothing here is decided until the operator merges it.
- **Context:** the ruling of 2026-12-12 (order of coverage work, item 3) asks for a grid that shows columns no public source
  can fill (price, turnaround) as 'not disclosed' and leaves them out of the gap count. Measured on the 23 map rows, both examples
  are public for some providers: turnaround is evidenced for 5 of 21 assessed (3 state a time), price amounts are in accepted
  statements of 3 of 23 (lower bound). Neither is a column of the capability map, so the ruling as written changes its fill by zero
  (309 of 1,104; 469 of 1,495). No column is shown so far to be unfillable (`docs/runs/GRID-707.md`).
- **Options:** (a) the ruling as written: gain zero, amends 'Op r545 knowable only' for mosaic, entity pages and export;
  (b) 'not disclosed' as a state of one provider's cell, only after a search; (c) turnaround and price as map columns from own sites.
- **Proposed ruling:** (c), then (b) for these two columns.
  1. Turnaround and price become columns of the capability map. They use the 2-provider rule, not the 30% rule for facts, which
     they miss (3 of 23 each; 7 needed). A turnaround cell needs a stated time; a claim of speed is not enough.
  2. A cell says 'not disclosed' only when the provider's own pages are stored and dated, the question was put to all their text in
     the site's languages, a second model confirmed the empty answer, and the unit rule (LM r697) was applied. Otherwise it stays blank.
  3. 'Not disclosed' cells stay in the denominator. The map reports three counts: value or listed; checked, not listed; blank,
     with 'not disclosed' named as a part of the blank cells.
  4. A whole column is 'not disclosed' and leaves the gap count only when such a search found nothing for every provider.
- **Relation to earlier rulings:** 'Op r545 knowable only' stands for columns without evidence, until (4) applies to one; (4) then amends it to
  show that column, still outside n/N. D-017's state 'not stated' is split into searched and not searched.
- **Effect on fill:** comparable map 309 of 1,104 (28.0%) to 315 of 1,150 (27.4%); whole map 469 of 1,495 (31.4%) to 475 of 1,541
  (30.8%). Without 'checked, not listed': 294 to 300 and 335 to 341. Six more facts, a lower percentage: that is the intended result.
- **Cost:** two code items; under 1 USD for (c), about 1 to 3 USD for one full search (estimates, dry run first).
- **Operator's choice:** merge as is, or name (a), (b) alone or (c) alone. Open: whether employees (5 of 23) and revenue (2 of 23),
  also found on own sites, get the same treatment.
- **Carried in:** `todo.md` GRID-707 row.

## Op 2026-12-13 Next fill work: accredited links, award notices, certificate databases (operator, relayed by the loop manager; drafted by planner, operator-owned per D-002)

- **The proposal above is decided:** the operator merged PR #1333 as it stood, so 'price and turnaround as columns,
  "not disclosed" only after a search' is in force. Its heading and status line still say PROPOSAL because this file is append-only.
- **Ruling, in this order:**
  1. Fix the links between accredited scope lines and columns that failed the independent check (SCOPE-708: 16% not
     supported) until they pass, so that the accreditation columns count cleanly.
  2. Add public procurement award notices, national and EU-wide, as an authoritative source for the sectors and services
     a provider has actually delivered.
  3. Add public certificate databases for management-system certificates.
- **Conditions:** public sources only; each source's terms and robots rules are respected; a paid step is estimated first
  and stays under 6 USD; local compute only under a `gq` lease.
- **Precision bar:** every new column needs at least 70% of its cells read as clearly supported.
- **Known limits, for planning:** in SCOPE-708 (verdicts LLM-built, limit 5%) one rule was clearly wrong and most other refusals
  were split passes that a second judge accepted, so (1) also needs a less noisy judge. The EU-wide award channel already exists: its
  last live run matched 33 of 938 awards to providers, by identifier (TEDM1-592), so (2) builds on it. For (3), the scope's source notes
  say that the terms of the main international certificate database bar automated lookups; such a source stays manual or is left out.
- **Carried in:** `todo.md` rows added when round 712 is reconciled.

## Op 2026-12-13 General sourcing rule: public sources may be queried unless explicitly forbidden (operator, relayed by the loop manager; drafted by planner, operator-owned per D-002)

- **Context:** CERT-713 read the terms of 15 public certificate sources: 7 bar automated use, 8 are silent, unclear or could not be
  read, none clearly allows it. Its rule treated unclear as not allowed, as earlier rounds had done for other sources. The loop
  manager first relayed that certificate databases are left out for now (`cert-sources-r713`); this ruling replaces that relay.
- **Ruling, for every source category** (registers, procurement notices, certificate databases, directories, associations, provider
  websites and the rest): a public source may be queried automatically unless its terms or robots.txt explicitly forbid it. Silence
  or unclear terms are not a bar, and an open licence needs no separate consent unless it explicitly forbids the use.
- **Conditions:** robots.txt and rate limits are respected; the client identifies itself honestly; no login or paywall is
  circumvented; public data only; one receipt is kept per lookup. New columns keep the 70% precision bar.
- **Explicit bans still hold,** for example the main international certificate database, which bars automated lookups, and the barred
  provider site. The conditions for person-level registers are unchanged.
- **Reopened** (re-check of the records on 2026-12-13, no new page read; sources by role, names in the private list):
  - certificates: the 8 unclear sources of CERT-713, each with a recorded reason before use. One of them forbids storing its content
    without consent, which may be an explicit ban. Three refused automated reading; such a refusal is not worked around;
  - award notices: the yearly open files of the home country, with no consent step, and the open files, statistics or notice sites of
    the four other countries of the tender query;
  - the business directories and certificate sites that UNIT-700 left out because no terms were recorded;
  - catalogue entries still marked 'to confirm': association member lists, further accreditation registers, company registers, exhibitor
    lists, expert lists and one more national notice service.
- **Read again:** the trade association of UNIT-700, whose terms restrict commercial use.
- **Not reopened:** the 7 barred certificate sources, the barred provider site, social networks excluded by their terms, paid
  databases, and the home country's notice API, which needs an account and acceptance of its terms by the operator.
- **Order:** award notices still follow the lost-bid fix (TENDER-714) (loop manager, 2026-12-13, under Op r471).
- **Carried in:** `todo.md` rows CERT-715, TENDER-714, TENDER-715 and SOURCE-714.

## Op PROPOSED: accredited links closed with one judge (PROPOSAL awaiting the operator; 2026-12-13; drafted by planner, operator-owned per D-002)

- **Status:** PROPOSAL. Nothing here is decided until the operator merges it.
- **Context:** the ruling of 2026-12-13 (next fill work, item 1) asks that the links between accredited scope lines and columns
  are fixed until they pass the independent check. One LLM judge, the only one of seven candidates that qualified on the 125 controls,
  supports 833 of the 834 links (0.1% wrong, 95% interval 0.0-0.7, limit 5%; held-out half 1 of 398). The rule set beforehand also
  asks for a qualified second judge of another model family. None was found (SCOPE-713, SCOPE-714, SCOPE-715), so the check is not
  passed under that rule.
- **Proposed ruling:** item 1 is closed with this gap named. The accreditation columns keep counting as they do now, no further judge
  is tried, and every statement about these links says that one LLM judge checked them, without a qualified second judge or an expert.
- **Alternative 1:** the one known candidate that may still qualify, with its reasoning on, for about 10 to 20 USD; this is over the 6 USD limit per run.
- **Alternative 2:** the 41 accredited cells are left out of the counts until a second judge qualifies.
- **Effect on fill:** none under the proposed ruling.
- **Carried in:** `todo.md` SCOPE-715 and PAGE-715 rows.

## Op 2026-12-13 Data already held stays in use; site terms only stop new crawls (operator, relayed by the loop manager; drafted by planner, operator-owned per D-002)

- **Replaces** 'Op 2026-12-12 Site terms that bar data collection are honoured' and the loop manager's relay of 2026-12-13 (round 719) that
  applied it to two more sites. Both stay above because this file is append-only.
- **Reason:** the system is internal, and its data is never published or shared.
- **Ruling:**
  1. Page data that is already held from a site whose terms bar use stays in use, also in models, items and map cells. Nothing more is purged.
  2. Such a site is not crawled again. An exclusion in the scope pack stops requests only; it is not a ban on use.
  3. What was purged on 2026-12-12 and 2026-12-13 is restored from what is still held (older stores, raw files, history of the private
     pack), without a new crawl. What cannot be recovered is reported.
  4. The code that kept stored pages of excluded domains from models (PR #1335, #1339) is changed accordingly.
- **Unchanged:** a site that refused the client (403) is not crawled again and the refusal is not worked around; the crawler identifies
  itself honestly; no login or paywall is circumvented; the general sourcing rule of 2026-12-13; the conditions for person-level registers.
- **Planner note, not part of the ruling:** should the system or its data ever be published or shared, this ruling no longer has its reason and needs a new decision.
- **Carried in:** `todo.md` rows SITE-721 (code) and SITE-722 (data); the open part of SITE-719 is cancelled.

## LM r721 Reserved questions are asked only where the profile lists the offering (2026-12-13, loop manager under Op r471; drafted by planner, operator-owned per D-002)

- **Context:** a question with `requires` is reserved for providers with a certain offering. The gate ceiling of D-013 still asks it when
  the profile does not list that offering, and caps the level. Measured in docs/runs/ASSESS-720.md (all readings by an LLM).
- **Ruling:** option B of ASSESS-720. A reserved question is asked only where the profile lists the offering, even if weakly; the cap stays
  for that case. Where the offering is not listed the question is closed.
- **Reason:** of the 5 stored answers given under the cap 0 were read as right, and in the replay all 6 known wrong answers come back under
  the present rule.
- **How:** inside the rule. `--no-gate-ceiling` does not become the default, since that flag is in the input hash of every question.
- **Standing capped answers** are retired when their pairs run again.
- **Known cost:** an offering that the profile missed is no longer found by asking.
- **Carried in:** `todo.md` ASSESS-721 row.

## Op 2026-12-13 A local model is unloaded when its run ends (operator, relayed by the loop manager; drafted by planner, operator-owned per D-002)

- **Context:** several projects share the local GPUs. A model that stays loaded after a run looks like a reserved card.
- **Ruling:** every local LLM run unloads its own model when it ends, after success, failure or interrupt. For each `llm=<id>` claim of the
  run: POST `<gateway base>/api/models/unload/<id>`.
- **Never** call the unload address without a model id: it unloads the models of other projects.
- **How:** one shared helper, used by every run and lane with an `llm=` claim, tested with a fake server; the rule goes into the agent or
  lane documents. Until it lands, such a run unloads its model by hand before it reports done.
- **Carried in:** `todo.md` LLMUNLOAD-721 row.

## Op 2026-12-14 M1 is closed out: one fresh crawl, freeze, delivery, then stop (operator, relayed by the loop manager; drafted by planner, operator-owned per D-002)

- **Replaces** the open-ended improvement of the M1 map.
- **Ruling, in this order:**
  1. **One fresh crawl** of the 23 providers on the map, with the improved page reader (PR #1398) and the honest crawler identity,
     including the linked pages that are not held yet and the web shop that holds prices. `excluded_domains` and `no_crawl_domains` stay in
     force. Local models run under `gq` leases and are unloaded after each run. Every paid step is estimated first and stays under 6 USD.
     Then the stored pages are read again and the answers refreshed. Fill is reported before and after: comparable map, whole map,
     publishable answers.
  2. **Freeze and delivery.** The final map and its stores are tagged. The capability map is served on the shared review hub under one
     stable name, `domain-mapper-m1`; it replaces the dead lane serve484c, whose tabs are closed. A short method and coverage note goes with
     it, made from the hub's report template: what the map covers, the sources and their tiers, what is known, what public sources cannot
     tell, and the open gaps.
  3. **Stop.** M1 is not polished further. The operator is asked to choose: M2 with a wider scope (Sweden once the register key exists, or
     neighbouring segments), or a pause of the loop.
- **Until that is answered** only maintenance runs: fixes, the supervisor's weekly-limit pattern, and operator inputs such as the manual
  certificate list.
- **Carried in:** `todo.md` rows M1-CLOSE-1 to M1-CLOSE-3 (added when round 726 is reconciled).
