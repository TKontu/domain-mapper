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
- **Open for the operator:** choose (a), (b) or (c); set the adoption numbers in design
  section 8.7; whether the operator also labels the small per-entity offering set (design 8.4).
- **Carried in:** `ARCHITECTURE.md` (sections 1, 2, 3.2, 4 stage 7, 5, 6, 7); proposed backlog
  items CV-01 to CV-13 in the design review, to be entered in `todo.md` by the planner.
