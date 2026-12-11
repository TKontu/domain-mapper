# UK01-FORM-662: skip non-UK legal forms before a Companies House name search

Round 662/A1, item UK-01 (REGIONS-EST). Base 2940fa9. Follows [UK01-DIAG-661](UK01-DIAG-661.md):
2 of 3 unmatched GB names were Finnish `Oy` companies whose GB presence came from incidental text.

## Change

- `ChApiRegister.named` returns `[]` with no request, and without adding to `would_fetch`, when the
  query ends in a clearly non-UK legal form: Oy, Oyj, Ab, Abp, AS, A/S, ASA, ApS, GmbH, AG, BV,
  B.V., NV, N.V., Sp. z o.o., S.r.l., S.p.A., OÜ (case-insensitive, final token after dropping
  trailing punctuation). Ambiguous forms (SA, SL, Ltd, Limited, LLP, PLC, Inc) are still searched.
- Skips are counted in `skipped_foreign`; `attributes-from-register` prints ` skipped_foreign N`
  for a `ch_api` source, after `would_fetch`/`requests`.

## Evidence

Offline tests only (fake transport asserting no call); no live run, no store write.
Expected effect on the r661 copy: the 2 `Oy` GB names are skipped, live requests 4 → 2.

## Next

Tighten GB presence extraction for boilerplate/incidental mentions, then `entity-names --apply`
and a live `ch_api` run on the primary store.
