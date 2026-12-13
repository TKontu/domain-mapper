# CERT-714: own certificate claims asked again (round 717 / A3)

Base 38f6a30. Aggregates only (D-003), 0.038 USD. The reference is one LLM's reading (CERT-713), not an expert's. Everything here is the provider's own statement, never an independent receipt.
**Result: the stored answers are right for 4 of the 5 providers with a claim, up from 2. Both missed claims are now found. The answer that was rated too high is no longer too high, but it now misses the claim.**
**The 12 certificate files could be read: they are 3 certificates, each linked 4 times, valid until February 2029.** The new answers are in a private copy of the store only; the original store and the map are unchanged.

## The question asked again

Extractor deepseek-v4-flash with the existing command and its option that keeps group companies apart; rule frozen first (sha256 `f229f37e...`, 10:00:55 UTC).

| Provider | Before | Now | Right | Why it was wrong |
| --- | --- | --- | --- | --- |
| Missed claim 1 | not stated | certifier and number named | yes | the claim's pages were fetched a week after the question was asked |
| Missed claim 2 | not stated | stated, no certifier | yes | the report was first fetched after the question was asked |
| Rated too high | certifier named (sites abroad) | not stated | no | the claim is cut off: a long list of links does not fit the evidence limit |

- Judge of another family (MiniMax-M3.1-Flash): 3 of 3 quotes support the answer and are about the provider. The third answer has no quote to judge.
- **The first cause is general:** 20 of the 21 providers with an answer have pages fetched after it. For 8 of them a later page names the standard; CERT-713 finds a claim of their own for 5 of these 8.
- **The second cause:** packing stops at the first text piece that does not fit, so 5 of 6 search hits were dropped. An extra search word did not help (one trial, not counted).

## The certificate files

- **Allowed:** robots.txt of the hosting site explicitly allows the path of the files; its terms page holds only terms of business and says nothing on automated use (its linked contract documents were not opened; read 2026-12-13, an LLM's reading). 17 of 20 requests used, no refusal.
- **All 3 name the certifier, a number and an end date,** for the standards on quality, environment and work safety.
- **The holder is a sister company abroad.** An annex names the company on the map and its 4 sites. By the strict rule (holder and site both match) 0 of 3 count; by the annex 3 of 3 cover it.

## Input for CERT-716 (23 providers)

Own claim 5, listed by a certifier 3, both 0, neither 15. One of the 3 listed has no certificate for quality management, only for environment and work safety: for quality alone it is 7 of 23, exactly what a column needs.

Private, in `.agent-runs/717/live/certs/`: `results.md` (names, quotes, URLs), `cert716-input.csv`, `source-terms.md`, the files, the store copy and logs.
