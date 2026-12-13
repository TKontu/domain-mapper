# SITE-711: a taxonomy label that has lost all its items is not sent to a model (round 712 / A2)

Base 43056b9. Aggregates only (D-003). Offline, 0 USD, fake models, no crawl.
**Result: `--families`, `--extend` and `--fill-gaps` exit 2 before any call when a label that they would send has no item left. One case is only noted: a judged taxonomy whose ids `site-purge` already removed looks the same as one whose judge rejected every pair of a label.**

## Where labels of an existing taxonomy enter a prompt

| Place | Labels sent | Label whose items are all gone: before | Now |
| --- | --- | --- | --- |
| `capability-taxonomy --families` | all | sent; no items file was read | refused if `--items` is given, which a pack with excluded domains requires |
| `--extend` | all of the kind asked | sent | refused |
| `--fill-gaps` | those a provider has no item for | sent in every call | refused, also with `--dry-run` |
| `capability-judge`, `--rejudge-sectors` | only with one of their items | not sent: exit 2 for unknown ids, no pair without an id | unchanged |

The first `capability-taxonomy` call sends no labels; `--from-raw` and `capability-map` make no call. A kind for which `--extend` plans no call is not checked.

- Lost: the file names ids and none is in `--items`; or it names none, but its own counts show that ids were removed after it was written (files without a judge record only).
- The message has the count and the labels, and says to rebuild. `--families --items` also refuses items of an excluded domain.
- Empty in the file otherwise: sent as before, with a `note:` line that names the labels. Real taxonomies under `.agent-runs/` (copies and fixtures included): 70 files, 44 with labels without an item, among them the current judged one (1 of 52). `capability-judge` and `--fill-gaps` write such labels, so refusing them would stop `--fill-gaps` on the current file. None of the 70 is refused for its counts.

## Seen

Copies of a real judged taxonomy, a real unjudged one and 1,476 items; private script and logs in `.agent-runs/712/live/site/` (`seen.py`, `seen-base.log`, `seen-new.log`).

| One label has lost all its items | Before: exit, calls with it | Now |
| --- | ---: | ---: |
| ids still in the taxonomy: `--families --items`; `--extend`; `--fill-gaps` | 0, 1; 0, 3; 0, 50 | 2, 0 each |
| `--families` without `--items`: pack with excluded domains; pack without | 0, 1; 0, 1 | 2, 0; 0, 1 |
| ids removed from both files, unjudged taxonomy: `--families --items`; `--extend` | 0, 1; 0, 3 | 2, 0 each |
| ids removed from both files, judged taxonomy: `--families --items`; `--fill-gaps` | 0, 1; 0, 47 | 0, 1; 0, 47, with the note |

Documentation: `CrawlPolicy` and the `app/cli.py` docstring now say that `max_pages` bounds distinct pages, with at most twice as many page requests. README: `--scope` added to the stage examples, the other required options to `index` and `publish`, `--batch --all` to `assess`.

**Limits**
- The noted case is open. Proposed: `site-purge` records in the file which labels it emptied (`app/site_purge.py`, outside this assignment).
- A label with one item left is sent, whatever pages its wording came from. Without excluded domains and without `--items`, `--families` checks nothing.
- README still lists `init`, `review` and `run`, which do not exist. No real model was run.
