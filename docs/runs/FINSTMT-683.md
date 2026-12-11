# FINSTMT-683: register financial data (revenue, size), premise check (round 683 / A1)

Base 6829475. Spend: 0 USD (no LLM). Aggregates only (D-003). Outcome: **stopped at the premise
check**. The source exists and allows automated access, but none of our entities is covered, so no
adapter was built.

## Source (checked 2026-12-11)

- PRH open data, "Digital financial statement information" API (OpenAPI spec `opendata-xbrl-api/v3`,
  spec version 2.0). It sits next to the YTJ v3 basic-register API that `adapters/ytj_api.py` already uses.
- Terms: CC BY 4.0 (in the spec's `info.license` and on the service's About page). Free of charge,
  and credit to the source is required. The About page names no rate limit; the spec documents HTTP 429.
- Endpoints:
  - `/financials?businessId=` lists the financial periods for one id (JSON: `businessId`,
    `financialDate`, `registrationDate`).
  - `/financial?businessId=&financialDate=` returns the statement as iXBRL/XBRL `text/xml`, with
    profit and loss account and balance sheet facts. The SBR taxonomy is needed to read them.
  - `/all_financials` and `/all_financial_statements` list filings by period end date or by
    registration date (from 1 July 2023).
- Fields: revenue (net sales) and the balance-sheet total can be read from the XBRL when the filing
  has them. Personnel count and ownership are not part of the API's described content.
- Coverage: only statements filed as iXBRL. The About page says these are "about 5 per cent of all
  financial statements". Other statements are sold, not open data, so they are out of scope.

## Coverage probe (live, read-only)

- Ids: all distinct business ids in a read-only open of the newest M1 store
  (`.agent-runs/646/a1/m1.sqlite`, not modified): 13.
- `/financials` was called once per id, one request at a time, with a delay of at least 0.7 s.
- **Result: 0 of 13 ids have any digital financial period.**
- Control: `/all_financial_statements` returns filings for sample registration windows in 2024, 2025
  and 2026 (225, 367 and 219 results). The API is live; the zero is real coverage.

## Decision

No adapter, no `register_field` values and no store-copy run. Fill would be 0 before and 0 after.
Revenue and size stay empty in the facts columns.

## Residuals

- Re-probe if the entity set grows, or as iXBRL filing spreads.
  `/all_financial_statements` makes a cheap periodic check possible.
- Personnel and ownership: no open, automated register source was found.
