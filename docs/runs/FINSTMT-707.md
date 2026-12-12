# FINSTMT-707: digital financial statements, coverage re-check (round 707 / A3)

Base b80c341, checked 2026-12-12, 0 USD (no key, no model). Aggregates only (D-003).
Follows [FINSTMT-683](FINSTMT-683.md) (source, terms, endpoints).

## Result

**0 of 15 company ids have a digital financial statement** (683: 0 of 13). No revenue or employee
count can be read from this API for any current entity; no adapter is proposed.

## Premises

The API answers without a key; its description still says CC BY 4.0 (spec 2.0, same four endpoints).
It describes only business id, period end date and registration date, no fact names or personnel.

## Ids and calls

| Source of distinct non-empty ids of the API's country | Ids |
| --- | --- |
| entity_identifier, 704 after-store (read-only) | 14 |
| id file 2026-12-08 | 12 |
| id file 2026-12-12 (r697) | 2 |
| Union | 15 |

- 15 `/financials` calls, 1.1 s apart, generic user agent: all HTTP 200, `totalResults` 0, no 429.
- Control: `/all_financial_statements`, registration dates 2026-12-01 to 2026-12-10, returned
  355 filings, so the API is live and the zero is real coverage.

## Personnel and revenue in statements

Three statements of other companies from the control window (fetched to the private directory,
not stored in tracked files): 43 to 65 KB plain XBRL, identical shape: 6 fact types, one unit
(EUR). Two types are monetary (46 to 82 and 38 to 48 facts, split by a reporting-item dimension);
the rest are period dates, the id and one text item. No count-type fact in any of them.

- Employees: not a tagged fact in the 3 statements, nor in the API description. A sample, not proof.
- Revenue: facts use opaque codes; which one is net sales needs the filing taxonomy (not fetched).
  Not confirmed as tagged from these statements.

## Cheapest way to notice a change

Monthly, repeat the 15 `/financials` calls (about 20 s), or one weekly `/all_financial_statements`
window filtered against the id list. Re-run when the id set grows. Digital filings are about 5
percent of all statements.

## Other sources of the same facts, recorded in the repository (not probed)

- UK: accounts filing category (size proxy) and iXBRL accounts ([REGIONS-582](REGIONS-582.md)).
- Sweden: turnover and employee size class codes ([SE01-595](SE01-595.md), mapping unbuilt).
- The basic register API publishes no employees band ([PRH-567](PRH-567.md)).

## Residuals

Revenue tagging unconfirmed (moot at coverage 0). Private outputs: `.agent-runs/707/live/finstmt/`.
`scripts/leak_check.py` here had 1 private pack, 0 hits; planner reruns it.
