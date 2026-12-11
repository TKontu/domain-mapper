# UK01-INCID-663: skip incidental mentions in presence extraction

Round 663/A1, item UK-01 (todo.md REGIONS-EST). Follows [UK01-DIAG-661](UK01-DIAG-661.md):
all 3 GB presences there came from incidental page text (privacy-policy data-transfer
boilerplate, a UK sample-shipping address, a UK certification-scheme mention).

## Change

- `core/presence_extract.py`: a term match does not count when its sentence (split on `. ! ?`
  or newline, bounded to 300 chars around the match) contains a marker from the module
  constant `INCIDENTAL_MARKERS` (case-insensitive, word boundary): privacy, personal data,
  data protection, GDPR, cookie(s), transfer(s/red) of data, adequacy, regulation(s),
  regulatory, certified, certification, accredited, accreditation, scheme, shipping, delivery,
  delivered, deliveries, courier. A later non-incidental match in the same or a later chunk
  still counts; the first non-incidental chunk is cited.
- `extract_presence(..., skip_incidental=True, stats=None)`: `skip_incidental=False` restores
  the old behavior; `stats["incidental_skipped"]` counts skipped matches.
- `landscape presence-extract` keeps the default and prints
  `extracted K incidental_skipped N` (both the run and `--dry-run` paths).

## Evidence

Offline tests only (`tests/test_presence_incidental.py`): the privacy-transfer,
shipping-address and certification-scheme sentences give no match; "offices in the United
Kingdom" matches; an incidental chunk followed by a plain chunk cites the plain chunk;
the opt-out restores the old citation; the CLI line shows `incidental_skipped`.

GB presences before/after on a store copy: not run (no local store copy in this checkout).

## Next

entity-names --apply, then presence-extract, then ch_live on the primary store.
