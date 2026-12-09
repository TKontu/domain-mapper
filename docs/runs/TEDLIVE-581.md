# TEDLIVE-581 — first live TED v3 tender-award run (r581/A5)

Closes the FILL5-578 residual: confirm TED Search API v3 field and query names used by
`adapters/ted_api.py` / `landscape tender-awards`. Public anonymous API, open reuse under
Commission Decision 2011/833/EU. No API key, no LLM calls.

## Command

```
uv run landscape tender-awards --cpv 79530000 --country FI --since 2025-12-01 --limit 20 --out /tmp/ted581.jsonl
```

- Run 1: 2026-12-09T02:56:51Z, base d6e7997 — 13 awards, 1 HTTP request (short page, no paging).
- Run 2 (after fix): 2026-12-09T02:57:13Z — 13 awards, 1 HTTP request.
- Total HTTP requests: 2 (budget <= 10).

## Query and field names

Query `form-type IN (result) AND classification-cpv IN (79530000) AND winner-country IN (FIN)
AND publication-date>=20251201` with `paginationMode: PAGE_NUMBER` was accepted (HTTP 2xx).
Populated in 13/13 awards: notice_id (`publication-number`), title (`notice-title`), buyer
(`buyer-name`), supplier (`winner-name`), country (`buyer-country`), classification codes
(`classification-cpv`), award_date (`publication-date`), value (`total-value`), currency
(`total-value-cur`), source_url. Empty: none.

## Fix

TED repeats `classification-cpv` once per lot (13/13 rows had duplicates, e.g. 6× 79530000).
`_award` now de-duplicates codes preserving order; failing-first test
`test_repeated_per_lot_cpv_codes_are_deduplicated`. Fixture unchanged (no other mismatch).

## Sample rows (public notice data)

| Notice | Buyer | Winner | Value |
| --- | --- | --- | --- |
| 870335-2025 | Kansaneläkelaitos | Lingsoft Language Services Oy | 606000 EUR |
| 1329-2026 | Tampereen kaupunki | Mäntsi Productions Oy | 475000 EUR |
| 67864-2026 | Valtiontalouden tarkastusvirasto | Lingsoft Language Services Oy | 180000 EUR |
| 182199-2026 | Translation Centre for the Bodies of the European Union | ARTE.DOC LTD | 3500000 EUR |

Raw responses were not committed. No entity matching was done.
