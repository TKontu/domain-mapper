# MATRIX-601: Matrix tab browser check

Round 601/A1, base 826118731a81bd44adbd96e0eba755022e2711dc. Closes the STYLE-597 residual
"matrix compose checked only by JS string asserts plus node parse (not run in a browser)".
Run 2026-12-09 (UTC). Same method as [CAPMAP-593](CAPMAP-593.md).

## Setup (cost 0 USD, no LLM, no network, no private scope or store)

- Fixture: the CAPMAP-593 synthetic `scopes/_example` store (translation agencies, countries
  XA/XB/XC; 5 providers), written by a throwaway script under `.agent-runs/601/a1/` (untracked).
- Render through the production CLI path that writes the served site (`pages/capability-matrix.html`):
  `uv run landscape capability-map --items F/items.jsonl --taxonomy F/taxonomy.json
  --export F/export.jsonl --entity-names-db F/store.sqlite --out F/out`
- Browser: `uv tool run --with playwright==1.56.0 python -I check.py
  F/out/pages/capability-matrix.html shots` (throwaway env, no pyproject change), headless
  Chromium **141.0.7390.37** (`~/.cache/ms-playwright/chromium_headless_shell-1194`). The page
  inlines its CSS/JS, so it loads from `file://`. Expected rows are computed independently in
  Python from each row's `data-*` attributes and compared with the rows the browser displays.
- Sort: the Matrix tab has no sort control (`#rs-sort` is on the cards page only); (e) checks
  the rendered row order (A to Z, casefold) instead.

## Checks (40/40 pass)

| Check | Result | Detail |
| --- | --- | --- |
| (a) search 'Agency 3' | pass | 1/5 |
| (a) search 'agency' | pass | 5/5 |
| (a) search 'zzz' | pass | 0/5 |
| (b) service=Certified translation | pass | 3/5 |
| (b) service=Interpreting | pass | 3/5 |
| (b) service=Localisation | pass | 3/5 |
| (b) service=Subtitling | pass | 3/5 |
| (b) service=all restores | pass | 5/5 |
| (b) sector=Legal | pass | 3/5 |
| (b) sector=Medical | pass | 3/5 |
| (b) sector=Public sector | pass | 2/5 |
| (b) sector=all restores | pass | 5/5 |
| (b) country=XA | pass | 1/5 |
| (b) country=XB | pass | 2/5 |
| (b) country=XC | pass | 2/5 |
| (b) country=all restores | pass | 5/5 |
| (b) accredited=yes | pass | 3/5 |
| (b) accredited=no | pass | 2/5 |
| (b) accredited=all restores | pass | 5/5 |
| (c) 'Agency 1' AND {'service': 'Certified translation'} | pass | visible ['Agency 1 (example)'] expected ['Agency 1 (example)'] |
| (c) order select-then-search {'service': 'Certified translation'} | pass | 1 |
| (d) clear after 'Agency 1' | pass | 5/5 |
| (c) 'agency' AND {'country': 'XA'} | pass | visible ['Agency 3 (example)'] expected ['Agency 3 (example)'] |
| (c) order select-then-search {'country': 'XA'} | pass | 1 |
| (d) clear after 'agency' | pass | 5/5 |
| (c) 'Agency 2' AND {'sector': 'Medical'} | pass | visible [] expected [] |
| (c) order select-then-search {'sector': 'Medical'} | pass | 0 |
| (d) clear after 'Agency 2' | pass | 5/5 |
| (c) 'Agency' AND {'accredited': 'yes', 'sector': 'Legal'} | pass | visible ['Agency 1 (example)'] expected ['Agency 1 (example)'] |
| (c) order select-then-search {'accredited': 'yes', 'sector': 'Legal'} | pass | 1 |
| (d) clear after 'Agency' | pass | 5/5 |
| (c) 'Agency 5' AND {'accredited': 'yes'} | pass | visible ['Agency 5 (example)'] expected ['Agency 5 (example)'] |
| (c) order select-then-search {'accredited': 'yes'} | pass | 1 |
| (d) clear after 'Agency 5' | pass | 5/5 |
| (e) row order A to Z (casefold) | pass | ['Agency 1 (example)', 'Agency 2 (example)', 'Agency 3 (example)', 'Agency 4 (ex |
| (f) offers cell opens drawer with quote + https URL | pass | drawer open |
| (f) Escape closes drawer | pass |  |
| (f) register cell shows register + source URL | pass | drawer open |
| (f) drawer from filtered row | pass |  |
| (g) console/page errors | pass | 0: [] |

## Defects

None found; no code change.

## Residuals

- Matrix has no user sort control; only the fixed A-to-Z row order is checked.
- Family collapse on the served Matrix page is not re-checked here (covered on the standalone map
  by CAPMAP-593; same `capToggle` code).
