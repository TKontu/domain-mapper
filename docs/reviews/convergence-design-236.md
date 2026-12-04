# Convergence design 236: from messy pages to an accurate picture of what an entity delivers

Planning-only design ordered by the operator (2026-11-29, major issue: the reasoning algorithm
over-claims). Round 236, Fable lane. Read: `AGENTS.md`, `ARCHITECTURE.md`, `todo.md`,
`docs/items/EQ-03.md`, `docs/reviews/chain-review-209.md`, `docs/runs/EQ-01.md`,
`docs/runs/EQ-02.md`, `docs/runs/GS-01.md`, `core/assess.py`, `core/verify.py`,
`core/retrieve.py`, `core/gold_pages.py`, `core/gold_pick.py`, `core/eval_metrics.py`,
`core/scope_pack.py`, `scopes/_example/` at base `64e0b99`. No code change, no live run, no network,
no private scope pack read, `.env` not read. Every `file:line` is at that base. Statuses quoted
from run records are LLM-built. Examples use the public illustrative pack (translation agencies).
Everything here is a proposal: the operator decides the architecture change (section 10), the
planner decides what becomes a backlog item.

## 1. Answer in short

The chain asks one narrow question per criterion of a handful of chunks that were chosen because
they contain the criterion's words. Nothing in it knows what the entity is. So a chunk that
contains the word is read as proof of the thing.

Proposed fix: reason top-down in three steps, and let each later step use only what the earlier
one established.

1. **Entity profile.** Read the whole stored site (and any other stored source about the entity)
   once, as long input. Record what the entity is and how it earns money, with quotes.
2. **Offering inventory.** From the same long input, list what the entity offers. For each
   offering record the relation (does it itself, resells, brokers, subcontracts, only mentions),
   the quotes, and a confidence computed by rule from the evidence, not self-reported by the model.
3. **Criterion assessment conditioned on the inventory.** A criterion that is about an offering is
   judged only if the inventory holds that offering as delivered by the entity itself. Otherwise
   the answer is "not stated" with a recorded reason, and no model call is made.

Three supporting changes: the verifier stops confirming a status and instead tests each inventory
quote for "does this say the entity itself does it"; evidence carries a source tier that limits
what it can establish; abstention gets reason codes so a rise in "not stated" can be read.

Cost: about 0.2 USD per entity on the cloud model under the assumptions in section 4, so the
8 gold entities cost about 1.5 USD per evaluation pass. The remaining cap (25 minus about 1.34
spent, `docs/runs/GS-01.md`) covers the evaluation several times over, but not repeated runs over
all entities. A local map-reduce path produces the same records without cloud spend.

The staged chain is built behind a flag and becomes the default only if the gold v2 comparison in
section 8 shows it.

## 2. Why the current chain over-claims

Five causes, each visible in the code. None is a defect in the sense of a broken function; the
chain does what it was designed to do.

| # | Cause | Where |
| --- | --- | --- |
| 1 | The query is the criterion's own words (hints, then the question), so selected chunks are the ones that repeat those words, whatever they say about them. | `core/retrieve.py:59-61` (`build_query`), keyword leg `:87-91`; the reranker also ranks on the question (`:134`). |
| 2 | The extractor sees at most `n` 6 chunks in a 12,000-character block and nothing else about the entity. It cannot tell a provider from a reseller, a directory or a customer story. | `core/retrieve.py:69`, `core/assess.py:268-301`. |
| 3 | The prompt asks to "choose one status using only the evidence below" and offers "not stated" only when "the evidence does not address the question". A chunk that names the topic does address it, so the model picks a non-silent status. The prompt never asks who performs the thing. | `core/assess.py:217-228`. |
| 4 | Grounding proves that a quote is in the chunk, not that the quote supports the claim. A verbatim quote of a menu entry passes every deterministic check. | `core/assess.py:304-361`. |
| 5 | The verifier is shown the extractor's status, quotes and rationale and asked whether the evidence "supports that status". It reads the same chunks with the same missing context, and is anchored on the claim. A "not stated" answer is never verified. | `core/verify.py:62-94`, `:111-112`. |

Two further facts shape the design:

- Adjudication is not wired: a disagreement or failed check is stored and the command exits 1
  (`app/cli.py:2583`). `evidence.source_tier` is not filled (`core/assessment_store.py:11-14`).
  So neither the "cloud adjudicates" branch nor the evidence hierarchy of `ARCHITECTURE.md:270`
  acts today.
- EQ-02 and EQ-03 improved what is crawled and what reaches the prompt (inner pages now supply
  most sampled evidence, no evidence chunk under 300 characters, `docs/runs/EQ-02.md`). They do not
  touch causes 3 to 5. Better retrieval of word-matching chunks can raise over-claiming, because
  more criteria now find a chunk that names their topic. Whether it did is unmeasured.

## 3. Staged pipeline

Stage 7 of `ARCHITECTURE.md` becomes three steps. Stages 1 to 6 and 8 to 12 keep their numbers.

```
stored pages of the entity (latest snapshot per page) + other stored sources
   │
   ▼
Site digest (deterministic, no model)            section 4.1
   │
   ▼
7a Entity profile        what it is, how it earns money, with quotes
   │
   ▼
7b Offering inventory    offering × relation × quotes × rule-based confidence
   │        └── inventory verifier: one check per item (section 6.3)
   ▼
7c Criterion assessment  gate on the inventory → conditioned extraction → checks
```

### 3.1 Naming

"Profile" already means two things here: weight profiles (`profiles.yaml`) and the published
3 to 5 sentence entity profile of stage 11. The stored record of step 7a is therefore named
`entity_brief` in schema and code. This document keeps the operator's term "entity profile" for
the step.

### 3.2 Step 7a: entity profile

Input: the site digest (4.1). Output, one record per entity and digest hash:

| Field | Values | Note |
| --- | --- | --- |
| `summary` | free text, at most 600 characters | What the entity is, in plain words. Used as context later, never as evidence. |
| `roles` | subset of `performer`, `producer`, `reseller`, `broker`, `publisher`, `association`, `other`, `unknown` | How it earns money. `performer`: does work for customers with its own people. `producer`: makes a product. `reseller`: sells what others make or do. `broker`: matches customers with third parties. `publisher`: writes about or lists others (directory, media). Each role needs one grounded quote. |
| `customers` | free text, at most 200 characters, or `unknown` | Who it sells to. |
| `site_kind` | `own_site`, `group_site`, `listing_page`, `parked_or_empty`, `unknown` | Whether the stored pages are the entity's own site at all. |
| `coverage` | pages read, pages omitted, characters read | Filled by code, not by the model. |

The role vocabulary is generic commerce, not domain content, and lives in the engine. A pack can
map roles to segments but does not need to.

An entity whose roles are only `publisher` or `association`, or whose `site_kind` is
`listing_page` or `parked_or_empty`, gets an empty inventory by rule. This catches the case the
M1 record already names: saved search results that are directories or articles, not providers
(`docs/runs/M1-01.md`, residuals).

### 3.3 Step 7b: offering inventory

Input: the same digest, the entity profile, and the pack's offering list (3.5). Output: zero or
more inventory items per entity.

| Field | Values |
| --- | --- |
| `offering_id` | a pack-declared offering id, or `unmapped` with the entity's own label |
| `label` | the entity's own words for it, at most 120 characters |
| `relation` | `self_delivered`, `subcontracted`, `resold`, `brokered`, `mentioned_only`, `planned_or_past`, `unclear` |
| `quotes` | verbatim quotes, each with a chunk id; grounded by the existing rule (`core/assess.py:8-12`) |
| `delivery_markers` | subset of the markers in section 5.2, each tied to one of the quotes |
| `confidence` | `high`, `medium`, `low`; computed by rule (below) |
| `verifier` | per-quote verdicts from the inventory verifier (6.3) |

The model proposes items, relation, quotes and markers. Code decides confidence:

| Confidence | Rule (all quotes grounded; verifier verdict `self` on the counted quotes) |
| --- | --- |
| `high` | one quote from tier `registry` or `formal_document` that names the offering, or two quotes from two different pages, at least one carrying a delivery marker, at least one from a page type that can establish (section 7). |
| `medium` | one quote with a delivery marker from a page type that can establish. |
| `low` | anything else that is grounded: a heading, a menu entry, a list item, a homepage line without a marker, a third-party page. |

An item with relation `mentioned_only` is still stored. Storing what was mentioned and rejected
makes the abstention explainable and gives the eval something to count.

### 3.4 Step 7c: criterion assessment conditioned on the inventory

Per entity and applicable criterion:

1. **Gate.** If the criterion declares `requires` (3.5): look up the inventory items for those
   offering ids whose relation is in the criterion's `delivery` list (default `self_delivered`
   only) and whose confidence is at least `medium`. None found: record "not stated" with an
   abstention reason (6.1) and stop. No model call.
2. **Evidence.** The gated items' quoted chunks come first. Then the chunks retrieval finds for
   the criterion (the EQ-03 path, unchanged), restricted to the entity as today. Packing as today
   (`pack_chunks`).
3. **Prompt.** Adds a context block marked not quotable: the profile summary and roles, and the
   gated inventory items with relation and confidence. The instruction changes from "choose one
   status" to: judge only what the entity itself delivers; a mention, a partner's or customer's
   activity, or a general word is not evidence; when in doubt answer "not stated".
4. **Checks.** As today, plus: a non-silent status needs at least one quote from a chunk that an
   inventory item with relation in `delivery` also cites, or a quote the verifier marks `self`
   (6.3). The top status of the scale needs the item at confidence `high`.
5. **Criteria without `requires`** (for example "are general terms published?") skip the gate and
   run steps 2 to 4 with the profile context only. The profile still helps: terms quoted on a
   broker's page may be a third party's.

The gate is the main effect. It replaces a judgement the model made implicitly and badly, per
criterion, with one explicit judgement per offering that is verified once and reused.

### 3.5 Pack additions (optional, neutral)

The engine cannot know what an offering is. Two optional additions to `rubric.yaml`; a pack
without them behaves as today:

```yaml
offerings:
  - id: certified_translation
    label: Certified translation
    definition: Translating documents and certifying the translation for official use.
    not_alone: [translation, certified, documents]   # words that are not evidence by themselves
    not_this: >
      Selling translation software; listing certified translators employed elsewhere;
      articles about certification.

topics:
  - id: certification
    criteria:
      - id: iso17100
        requires: [certified_translation]   # judged only if the inventory holds this offering
        delivery: [self_delivered]          # default; a criterion may also accept subcontracted
```

`not_alone` and `not_this` are the pack's way to name its own word traps (section 5.3). They are
pack content and never enter engine code (`ARCHITECTURE.md:391`).

### 3.6 What is stored

Two append-only tables, with the same provenance columns as `assessment`:

```
entity_brief(id, entity_id, digest_sha256, summary, roles_json, customers, site_kind,
             coverage_json, path {long|map_reduce}, model, prompt_version, run_id, created_at)
offering(id, entity_brief_id, entity_id, offering_id, label, relation, confidence,
         markers_json, verifier_json, created_at)
evidence(... offering_row_id NULL ...)        -- existing table gains one nullable reference
assessment(... abstain_reason NULL, pipeline {flat|staged}, entity_brief_id NULL ...)
```

Cache keys: profile and inventory by `(entity, digest hash, pack offering hash, prompt version,
model)`; the criterion step adds the inventory item ids to today's key
(`ARCHITECTURE.md:248`). An unchanged site costs nothing on a re-run.

## 4. Long-context use, budget and local fallback

### 4.1 Site digest

A deterministic text built per entity with no model call:

- pages: the latest snapshot per page (`latest_snapshot_ids`, EQ-03 rank 2), boilerplate already
  stripped (EQ-02 rank 5);
- page order: homepage, then pages by path depth and path, PDFs last; within a page, chunks by
  `seq`;
- each page starts with a header line `[page P] <final_url>`; each chunk with the existing
  `chunk_header` (`core/assess.py:116-132`), so chunk ids stay citable and grounding is unchanged;
- all text neutralised and placed in the untrusted evidence block as today;
- a character cap per entity (proposed 240,000, about 60,000 tokens). Over the cap, whole pages
  are dropped from the end of the order and counted in `coverage`. Nothing is cut mid-chunk.

The digest hash is the cache key. The digest replaces retrieval for steps 7a and 7b: when the whole
site fits, choosing chunks by keyword is the wrong tool, and the choice is what caused cause 1.

### 4.2 Two paths, same records

| Path | When | Calls per entity | Notes |
| --- | --- | --- | --- |
| **Long** (cloud) | digest within the cap and cloud budget available | 1 call for profile and inventory together; 1 verifier call for all inventory quotes; 1 call for all gated criteria | Default for the evaluation. |
| **Map-reduce** (local or cloud) | no cloud budget, cloud unreachable, or digest over the model's window | map: 1 call per page giving page notes (page kind, candidate offerings with relation and quotes); reduce: 1 call merging notes into profile and inventory; verifier and criterion step as above | Same schemas, same grounding, same confidence rules. |

Page notes are stored, so a changed page re-runs one map call and the reduce.

One call for profile and inventory together is a cost choice. Splitting them is the ablation to
run if the inventory still over-claims (section 8.5).

Batching all gated criteria of one entity into one call is new: today each criterion is its own
call. The schema is an array of today's extraction object keyed by criterion id; checks run per
criterion as today. If batching lowers quality on the gold cells, fall back to one call per
criterion; the gate already removes most calls.

### 4.3 Budget

Known: cap 25 USD, about 1.34 USD spent (`docs/runs/GS-01.md`, round 231). The only measured cloud
unit cost is the gold-pick cleaning judge: 0.389 USD for 52 calls, about 0.0075 USD per call on
evidence of median 3,545 characters (same record). Latest crawl: 324 snapshots over 48 entities
with snapshots, pack policy `max_pages` 8 (`docs/runs/EQ-02.md`, round 215).

Measured (CV-01, `docs/runs/CV-01.md`, round 238): gold v2 digests median 49,163 characters,
mean 60,999, max 189,435; all 51 entities mean 61,863. At about 4 characters per token, the gold
mean digest is about 15,300 tokens (the earlier assumption was 20,000). Not known: the configured
cloud rates (they are in `.env`, not read); rates of 3 USD per million input tokens and 15 USD per
million output tokens stay assumed.

| Call (long path) | Input tokens | Output tokens | USD at assumed rates |
| --- | --- | --- | --- |
| Profile and inventory | 16,300 | 2,500 | 0.09 |
| Inventory verifier | 6,000 | 800 | 0.03 |
| Criteria, batched | 9,000 | 2,500 | 0.06 |
| **Per entity (gold mean)** | 31,300 | 5,800 | **about 0.18** |
| Largest gold entity | 63,400 | 5,800 | about 0.28 |

| Use | Entities | USD |
| --- | --- | --- |
| One evaluation pass on the gold v2 entities | 8 | about 1.5 |
| Development on non-gold entities (section 8.6), 3 passes | 8 | about 4.4 |
| Three ablation passes on gold entities | 8 | about 4.4 |
| Final pass on gold entities | 8 | about 1.5 |
| **Planned total** | | **about 12** |
| One pass over all entities with snapshots | 51 | about 9.3 |

So the cap covers the evaluation with margin, and one population pass only if the evaluation
spends less than planned. A population pass is not needed to decide adoption and is not planned
here. The measured digest is below the assumption, so the plan stands; if actual tokens from the first
live CV-05 call exceed these estimates threefold, drop to two ablations and run development on the
local path.

Budget rules for every cloud run of these steps:

1. Pre-flight like `gold-pick --clean`: refuse to start unless cumulative cloud spend plus the
   worst-case cost of the planned calls is within the cap, and refuse zero cost rates
   (`core/gold_pick.py:430-455`). The per-run stop of `BudgetedLLM` stays as the second guard.
2. Per-entity ceiling: the digest cap bounds input; `max_tokens` bounds output. An entity over the
   cap takes the map-reduce path or is truncated by whole pages, as configured, and is counted.
3. Cache by digest hash, so a repeated pass pays only for changed sites and changed prompts.
4. Every run record gives calls, tokens and cost by purpose from `cost-report`.

Provider-side prompt caching of the digest prefix would cut the repeated input of the three calls.
The adapter does not send cache fields today; this is an optional later item and is not assumed
above.

### 4.4 Local fallback

The local path is the map-reduce row of 4.2 on the local extractor, with the local verifier
(different model family, as `ARCHITECTURE.md:348` asks). It exists for three cases: budget
exhausted, cloud unreachable, and routine re-runs after adoption.

Limits to state plainly:

- Local latency is the known bottleneck: about 500 s per screen call and verifier timeouts at
  900 s on the M1 run (`docs/runs/M1-01.md`). Map-reduce at 7 pages is 9 or more local calls per
  entity before any criterion. Call it one to two hours per entity at those latencies, unproven.
  The gate removes most criterion calls, which offsets part of it.
- A local model reading one page at a time loses cross-page context in the map step. The reduce
  step restores some. Whether local map-reduce matches the long cloud path is an eval question
  (section 8.5, run L1), not an assumption.
- Until that run exists, records from the local path carry `path = map_reduce` and their
  inventory confidence is capped at `medium`, so no top status rests on it.

## 5. Disambiguation rules

These are the rules the inventory prompt states, the inventory verifier checks and the confidence
rule enforces. They are written to be testable on a quote.

### 5.1 Who does what

| Test | Question | Outcome |
| --- | --- | --- |
| Actor | Who performs the action in the quote: the entity (first person, its own name, "our team"), a named other party, the reader, or nobody? | Entity: continue. Other party: `subcontracted`, `brokered` or `mentioned_only` by the next test. Reader or nobody (a general description of the field): `mentioned_only`. |
| Relation | Does the entity do the work, make the product, sell another's product, pass the customer to another party, or arrange for another party to do the work under its own contract? | `self_delivered` / `self_delivered` (as producer) / `resold` / `brokered` / `subcontracted`. |
| Object | Is the thing done named specifically (what, to what, for whom), or only by a general word? | General word only: not an item (5.3). |
| Time and mood | Is it stated as current fact? | Future ("soon", "planned"), past ("until 2020"), conditional ("can be arranged on request") or negated: `planned_or_past`, or `unclear` for conditional. |
| Owner | Does the page speak for this entity, or for a parent, sister unit or another brand? | Another unit: `mentioned_only` for this entity, unless it is a group-level document that the architecture lets entities inherit (`ARCHITECTURE.md:247`). |

Examples in the illustrative domain:

| Quote | Reading |
| --- | --- |
| "Our in-house translators deliver certified translations of court documents within three days." | `self_delivered`; markers: own staff, specific object, process detail. |
| "Certified translation" as a menu entry with no page behind it | Not established. Stored as `unclear`, confidence `low`. |
| "We work with a network of sworn translators across the region." | `brokered` or `subcontracted`; never `self_delivered` from this quote alone. |
| "Our platform helps agencies manage certified translation projects." | The entity is a `producer` of software; the offering belongs to its customers: `mentioned_only`. |
| "Certified translations are required for most visa applications." | General statement about the field: `mentioned_only`. |
| "Agency X, one of our customers, was certified last year." | A customer's fact: `mentioned_only`. |
| "From next year we will add certified translation." | `planned_or_past`. |

### 5.2 Delivery markers

A delivery marker is a feature of a quote that makes self-delivery more than a word match. The
model tags it; the verifier confirms it; the confidence rule counts it.

- `first_person_action`: the entity is the actor of a specific action.
- `own_resources`: own staff, premises, equipment or accreditation named for this offering.
- `process_detail`: steps, turnaround, inputs, deliverables or limits described.
- `commercial_terms`: a price, a price list, order terms or a contract clause for this offering.
- `formal_scope`: a certificate, licence or register entry whose scope names this offering.
- `dedicated_section`: the quote sits in a page or section whose heading path is this offering.

`dedicated_section` alone does not make `medium`: a section can be a heading over a paragraph of
general text. It counts together with one other marker.

### 5.3 General-word traps

Some words name a whole field and prove nothing by themselves: in the illustrative domain,
"translation", "certified", "documents", "quality", "solutions", "support". The observed
over-claim is exactly this pattern: a general word on a page read as the specific offering.

Rules:

1. A quote whose only link to an offering is a word in that offering's `not_alone` list cannot
   create an item above `unclear`.
2. A quote must contain the object of the offering, in the pack's definition or the entity's own
   words, for the verifier to return `self`.
3. A quote matching the offering's `not_this` description is `mentioned_only`, with the matched
   reason recorded.
4. Occurrences in navigation, footers, cookie or consent text, tag clouds, link lists, form option
   lists, image captions and page titles are `low` at most.
5. Lists count once. "We offer A, B, C, D and E" with no page or section behind any of them gives
   each item `low`. A provider that really delivers them describes at least one somewhere.
6. Negative and comparative text ("unlike agencies that offer certified translation, we ...") is
   `mentioned_only`.
7. Job advertisements show intent to build a capability: `low`, marker none.
8. Customer stories describe the customer's activity unless the entity is the actor of the quoted
   sentence.
9. The same text on several pages or language versions is one piece of evidence (independence,
   section 7.3).

The engine holds no trap words. The lists are pack content; with an empty list rules 2 and 4 to 9
still apply.

## 6. Abstention, "not stated" discipline and the verifier

### 6.1 Abstention with reasons

Today "not stated" has one meaning in the prompt and several in practice. Proposed: the status
stays `silent` (no rubric change), and every silent assessment records why.

| `abstain_reason` | Meaning | Set by |
| --- | --- | --- |
| `no_pages` | The entity has no stored page. | code |
| `not_a_provider` | Profile roles or site kind exclude an inventory (3.2). | code, from 7a |
| `not_in_inventory` | No inventory item for the required offering at all. | gate |
| `not_self_delivered` | Items exist, none with an accepted relation. | gate |
| `weak_delivery_evidence` | An item with an accepted relation exists, confidence `low`. | gate |
| `not_addressed` | Gate passed or not needed; the extractor found nothing on the criterion. | extractor |
| `verifier_downgrade` | The extractor claimed a status; the verifier found no `self` quote. | route |
| `conflict` | Sources contradict each other (7.4). Also raises a review item. | code |

This makes the silent rate decomposable. `not_in_inventory` after a full digest read is close to
"the site does not say it"; `weak_delivery_evidence` is "the site hints at it". Whether a pack
wants to publish "not offered" as its own status instead of "not stated" is a rubric question for
the domain expert **(H)** and is not proposed here.

### 6.2 Discipline rules

1. The burden of proof is on the non-silent status. Absence of delivery evidence is "not stated",
   never the lowest non-silent status. A weak status is for weak performance that is stated, not
   for weak evidence.
2. No status from context. The profile summary, inventory lines and neighbour chunks are for
   reading only and cannot be quoted, as neighbours already are (`core/assess.py:211-216`).
3. The top status needs an inventory item at `high`. This uses the same notion of top status as
   the false-strong metric (highest value in the scale, `docs/items/EV-02.md`), so it holds for any
   polarity a pack chooses.
4. A partly covered digest (pages omitted, section 4.1) cannot produce `not_in_inventory` at full
   strength: the reason is stored with `coverage` and the cell is flagged for the retrieval
   fallback of 3.4 step 2.
5. Abstaining is never free of measurement. Section 8 counts misses (human non-silent, auto
   silent) beside over-claims, so a pipeline that abstains on everything fails the evaluation.

### 6.3 Verifier role

From "do you agree with this status?" to three narrower jobs:

| Job | Input | Output | Why |
| --- | --- | --- | --- |
| **Inventory verifier** (new, main job) | One inventory item's quotes, each with its chunk, heading path, URL and neighbours; the offering's definition, `not_alone` and `not_this`. Not the relation the extractor chose, not its confidence. | Per quote: `self`, `other_party`, `mention`, `unclear`, plus confirmed markers and a one-line reason. | The over-claim is born in the inventory. One check per item is reused by every criterion that requires it. The verifier decides blind, so it cannot be anchored on the extractor's claim (cause 5). |
| **Criterion verifier** (changed) | The extractor's quotes and the status definitions, without the extractor's status and rationale. | The verifier's own status. Agreement is computed by code. | Removes anchoring. A disagreement becomes a pair of statuses that can be ordered, not a boolean. |
| **Silent audit** (new, sampled) | A seeded sample of gated-out cells with the digest pages most similar to the criterion. | Would a careful reader find delivery evidence? yes or no, with a quote. | Measures misses on the population without labels. Sampled, so the cost is bounded; counts go to the run record. |

Routing changes with it:

- Inventory verifier returns no `self` quote: the item's relation is lowered to what the verifier
  found. No adjudication. Disagreement resolves towards abstention, because a false "strong" is
  the most harmful error (`ARCHITECTURE.md:362`).
- Criterion verifier's status is lower than the extractor's: take the lower, confidence `medium`.
  Higher: keep the extractor's, confidence `medium`. Equal: `high`, as today.
- Deterministic check failure, or `conflict`: review item. The cloud adjudication branch of
  `ARCHITECTURE.md:239` stays the target for these, but it is not wired today and this design does
  not depend on it.

The verifier remains a different model family from the extractor. In the cloud evaluation pass,
that means the local verifier or a second cloud model; using the same model for both is a recorded
shortcut for the first pass only, with the ablation in 8.5 showing what the verifier adds.

## 7. Source weighting

### 7.1 Principle

No numeric weights and no averaging. Each source tier has a ceiling on what it can establish, and
conflicts are surfaced, not blended. This extends the evidence hierarchy already in the
architecture (`registry > formal_document > marketing_page > third_party`, `ARCHITECTURE.md:270`),
which the code does not fill yet.

### 7.2 What each source can establish

| Tier | Source | Can establish an offering as self-delivered | Notes |
| --- | --- | --- | --- |
| `registry` | Authoritative register entry, certificate scope from the issuing body | `high`, if the scope names the offering | Also the only tier that can contradict the entity's own claim (stage 9). Says nothing about offerings outside its scope. |
| `formal_document` | The entity's own PDFs: terms, price list, certificate copy, scope annex, annual report | `high`, if it names the offering in a scope, price or contract context | Needs the PDF path (EQ-02 rank 4, open; 0 PDF evidence so far, `docs/runs/EQ-02.md`). Dated; a newer one supersedes an older one. |
| `marketing_page` / dedicated | Own site page or section about the offering | `medium` alone; `high` with a second independent quote | The main source in practice. |
| `marketing_page` / about, homepage body | Own site | `medium` only with a marker other than `dedicated_section`; else `low` | Good for the profile (7a), weak for the inventory. |
| `marketing_page` / navigation, footer, lists, titles | Own site | `low` | Section 5.3 rule 4. |
| `marketing_page` / news, blog, jobs, customer stories | Own site | `low`, or `medium` if the entity is the actor of a specific action in the quote | Good for `planned_or_past` and for dating. |
| `third_party` / formal | Tender award notices, publications | Corroborates; `medium` for track-record criteria that name them | The entity did not write it, which is its value. |
| `third_party` / listings | Directories, comparison pages, search snippets | `low`; corroborates only | Often written by the entity or copied from it (`ARCHITECTURE.md:171` already calls these low tier). |
| `expert_note` | Domain expert annotation | As the expert states | Outside this design; kept as is. |

Page type within the own site is derived by code from the URL path, heading path and position in
the page, extending `page_type` in `core/evidence_audit.py:37`. Pack-declared path patterns can
refine it; the engine holds none.

Note, 2026-12-04 (SO-06): this implements "Pack-declared path patterns can refine it; the engine holds none"
for the `formal_document` row. The scope pack may list literal terms in `formal_documents`. An own-site
PDF (content type `application/pdf`) has the tier `formal_document` and no page kind when a term is in
its file name (the last path segment) or in its title (the first heading of the document, on page 1).
Every other own-site PDF and every HTML page stays `marketing_page`, and so does all else in doubt: a
term in a directory name, in a later heading or in the text does not count, because the tier lifts the
ceiling to `high`. Without terms nothing changes. Details: [SO-06](../items/SO-06.md).

"Other sources about the company" in the operator's direction means, in engine terms: register
records and formal third-party notices already named by the architecture (stages 2 and 9), plus
PDFs. None of these is stored for real entities today. The design accepts them through the same
digest with a tier label per page, and does not wait for them: the first version runs on the own
site alone, with ceilings that keep it honest about that.

### 7.3 Independence

Two quotes count as two only if they come from different pages and their normalised text differs.
Language versions of one page count once. This reuses the normalisation of the boilerplate strip
(EQ-02 rank 5).

### 7.4 Conflict

- Registry against own claim: registry wins; the claim check outcome is `contradicted` (stage 9,
  unchanged).
- Formal document against marketing page: the formal document wins if it is newer or undated
  marketing; else `conflict`.
- Own site against third-party listing: own site wins; no conflict recorded (listings go stale).
- Two own pages against each other (one says the entity does it, one says a partner does):
  relation `subcontracted` if both can be true, else `conflict`.

`conflict` always raises a review item and yields "not stated" until resolved.

## 8. Evaluation plan on gold v2

### 8.1 Baseline

Gold v2 labelling continues unchanged and is the baseline. 37 cells over 8 entities are served,
not yet labelled; LLM-built statuses of those cells: weak 13, strong 11, standard 9, silent 4
(`docs/runs/GS-01.md`, round 231). The operator labels blind, from the frozen evidence.

- **B0**: the current chain's statuses for the 37 cells (the key file of the pick).
- **C1**: the staged chain on a copy of the same run DB, same snapshots, no re-crawl, for the
  8 gold entities only, stored as `pipeline = staged`.

Both are compared with the same labels by `landscape eval`. The harness needs one addition: select
assessments by pipeline, not only by rubric version (backlog CV-02).

### 8.2 Metrics

| Metric | Definition | Expected direction | Status |
| --- | --- | --- | --- |
| False-strong rate | auto is the top status, human is not, over n | Down. The primary harm metric. | Implemented (`core/eval_metrics.py`). |
| **Over-claim rate** | auto non-silent and (human silent, or auto's value above human's), over n | Down, strongly. This is the observed defect; false-strong sees only its top slice. | New (CV-02). |
| Silent rate | auto silent over n | Up. Read only together with the next two. | Implemented. |
| **Miss rate** | auto silent, human non-silent, over n | Must not rise much. The cost of abstaining. | New (CV-02). |
| **Correct-abstention share** | auto silent and human silent, over auto silent | Up. | New (CV-02). |
| Cohen's κ | unweighted, as implemented | Up, or not down. | Implemented. |
| Accuracy | exact agreement | Up. | Implemented. |
| Abstain reasons | counts per reason on C1 | Descriptive. | New (CV-07). |

"Can't judge" answers never become labels (`core/gold_import.py`), so those cells drop out of both
sides.

### 8.3 Reading the numbers honestly

- n is at most 37. One cell is 2.7 percentage points. Per criterion, n is below the provisional
  `min_n` 10 (`eval/thresholds.yaml`). Report the overall row with counts, and the paired table:
  cells where B0 is right and C1 wrong, and the reverse. Do not report per-criterion κ as a
  finding.
- The gold cells were picked among cells with readable evidence, 33 of 37 non-silent in B0. So
  B0's silent rate on gold is low by construction, and the set can show over-claims well and
  misses poorly. The silent audit (6.3) and the inventory labels (8.4) cover misses.
- The label is "what does the frozen evidence support". C1 reads the whole site and may be right
  from pages the labeller did not see. For each cell where C1 disagrees with the label, record
  whether C1's quotes lie inside the frozen evidence. Disagreements that rest on outside evidence
  go to a short second-pass page showing C1's evidence, blind to which chain produced it. These
  are reported as their own row, never merged silently into the first-pass numbers.
- The direction that matters most is safe from that problem: where the labeller says "not stated"
  from evidence the old chain called positive, and C1 abstains, no outside evidence is involved.

### 8.4 Inventory labels (small addition, operator's choice)

The root cause is in the inventory, so measure it there: for the 8 gold entities, the operator
marks per entity and pack offering one of: delivers itself, other relation, not offered, cannot
tell from the site. Served on the same review server with the entity's own pages linked, blind to
the model inventory. About 8 times the number of offerings; **(H)**.

Metrics: precision of `self_delivered` at `medium` or above (the share the operator confirms), and
recall. Precision is the number this design exists to raise. Labels stay in the private scope
repository (D-003).

### 8.5 Runs

| Run | What | Shows | Cloud cost (section 4.3 assumptions) |
| --- | --- | --- | --- |
| B0 | Current chain, existing statuses | Baseline | 0 |
| A1 | Gate only: inventory from the long path, old extractor prompt and old verifier | What the gate alone buys | about 1.5 USD |
| A2 | A1 plus the conditioned prompt and batched criteria | What conditioning adds; whether batching hurts | about 1.5 USD (inventory cached) or less |
| C1 | A2 plus the verifier role change | The full design | about 1.5 USD or less |
| L1 | C1 on the local map-reduce path | Whether the fallback holds | 0 cloud; long wall-clock |

If C1's inventory precision is poor, one more ablation splits profile and inventory into two calls.

### 8.6 Keeping the gold set clean

Prompts, rules and marker lists are developed on entities outside the gold 8: the 7 pilot labels
and audit frames from non-gold entities. The gold cells are run only for the runs above. Any prompt
change after seeing gold results is recorded with the run, and the final numbers are quoted with
the count of such iterations.

### 8.7 Proposed adoption rule (the operator sets the numbers)

Make the staged chain the default if, on gold v2 with operator labels:

1. over-claim rate of C1 is at most half of B0's, and false-strong rate of C1 is not above B0's
   and within the scope's threshold (provisional 0.05);
2. miss rate of C1 is not more than 2 cells above B0's after the second pass of 8.3;
3. κ of C1 is not below B0's;
4. inventory precision (8.4), if labelled, is at least 0.9 at `medium` or above.

If 1 holds and 2 fails, the design over-abstains: relax the gate to `low` plus verifier `self`
and re-run before deciding. If 1 fails, the inventory is not the fix it is claimed to be and this
design is wrong on its main point.

## 9. Migration as proposed backlog items

Proposed ids use a new prefix `CV`; the planner assigns the real rows. Each is one PR, generic
engine code only, behind the `--staged` flag where it changes behaviour. Flag lifecycle: removed
by CV-11 when the adoption rule is decided either way.

| Id | Item | Needs | Decision | Acceptance |
| --- | --- | --- | --- | --- |
| CV-01 | Site digest builder and `landscape digest --entity/--all --stats`: deterministic text per 4.1, prints pages, characters, omitted pages. No model call. | EQ-03 rank 2 (merged) | none | Stats on the gold v2 run DB recorded in `docs/runs/`; section 4.3 table recomputed from them (done round 238, `docs/runs/CV-01.md`). |
| CV-02 | Eval additions: over-claim rate, miss rate, correct-abstention share; `landscape eval --pipeline`; paired B-versus-C table. | EV-01, EV-02 | none (adds metrics, removes none) | Hand-computed fixtures; existing output unchanged without the new options. |
| CV-03 | Pack schema: optional `offerings` and criterion `requires` / `delivery`; `_example` pack gains one offering; `landscape validate` counts them. | decision D-009 | **(D)** | A pack without them validates and assesses byte-identically. |
| CV-04 | Stores: `entity_brief`, `offering`, `evidence.offering_row_id`, `assessment.abstain_reason`, `assessment.pipeline`; append-only; current views. | D-009 | **(D)** | Round trip on SQLite and Postgres; bounded reads. |
| CV-05 | Steps 7a and 7b, long path: prompt, schema, grounding, rule-based confidence, cumulative budget pre-flight; `landscape understand --entity`. | CV-01, CV-03, CV-04 | none beyond D-009 | Offline with fake models incl. the injection corpus; then one live entity outside the gold 8, cost in the run record. |
| CV-06 | Inventory verifier (6.3) and relation lowering. | CV-05 | none | Fake-model tests for each verdict; blind input checked by test (no relation or confidence in the prompt). |
| CV-07 | Step 7c: gate, abstain reasons, conditioned prompt, batched criteria, criterion verifier without the extractor's status; `landscape assess --staged`. | CV-05, CV-06 | none | Flag off keeps prompts and unit hashes byte-identical; gate decisions unit-tested per reason. |
| CV-08 | Source tier and own-site page kind on evidence rows; ceilings of section 7 in the confidence rule. | CV-04 | none (fills a column the architecture already has) | `evidence-audit` reports tiers; ceilings unit-tested. |
| CV-09 | Map-reduce path (page notes, reduce), local model; confidence cap for `path = map_reduce`. | CV-05 | none | Same records as the long path on a fixture; one live local entity, wall-clock recorded. |
| CV-10 | Evaluation runs B0, A1, A2, C1 (and L1) on a copy of the gold v2 DB; second-pass pages for outside-evidence disagreements; run record with counts and cost. | CV-02, CV-07, operator's gold v2 labels | **(H)** labels | Section 8 tables filled in `docs/runs/`; nothing private in the record. |
| CV-11 | Decide the default from CV-10, remove the flag, re-assess; or close the design as not adopted. | CV-10 | **(D)** | Recorded decision; flag gone. |
| CV-12 | Inventory label pages (8.4) on the review server. | CV-03, GS-02, GS-03 | **(H)** | Pages served; import into the private scope repository. |
| CV-13 | Silent audit (6.3), sampled, counts only. | CV-07 | none | Counts in the run record; spend bounded by the sample size. |

Order: CV-01 and CV-02 can start now; they need no decision and both help the current chain
(digest sizes; an over-claim number for B0 as soon as labels exist). CV-03 and CV-04 wait for
D-009. Then CV-05, CV-06, CV-07, with CV-08 beside them. CV-10 as soon as the labels and CV-07
exist. CV-09, CV-12 and CV-13 are parallel and not on the path to the adoption decision, except
L1.

Existing items this design depends on or changes:

- EQ-03 stays valid. Retrieval is still used in step 7c and as the fallback for oversize sites.
  Its open real-run evidence is unaffected.
- EQ-02 rank 4 (PDF path) feeds the `formal_document` tier. The design runs without it, with the
  ceilings of section 7.
- GS-05 gold v2 labelling continues as is; no change to pick rules or pages.
- The unwired adjudication branch and the review queue stay as they are; `conflict` and check
  failures produce review items for when they exist.

## 10. Architecture change, for the operator

This design changes `ARCHITECTURE.md`: stage 7 becomes 7a to 7c; two concepts, two tables and
three columns are added; the rubric shape gains optional `offerings` and `requires`; the routing
table gains rows; the verifier's role changes; section 7 gains metrics. Under `AGENTS.md` ("no
silent design changes") and D-002 this needs a recorded decision and an operator merge.

The proposed change and a `docs/decisions.md` entry D-009 are in a separate PR on branch
`decision/convergence-236`, parked for the operator. D-008 is itself parked in open PR #471;
both append to `docs/decisions.md`, so the second one merged needs a trivial rebase.

Options the decision records:

- **(a) Staged chain as the target, built behind a flag; default switch is a second decision bound
  to the CV-10 numbers.** Recommended.
- **(b) Gate only, no long input:** build the inventory from retrieved chunks with the
  disambiguation rules and the blind verifier. Cheaper, no digest. Keeps cause 1 (chunks chosen by
  word match) and has no entity-level context, so it is expected to fix less; it is also run A1
  minus the digest, so it can be measured later inside option (a).
- **(c) Keep the flat chain, tighten the prompt and the verifier only** (sections 5 and 6.3 applied
  per criterion). No schema or architecture change. Pays the disambiguation cost once per
  criterion instead of once per offering, and cannot reuse a verified judgement.

## 11. Risks and limits

- **Over-abstention.** The gate can hide real offerings that a site describes poorly. Measured by
  miss rate, the silent audit and inventory recall; the fallback is the relaxed gate in 8.7.
- **The inventory inherits the same error.** A long-input model can also read a general word as an
  offering. The defence is structural, not a better prompt: rule-based confidence, the blind
  per-quote verifier and the tier ceilings. Run A1 against C1 shows whether they work.
- **Pack effort.** `offerings` with `not_alone` and `not_this` is domain work **(H)**. Without it
  the gate has nothing to key on and only the profile context and verifier change apply.
- **Batched criteria** may lower per-criterion quality; measured by A2.
- **Small gold set.** 37 cells support a direction, not a precise rate (8.3).
- **Thin sites.** A provider known to be strong with a thin site stays "not stated". That is the
  open question already in `todo.md` (expert annotation), not something this design solves.
- **Injection surface.** A whole-site digest is more untrusted text in one prompt. The same
  delimiting and neutralising apply; the injection corpus must cover the new prompts (CV-05).
- **This review** read no run DB, frames or private pack. The causes in section 2 are read from
  code; their share of the observed over-claims is unmeasured until CV-02 gives B0 an over-claim
  rate. Token and cost figures are assumptions until CV-01. Expected effects are estimates; none is
  shown until CV-10 shows it.
