# CAPMAP-618: private re-render with the PR #1153 renderer (round 618 / A2)

Residual checked: r616 "pages.json titles overwritten by fallback labels on re-render" (fix PR #1153,
merge bec2b20 on origin/main). Base 7a5d6c0. Spend: 0 USD (offline, no LLM, no fetch, store copy
unchanged by cmp). Aggregates only (D-003).

## Inputs (private, not tracked)

As docs/runs/CAPMAP-615.md: FACTS-604 store copy and `export-after.jsonl`, r571/a7 items, r583/a2
taxonomy; output dir starts from a copy of scope-fa `review/m1` at 3c43c0b (after scope-fa#24).
Commands are the `capability-map` call of docs/runs/FACTS-604.md, run from a detached checkout of
origin/main (contains bec2b20) and, for contrast, from bec2b20^1 (renderer without #1153).

## Result

| Measure | Served (before) | Render, origin/main | Render, pre-#1153 |
| --- | --- | --- | --- |
| pages.json entries | 27 | 27 | 27 |
| Real title / fallback `entity <id>` | 27 / 0 | 27 / 0 | 27 / 0 |
| Entity pages (rubric) | 22 | 22 | 22 |
| fill.json | - | identical | identical |
| Files differing from served | - | 0 | 0 |

## Finding

PR #1153 changes only `landscape mosaic --review-root`. The CAPMAP-615 command path
(`capability-map` into a copy of the served root) does not run that code. It already keeps the served
titles when it starts from the served copy. CAPMAP-615's index with id-only titles (26 entries, no
`mosaic` key) came from a render dir that did not start from the served `pages.json`, not from the
fallback-label bug. With the packet's inputs the re-render matches the served `review/m1` byte for
byte, so there is nothing to publish. **No scope-fa PR was opened** because an empty diff cannot be
proposed.

## Residuals

- Showing #1153 on real data needs a `mosaic --review-root` re-render, which needs a scores export
  (`--scores`). The packet inputs do not include one. That is a planner decision (a new
  `scores-export` from the store copy, read-only).
