# Chain review 209: crawl to assess, and why sampled evidence is homepage-only

One-off design review ordered by the operator before EQ-02/EQ-03 (round 209, assignment A1).
Read-only: code and tracked docs at base `6ed6d59`. No code change, no live run, no network, no
private scope pack read. Every `file:line` below is at that base. Statuses quoted from run records
are LLM-built. Recommendations are design input; the planner and operator decide what becomes an
item.

## 1. Answer in short

The sampled evidence is homepage-only because **the crawl stores only the homepage**, not because
retrieval or the extractor prefer it.

- The crawl policy default is one page per entity (`core/scope_pack.py:56`), with no priority paths
  (`core/scope_pack.py:57`) and link discovery off (`core/scope_pack.py:59`).
- With a budget of one, the target list is cut to the homepage alone (`app/cli.py:546-551`) and
  discovery never adds a URL (`app/cli.py:575`).
- Retrieval reads only chunks whose snapshot belongs to the entity (`core/keyword_search.py:126-129`),
  so the extractor can only quote homepage chunks.
- The run records agree: the first audited run used policy `max_pages` 1 (`docs/runs/M1-01.md:20`,
  `docs/runs/M1-01.md:55`) and holds 18 snapshots for 18 entities (`docs/runs/M1-01.md:94`); the
  second holds 52 snapshots for 54 entities (`docs/runs/GS-01.md:24`). Its policy value is not in
  a tracked record; at most one snapshot per entity is consistent with the same setting, not proof
  of it.

Two consequences for planning:

1. Raising the page budget in the pack is necessary but not sufficient. Three engine seams would
   still keep evidence thin: discovery finds nothing on hosts served under a `www.` name (2.1),
   PDFs cannot enter at all (2.3), and the extractor prompt silently keeps about three of six
   chunks (2.5).
2. Retrieval cannot be judged on the current data. With one short page per entity the candidate
   pool (`k` 24, `app/cli.py:2980`) is usually larger than the entity's chunk count, so every chunk
   sharing any query token is returned (`core/keyword_search.py:96`). EQ-03 numbers only mean
   something after EQ-02 has produced several pages per entity. The EQ-02 then EQ-03 order in
   `todo.md` is right.

## 2. The chain as built

### 2.1 Crawl

- The real-source driver runs `crawl` with no options beyond the scope (`scripts/live_real_m1_run.py:161`),
  so the pack's `crawl` section alone decides breadth (`app/cli.py:448`).
- Targets per entity: homepage, then `priority_paths` as exact absolute paths on the primary domain,
  cut to `max_pages` (`app/cli.py:542-551`). Paths are the same for every entity; a path a site does
  not have is fetched, skipped as non-2xx (`core/ingest.py:96-97`, `app/cli.py:666-668`) and still
  costs one unit of budget (`app/cli.py:561`, `app/cli.py:566-570`).
- Discovery, when enabled, fills the remaining budget first-in-first-out in document order
  (`app/cli.py:565`, `app/cli.py:573`, `app/cli.py:580-586`). There is no ranking of links, so the
  first links in the markup (often menus in page order, language switchers, legal links) take the
  budget. The architecture asks for priority URL patterns (`ARCHITECTURE.md:204`); the code has
  exact paths only (`core/scope_pack.py:52-53`).
- **Host matching defect.** Resolve strips a leading `www.` from the domain
  (`core/resolve.py:104-105`). Discovery compares each link's hostname with that bare domain exactly
  (`app/cli.py:571`, `core/links.py:98`), and links resolve against the page's final URL
  (`app/cli.py:580`, `core/links.py:91`). A site that answers on `www.<domain>` therefore yields
  zero discovered links. Confirmed offline at the base: `extract_links(html,
  base_url="https://www.example.com/", host="example.com")` returns `[]` for relative and absolute
  same-site links. How many real entities this hits is unmeasured.
- Query strings are dropped from links (`core/links.py:51`), so sites that address pages by query
  parameter collapse onto the homepage key. Unmeasured; noted as a residual.
- PDFs are excluded from discovery by extension (`core/links.py:15-20`, `core/links.py:100-102`).

### 2.2 Snapshot

- One fetch per URL; the fetcher requests rendered raw HTML only (`adapters/firecrawl.py:160`) and
  defaults the content type to HTML when the backend names none (`adapters/firecrawl.py:186`).
- One append-only snapshot row per fetch (`core/snapshot_store.py:10-11`, `core/ingest.py:106-108`);
  raw bytes go to the blob store first (`core/ingest.py:99-105`).
- A second crawl adds a second snapshot of the same URL. Nothing downstream selects the latest one
  (see 2.4). A second crawl on a run DB has already happened (`docs/runs/M1-01.md:101-106`).

### 2.3 Parse and chunk

- The crawler hardwires the HTML parser (`app/cli.py:645`). It accepts only HTML media types
  (`adapters/html_parser.py:55`, `adapters/html_parser.py:363-364`). No PDF parser exists; the
  parser interface already carries pages (`adapters/parser.py:45-62`) and the chunker already
  chunks per page (`core/chunking.py:101-104`).
- A non-HTML body raises `ParseError` after the snapshot row is written (`core/ingest.py:106-115`);
  the crawler reports it as a failure (`app/cli.py:669-673`), which fails the entity's crawl unit
  (`app/cli.py:529-531`). So a PDF listed as a priority path today would fail that entity's unit on
  every run rather than add evidence.
- Boilerplate removal is by tag only: `nav`, `header`, `footer`, `aside`, `form`, scripts and styles
  are dropped (`adapters/html_parser.py:56-58`). Menus, banners and consent text built from plain
  `div` elements stay. Nothing compares pages of one site with each other.
- Chunking never merges small adjacent sections and has no minimum length
  (`core/chunking.py:26-28`, `core/chunking.py:110-127`). A heading followed by one short line is
  its own chunk. Confirmed offline: three short sections give three chunks of 2, 1 and 20 words.
  This matches the audit: 8 of 15 and 4 of 25 sampled evidence chunks are under 300 characters
  (`docs/runs/EQ-01.md:11-12`).
- The heading line is not part of the chunk text; it is stored only as `heading_path`
  (`core/chunking.py:16-17`, `core/chunk_store.py:100`). Language is never detected
  (`core/chunk_store.py:98`), although the architecture lists it (`ARCHITECTURE.md:213`).

### 2.4 Retrieve

- The driver calls `assess` with entity and criterion only (`scripts/live_real_m1_run.py:170`) and
  never runs `index`. Both runs therefore used the keyword-only path (`app/cli.py:2374-2375`,
  `core/retrieve.py:85-88`) with `n` 6 and `k` 24 (`app/cli.py:2979-2980`).
- The hybrid path and the reranker exist and are reachable by flags (`core/retrieve.py:91-104`,
  `app/cli.py:2982-2989`, `app/cli.py:2995-3002`) but have never been used by a real-source run.
  Embeddings and reranking are HTTP adapters built from settings (`app/cli.py:980-987`); the EQ-03
  row asks for in-process ones.
- The keyword query is the hints followed by the full question (`core/retrieve.py:57-59`). The
  architecture puts only the hints in the keyword leg and the question in the vector leg
  (`ARCHITECTURE.md:220`). The tokenizer has no stemming and no stopword list
  (`core/keyword_search.py:3-4`, `core/keyword_search.py:44-56`), so the question's function words
  score against every chunk, and a page in another language than the hints cannot match them.
- Scoring uses chunk text only (`core/keyword_search.py:82`, `core/keyword_search.py:94`); words in
  the heading path are invisible to retrieval.
- The corpus is every chunk of every snapshot of the entity (`core/keyword_search.py:126-129`,
  `core/vector_search.py:155-157`). After a re-crawl each page's chunks exist twice and can take two
  of the `n` slots with the same text.
- Retrieval returns `(chunk_id, text)` pairs only (`core/retrieve.py:143-149`): no URL, heading path
  or neighbouring chunk.

### 2.5 Assess (extract, verify)

- The prompt shows each chunk as an id and its text (`core/assess.py:107`); the extractor does not
  see the page URL, page title or heading path.
- **Silent truncation.** The evidence block is cut to 12,000 characters in rank order
  (`core/assess.py:121-129`, `core/assess.py:139`); chunks may be up to 600 words
  (`core/parse_chunk.py:38`). Confirmed offline: six chunks of 4,000 characters become three; the
  other three are dropped without a log line. On long pages the effective `n` is about 3, not 6.
  The verifier applies the same cut (`core/verify.py:102`, `core/verify.py:109`).
- Grounding is strict: a quote must match its cited chunk at the exact or normalised tier
  (`core/assess.py:8-12`, `core/assess.py:191-201`). This part of the chain works as designed and is
  not a cause of thin evidence.
- A silent extraction skips the verifier (`core/verify.py:107-108`) and stores no evidence rows,
  because rows are written per quote (`core/assessment_store.py:162-170`). The retrieved chunk ids
  are not stored anywhere (`app/cli.py:2404-2420`).

### 2.6 What the audit can and cannot see

- The audit classifies the page of each **evidence row** (`core/evidence_audit.py:136-149`). Silent
  assessments have none, so 34 of 40 and 31 of 40 sampled assessments (`docs/runs/EQ-01.md:11-12`)
  contribute nothing: the audit cannot tell "nothing relevant was crawled" from "it was crawled but
  not retrieved".
- `homepage` means the final URL's path is empty or `/` (`core/evidence_audit.py:35-44`,
  `core/evidence_audit.py:153`). A homepage that redirects to a language path counts as `other`.
  After EQ-02, a rise in `other` should be read together with snapshots per entity.

## 3. Ranked changes for EQ-02 (crawl and parse)

Each check uses `landscape evidence-audit --sample 40 --seed 1 [--frames]` on the new run DB,
compared with the baseline rows in `docs/runs/EQ-01.md:11-12`. A new run is a different population,
so compare shares, not raw counts.

| Rank | Change | Code seam | Expected effect | Check (evidence-audit) | Risk |
| --- | --- | --- | --- | --- | --- |
| 1 | Make the page budget real: the pack sets `max_pages` above 1 with discovery on, and discovery accepts the host the homepage actually answers on (the final URL's host, or `www.` treated as the same site). | Pack `crawl` section (`core/scope_pack.py:56-59`); `app/cli.py:571` and `core/links.py:98`. | Inner pages are stored for the first time. Largest single effect; every later change depends on it. | `page_types.other` above 0 (baseline 0 of 15 and 0 of 25); `non_silent` share above the baseline 6/40 and 9/40. | Crawl time and LLM spend grow with pages per entity. Accepting the redirect host must not widen to other sites: accept only the homepage's own final host. Changes the crawl unit hash, so all entities re-crawl (`app/cli.py:518-520`). |
| 2 | Rank discovered links instead of first-in-first-out: pack-declared patterns scored on the link path and anchor text, highest first; keep exact `priority_paths` but do not charge budget for a non-2xx one. | Frontier in `app/cli.py:564-586`; new optional pattern list beside `core/scope_pack.py:57`; anchor text needs `core/links.py:30-36` to keep it. | The budget goes to pages that answer rubric questions instead of the first links in the markup. | At the same `max_pages` as rank 1: `non_silent` share rises and `page_types.other` share of evidence rises against the rank-1 run. | Patterns are pack content: keep them out of the engine (genericity contract, `ARCHITECTURE.md:391`). Over-fitting to a few sites; keep a remainder of the budget for unranked links. |
| 3 | Minimum chunk length: merge a short section into its neighbour under the nearest shared heading, and put the heading path into the text used for search and for the prompt. | `core/chunking.py:110-127` (merge); `core/keyword_search.py:82`, `core/keyword_search.py:94` and `core/assess.py:107` (heading path). | Fewer fragments that match a hint word but carry no statement; headings become searchable. | Buckets `<100` plus `100-300` fall below the baseline 8/15 and 4/25; `only_one_short_chunk_share` stays at or below 2.5%. | Merging changes `heading_path` exactness (`core/chunking.py:26-28` chose not to merge for that reason): store the shared prefix. A quote taken from a prepended heading line would fail grounding unless the stored text includes it. Re-chunking drops embeddings (`core/chunk_store.py:28-30`). |
| 4 | PDF path: a paged parser behind the existing interface, a fetch that returns the document bytes, parser chosen by content type, PDF links allowed in discovery under a per-entity cap; an unsupported type is a skip, not a failed unit. | `adapters/parser.py:45-69`; `app/cli.py:645`; `adapters/firecrawl.py:160`; `core/links.py:15-20`; `core/ingest.py:109-115` with `app/cli.py:669-673`. | Formal documents become evidence; the architecture expects them (`ARCHITECTURE.md:204`, `ARCHITECTURE.md:212`). | `page_types.pdf` above 0 (baseline 0). | Largest build. The parser named in the architecture is a heavy dependency: needs a recorded decision. What the fetch backend returns for a PDF URL is unverified. Size and page caps are required (`adapters/parser.py:19-20`). Scanned documents need OCR. |
| 5 | Cross-page boilerplate strip: drop a chunk whose normalised text repeats on most of an entity's stored pages. | A per-entity pass after `store_chunks` (`core/ingest.py:116`) or at retrieval; today only tags are dropped (`adapters/html_parser.py:56-58`). | Repeated banners and menus stop competing for the `n` slots once several pages exist. Not visible today with one page per entity. | With `--frames`: no chunk text appears under two different URLs in the sample. | Only meaningful after rank 1. A real statement repeated on every page would be dropped everywhere: keep one copy rather than none. Needs a bounded per-entity pass (scale rule in `AGENTS.md`). |

Not recommended inside EQ-02: language detection (`core/chunk_store.py:98`). It has no reader yet;
add it when retrieval uses it.

## 4. Ranked changes for EQ-03 (retrieval and prompt)

| Rank | Change | Code seam | Expected effect | Check (evidence-audit) | Risk |
| --- | --- | --- | --- | --- | --- |
| 1 | Fit the prompt budget to what is retrieved: pack whole chunks into the budget in rank order, never cut one mid-text, and log how many were left out; size `n` and chunk length together. | `core/assess.py:121-129`, `core/assess.py:139`; `core/verify.py:102-109`; defaults `core/parse_chunk.py:38`, `app/cli.py:2979`. | The extractor sees the chunks retrieval selected; today ranks 4 to 6 are often dropped. Cheap and independent of embeddings. | `non_silent` share rises at the same crawl; evidence rows in bucket `>=1000` keep their `grounded` share. | More prompt tokens per call on a slow local model (`docs/runs/M1-01.md:37-38`). Changes results without a rubric change: bump the prompt version. |
| 2 | Retrieve from the latest snapshot per URL only. | `core/keyword_search.py:126-129`; `core/vector_search.py:155-157`; fingerprint `app/cli.py:2705-2710`. | No duplicate chunks after a re-crawl; evidence cites current pages. | With `--frames` on a twice-crawled DB: no assessment has two evidence rows with identical chunk text. | Old assessments keep citing old chunks (append-only, intended). Needs a "latest per URL" rule that treats the requested and final URL consistently. |
| 3 | Use the hybrid path in real runs: run `index` after crawl and pass the embedding and rerank models to `assess`; keyword leg on hints only, question to the vector leg and reranker. | `scripts/live_real_m1_run.py:161-171`; `core/retrieve.py:57-59`, `core/retrieve.py:91-104`; `app/cli.py:980-987` for the in-process variant. | Pages that answer in other words, or in another language than the hints, become retrievable. Matters once an entity has more chunks than `k`. | At the same crawl DB: `non_silent` share and `page_types.other` share of evidence against the keyword-only run. | In-process models add dependencies and memory: decision needed, and CI stays offline. Vector scan is O(entity corpus) (`core/vector_search.py:26-27`). Removing the question from the keyword leg changes ranking for criteria with few hints: measure before and after. |
| 4 | Give the extractor context: heading path, page URL and title in each chunk's label; optionally the previous and next chunk as context that cannot be quoted. | `core/retrieve.py:143-149` (return shape); `core/assess.py:107`; `core/verify.py:74`. | Fewer wrong readings of a fragment whose meaning sits in its heading or the lines before it. | Relevance judgement on `--frames` (the later step named in `docs/runs/EQ-01.md:15-16`); `grounded` share does not fall. | Quotes must still ground in the cited chunk (`core/assess.py:191-193`): context must be marked as not quotable. URL text is untrusted input and must be neutralised like chunk text (`core/assess.py:94-95`). |
| 5 | Store the retrieved chunk ids with each assessment, silent ones included, and let the audit report their page types. | `app/cli.py:2404-2420`; `core/assessment_store.py:162-170`; `core/evidence_audit.py:136-149`. | Makes retrieval measurable: separates "not crawled" from "crawled, not retrieved" from "retrieved, judged silent". | New audit counts for retrieved rows; existing counts unchanged. | Schema addition and an audit change; small. Could be done first as an enabler, since 31 to 34 of 40 sampled assessments are silent and invisible today. |

## 5. Suggested order

1. EQ-02 rank 1 (budget plus host fix), then one real-source run and an audit. This is the test of
   the main finding: if `page_types.other` stays 0, the cause is elsewhere and this review is wrong
   on that point.
2. EQ-03 rank 5 (record retrieved ids) and rank 1 (prompt budget): small, and they make every later
   step measurable.
3. EQ-02 ranks 2 and 3, EQ-03 rank 2.
4. EQ-02 rank 4 (PDF) and EQ-03 rank 3 (hybrid, in-process): each needs a recorded decision on the
   dependency first.
5. EQ-02 rank 5 and EQ-03 rank 4, judged on frames.

## 6. Limits of this review

- No run DB, frames or private pack was read. The pack's `crawl` section was not inspected; the
  policy value comes from `docs/runs/M1-01.md:20` and `docs/runs/M1-01.md:55` only.
- The `www.` host defect, the truncation and the short-chunk behaviour were confirmed by calling
  the functions offline with synthetic input. Their frequency on real sites is unmeasured.
- Fetch-backend behaviour for PDF URLs and for query-addressed pages is unverified.
- Expected effects are estimates. None is shown until an audit on a new run shows it.
