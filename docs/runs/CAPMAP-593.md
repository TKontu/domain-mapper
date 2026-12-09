# CAPMAP-593: capability-map browser check

Round 593/A2, base fd6aa87f89da1ddec2c6bcff70ff60ed8e9494db. Closes the CAPMAP-582 residual
"collapse toggle unseen in a browser". Run 2026-12-09T14:28Z (UTC).

## Setup (cost 0 USD, no LLM, no private scope or store)

- Fixture: synthetic store for the `scopes/_example` landscape (translation agencies, countries
  XA/XB/XC), written by a throwaway script under `.agent-runs/593/a2/` (untracked): 5 providers,
  verified `items.jsonl`, hand-written `taxonomy.json` (4 services, 3 sectors, families
  "Language services", "Media", "Regulated"; "Public sector" falls into `Other`), `export.jsonl`
  (one fact, one register criterion), sqlite `entity` + `entity_identifier` tables.
- Render through the production path:
  `uv run landscape capability-map --items F/items.jsonl --taxonomy F/taxonomy.json
  --export F/export.jsonl --entity-names-db F/store.sqlite --out F/out`
- Browser: `uv tool run --with playwright==1.56.0 python check.py <page> <shotdir>` (throwaway env;
  no pyproject change), headless Chromium **141.0.7390.37**
  (`~/.cache/ms-playwright/chromium_headless_shell-1194`). 18 screenshots under
  `.agent-runs/593/a2/` (untracked).

## Checks

| Check | Result |
| --- | --- |
| (a) each of 4 family headers (2 services, 2 sectors incl. `Other`): click hides member header and body cells, shows count header and body cells, family colspan 1, group colspan == visible columns under the group | pass (4/4) |
| (a) second click restores the exact prior state | pass (4/4) |
| (a) all families collapsed at once: group colspans match visible columns | pass |
| (a) table widths: every body row's visible span == header row 1 span in every state | pass |
| (b) service filter, 4 values: visible rows == rows whose `data-service` holds the value; `all` restores 5/5 | pass |
| (b) sector filter, 3 values; `all` restores | pass |
| (b) country filter, 3 values; `all` restores | pass |
| (b) accredited filter, yes/no; `all` restores | pass |
| (c) JS console errors / page errors | 0 |

## Defects

None found; no code change.
