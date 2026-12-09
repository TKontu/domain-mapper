# REGIONS-582: SE and UK business registers, estimate first (Op r582 capability map step 5)

Round 582 / A1, item REGIONS-EST. Base 4006ba25843740e71462921141cc17d01dc00f10. Docs only: no
adapter code, no bulk download, no API key requested, no LLM call. Spend: 0 USD. Public docs pages
read on 2026-12-09 (one GET each). No entity names or private scope data here; fill figures are
estimates, not measurements.

## Baseline: what the FI path fills today

`adapters/ytj_api.py` (YTJ v3, one GET per business id, no auth) feeds
`landscape attributes-from-register` through `BusinessRecord`. Measured in
[PRH-567](PRH-567.md) on 11 FI entities with a checkable id: founded 10/11, register status 10/11,
employees band 0/11 and owner 0/11 (not published). [FILL2-577](FILL2-577.md) added
`business_line` (main line code + description) and `sites` (distinct address cities); no live
fill was run for those. Revenue is not in YTJ. Match is by `entity_identifier` (a high/medium
register id in the same country) first, then by name.

Target attributes: founded, status, business_line, sites, size, revenue.

## UK: Companies House

### Access routes

1. **Public Data REST API**, `GET https://api.company-information.service.gov.uk/company/{number}`
   (company profile), plus `/registered-office-address` and `/filing-history`.
2. **Free Company Data Product** (monthly CSV snapshot of live companies), plus the separate
   accounts bulk products (iXBRL, daily and monthly) on the same download site.

### Terms, auth, limits, cost

- Auth: "The Companies House API requires authentication credentials, in the form of an API key,
  to be sent with each request. To obtain an API key, go to Your applications and register the
  application with the Companies House Developer Hub" —
  https://developer-specs.company-information.service.gov.uk/guides/authorisation. HTTP Basic,
  key as user name. A key is free but needs a Developer Hub account: an operator step, and the
  key goes in `.env` only.
- Rate limit: "You can make up to 600 requests within a five-minute period. If you exceed this
  limit, you will receive a 429 Too Many Requests HTTP status code" and "We reserve the right to
  ban without notice applications that regularly exceed or attempt to bypass the rate limits." —
  https://developer-specs.company-information.service.gov.uk/guides/rateLimiting. That is 2 req/s;
  our 2 s pacing in `ytj_api` is well inside it.
- Bulk: "The Free Company Data Product is a downloadable data snapshot containing basic company
  data of live companies on the register. ... This snapshot is provided free of charge and will
  not be supported." and "The latest snapshot will be updated within 5 working days of the
  previous month end." — https://download.companieshouse.gov.uk/en_output.html (snapshot of
  2026-12-08: one 470 MB ZIP or 7 parts). Live companies only, so dissolved status is missing.
- Licence: Companies House data is published as Crown copyright under the Open Government Licence
  (the API pages end "© Crown copyright"). The OGL text was not re-read in this lane; confirm the
  attribution line before the first fill (residual).
- Cost: 0 USD. No LLM needed: all fields are structured.

### Field mapping

| Attribute | Source field | Notes |
| --- | --- | --- |
| founded | `date_of_creation` | ISO date; every company profile has it |
| status | `company_status` (+ `date_of_cessation`) | active, dissolved, liquidation, ... |
| business_line | `sic_codes` (up to 4, SIC 2007) | code only; label from the public SIC 2007 list |
| sites | `registered_office_address.locality` | one address; no branch/trading sites |
| size | `accounts.last_accounts.type` | filing category (micro, small, medium, full, group) as a band proxy, not employees |
| revenue | iXBRL accounts (`Turnover`/`Revenue` tag) | only in full or medium accounts; small and micro may omit the P&L |

Identifier: company number, 8 characters (digits, or a 2-letter prefix such as SC/NI + 6 digits).
Checkable: a profile GET returns 404 for a wrong number, and the profile name can be compared
with the entity name. The number is printed on UK company websites by law (Companies Act
disclosure), so the crawl can often supply it with high confidence.

### Expected fill (UK entities with a checkable company number)

| Attribute | Expected | Basis |
| --- | --- | --- |
| founded | ~95% | always in profile; FI analogue 10/11 lost only to a missing record |
| status | ~95% | always in profile |
| business_line | ~90% | SIC is a mandatory field on incorporation and confirmation statements; some dormant or old records lack it |
| sites | ~95% as 1 city; 0% for multi-site | registered office only |
| size | ~80% as filing band | new companies have no accounts yet; band is a proxy |
| revenue | ~30-50% | only entities filing full/medium accounts; the population is service providers, many file small accounts. Needs an iXBRL parser (separate lane) |

UK entities found only by name (no number): name search (`/search/companies`) works, but name
match stays the fallback and needs the existing ambiguity rules.

## SE: Bolagsverket and SCB

### Access routes

1. **SCB allmänna företagsregistret API** (free since 26 June 2025): REST/JSON, company (juridisk
   enhet) and workplace (arbetsställe) records.
2. **Bolagsverket open data / high-value datasets API** (EU HVD company data, gateway
   `https://gw.api.bolagsverket.se/`): basic company data per organisation number.

### Terms, auth, limits, cost

- SCB, free: "I API:et för SCB:s allmänna företagsregister kan du utan kostnad söka och hämta hem
  information om företag och arbetsställen i Sverige." and the June 2025 change "innebär att SCB
  inte längre ska ta ut avgifter för uppgifter ur företagsregistret" —
  https://www.scb.se/vara-tjanster/bestall-data-och-statistik/foretagsregistret/avgiftsfria-uppgifter-i-foretagsregistret/
- SCB, auth and terms: "Auktorisation sker via API-nyckel som erhålls från SCB. Den erhållna
  API-nyckeln är kopplad till dig som specifik användare ... och får inte delas med någon annan."
  Access needs registering in SCB's Registreringsportalen and accepting its user terms
  ("godkänna användarvillkoren"); "SCB:s API tillhandahålls i befintligt skick." (same URL). The
  user terms themselves sit behind the registration portal and were not read (residual).
- SCB, limits: "Maximalt 5 000 rader kan hämtas hem vid varje anrop, möjlighet till paginering
  finns. API:et tillåter användning för varje API-nyckel att göra maximalt 5 anrop per sekund."
  (same URL).
- SCB, content: "Vilken näringsgren (SNI-kod) ett företag har. Adressen till ett arbetsställe.
  Hur många anställda ett företag har (anges i storleksklasser)." (same URL). The full variable
  list is in the linked PDFs (Postbeskrivningar, Variabelbeskrivning), not read here.
- Bolagsverket: `bolagsverket.se` did not answer from this host (timeouts on three tries);
  `gw.api.bolagsverket.se` answers "Welcome to APIM service" and `portal.api.bolagsverket.se`
  returns 403. Terms, auth model and limits are **not verified** in this lane. Recollection only,
  to be checked: free under the EU high-value datasets regulation, OAuth2 client credentials after
  registration. Do not build on it until quoted.
- Cost: 0 USD for both; no LLM.

### Field mapping

| Attribute | SCB API | Bolagsverket HVD | Notes |
| --- | --- | --- | --- |
| founded | registration / start dates (variable list unread) | registration date | Bolagsverket is the authority for limited companies |
| status | active/deregistered flags (unread) | status / deregistration | |
| business_line | SNI 2007 code(s) | business description text | SNI = NACE-compatible |
| sites | workplace (arbetsställe) addresses | registered address | SCB gives real multi-site cities, better than YTJ |
| size | employee size class (storleksklass) | none | fills the band FI cannot |
| revenue | turnover size class possibly in variable list (unverified) | annual reports (iXBRL digital filing, partial) | treat as 0 until confirmed |

Identifier: organisationsnummer, 10 digits (NNNNNN-NNNN), with a Luhn check digit on the last
digit, so a wrong number is caught offline before any call. Commonly printed on Swedish company
sites and invoices.

### Expected fill (SE entities with a checkable org number)

| Attribute | Expected | Basis |
| --- | --- | --- |
| founded | ~90% | both sources carry a date; variable name unconfirmed |
| status | ~90% | same |
| business_line | ~95% | SNI is assigned to every registered company by SCB |
| sites | ~90% (multi-site) | arbetsställe records cover every workplace; annual survey of multi-site firms |
| size | ~90% as band | SCB size class on every employer record |
| revenue | 0% now, ~50% later | not confirmed in SCB; Bolagsverket annual reports need a parser |

## Ranking and smallest first lane

1. **UK Companies House API** (rank 1): terms, auth, limits and fields all quoted; API shape is
   the same as YTJ (one GET per id); founded, status, business_line and a 1-city site at ~90%+;
   identifier often on the entity's own site. Cost 0 USD. Blocker: operator must create a free
   Developer Hub key and put it in `.env`.
2. **SE SCB företagsregister API** (rank 2): best coverage of size and sites of all three
   registers (incl. FI), but the user terms sit behind registration and founded/status variable
   names are unread; also needs an operator-held key.
3. **SE Bolagsverket HVD API** (rank 3): likely authoritative for founded/status, but nothing
   quoted this lane (site unreachable); re-estimate when reachable.
4. UK bulk snapshot and iXBRL accounts: only if a scope has hundreds of UK entities (bulk) or the
   revenue column is wanted (iXBRL parser).

**Smallest first lane (UK-01):** `adapters/ch_api.py`, a `ytj_api` twin: `lookup(company_number)`
→ `BusinessRecord` with founded, status, business_line (SIC codes), sites (registered office
locality); key read from `CH_API_KEY` in the environment, Basic auth, 2 s pacing, receipt per id
(URL, UTC, sha256), offline-tested on a synthetic profile JSON, and a dry run that lists
`would_fetch` without a key. Live fill only after the operator supplies the key; 0 USD.

## Residuals

- Bolagsverket pages unreachable from this host: no quotes for its terms, auth or limits.
- SCB user terms (behind registration) and the variable PDFs not read: founded/status/revenue
  fields for SE are unconfirmed.
- OGL attribution wording for Companies House not re-read.
- All fill percentages are estimates; no live call was made and no entity counted.
