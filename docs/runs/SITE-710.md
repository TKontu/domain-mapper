# SITE-710: `site-purge` puts back entity names taken from an excluded domain (round 710 / A2)

Base 32ef6de. Aggregates only (D-003), 0 USD, no model call, no site opened.
**Result, on a copy of a real store: `entity-names --apply` renamed 13 entities, 2 of them from pages of two domains that a private pack copy
then excluded. After `site-purge` both still had that name with the base code; with this change both have their old name, and the other 11 kept theirs.**

## Names

- Before: the purge deleted the `entity_name_origin` row of an excluded page and left the name. With the row went the only record of the old name.
- Now the old name of that row is put back if its new name is the current one, and the row still goes. The old name is a page title, so `entity-names`
  derives a name again from the pages that are left (shown by a test; the two real entities have no other page and were flagged).
- A chain of renames is walked back until a name that is not from an excluded page. A row that stays, but has a taken name as its old name, gets the one before it.
- A name changed since, by hand or from a page that stays, is left and counted. A merged entity gets its name back too.
- Snapshot no longer stored: treated as excluded if the entity has excluded pages, as `site-purge` does for chunks; otherwise the name stays and the entity is listed.
- The list shows this under `names` as ids and counts. Without such names there is no such key: same list and result as before.
  So a list of the previous version still holds for those stores, and is refused ("differs from the list") for a store with such names.

| Copies of the real store, two excluded domains (166 snapshots) | After `entity-names` | Purged, base | Purged, now |
| --- | ---: | ---: | ---: |
| Entities with a name taken from an excluded page | 2 | 2 | 0 |
| Origin rows with such a name | 2 | 0 | 0 |

**Copies of the name.** A search of every text column for the two names found, after the purge, only discovery candidates, the put-back titles, domains, and
register data (one legal name, two check results). None is written from `entity.name`. Not covered: a rationale that a model wrote from pages that stay, after the
rename, can repeat the name, and so can exported files such as cell flags.

## What other commands still sent from excluded pages (fake models, same two domains)

| Command | Base: inputs, with excluded text | Now |
| --- | ---: | --- |
| `capability-taxonomy`: first call; `--extend`; `--fill-gaps` | 1, 1; 30, 8; 50, 5 | refused, 0 calls |
| `capability-judge` (stopped after 5 calls by the fake answers) | 5, 3 | refused, 0 calls |
| `phrase_recheck.py --embed`: whole entity; retrieved chunks | 5,762, 4,527; 938, 538 | 1,148, 0; 313, 0 |

- `capability-*` read the items file, not the store: 164 of 1,476 items were from the two domains. They now exit 2 and name `site-purge --file`, after which they run
  with no excluded item. Refused, not left out: label files name items by id. `--from-raw` (no call) is not checked. `capability-map` calls no model.
- `phrase_recheck.py` leaves the pages out in all its methods, not only `--embed`.

## `index` with several scopes

It now embeds only chunks of the given scope's entities and of pages without an entity; one stderr line counts the others. Refusing would block every store with two
scopes, and a warning would still send the text. No script calls `index`. Its vectors are read only by hybrid retrieval in `assess`, per entity: a scope that was not
indexed itself has keyword hits only, so run `index` once per pack. Constructed case (a third of the entities moved to a second scope): 3,371 of its chunks embedded before, 0 now.

## Limits

- A store purged by the previous version has lost the old names. None of the 38 stores with the table under `.agent-runs/` had an origin row.
- Register checks and identifiers found under the taken name stay; run `verify-claims` again after a name was put back.
- `capability-taxonomy --families`, and the label lists in other calls, send labels that a model may have worded from excluded items; `site-purge` does not reword labels.
  Proposed: rebuild the taxonomy when a label has lost all its items.
- A page without an entity is embedded with any pack. PostgreSQL, real models and the purge of an original store were not run.
