# Optional round supervisor

`scripts/round_supervisor.py` runs the loop unattended: one fresh Claude Code session per round,
started and watched inside the Herdr terminal multiplexer. It is an add-on. The protocol, the phase
procedures and `scripts/round.py` never depend on it; delete the script and the loop still runs by
hand. The supervisor itself is a plain process with no LLM; the only model is the per-round
orchestrator it starts.

Requirements: a POSIX system, Python 3.11+, `herdr`, `claude` and an authenticated `gh`, with the
project bootstrapped (`.agent/config.toml` present, `.agent-runs/` ignored). Commands run from a
Herdr pane (`HERDR_ENV=1`) in the project root.

## How a round turns over

1. The supervisor opens tab `round-planner-<repo>`, starts `claude --session-id <new uuid>` as Herdr
   agent `round-planner-<repo>`, and submits the round prompt: takeoff, then one full round.
2. The orchestrator's last action is `round_supervisor.py complete --outcome continue`. It refuses
   unless `HANDOFF.md` was written this round and passes `python3 scripts/round.py check-handoff`.
   Herdr's `idle` is never taken as completion, because an orchestrator waiting on CI is idle too.
3. The supervisor sends `/exit`, closes only the tab it created, waits `gap_s`, and starts the next
   round. A new process replaces `/clear`, so the fresh context holds by construction.

## Live work

Long work runs as Herdr lanes in their own `live-<repo>-<lane>` tabs, opened in the supervisor's
workspace. Lanes never create Herdr workspaces. The supervisor never touches them.
The round carries such a lane in `HANDOFF.md` instead of waiting, and the next takeoff finds it
there and in `.agent-runs/`. Anything long must be a Herdr lane, because the orchestrator's own
subagents and background commands end with its session.

`scripts/lanes.py` gives lanes a lifecycle the round prompt follows. It needs no LLM, and the
supervisor only reads its records for the dashboard.

```sh
L=scripts/lanes.py
python3 $L start sweep --cwd ../proj-lanes/sweep --cmd run_sweep.sh   # or --agent claude|codex
python3 $L status            # running, done, recorded, blocked, dead (with its resume command), unknown
python3 $L recorded sweep --note "round 12, PR #40"
python3 $L cleanup           # dry run; --go acts
```

- `start` opens the tab in `$HERDR_WORKSPACE_ID` and refuses a name already in Herdr or a lane
  that is still running. A `--cmd` lane runs under a wrapper that writes `runner.pid`,
  `runner.log` and `runner.rc` (exit code and time) under `.agent-runs/lanes/<lane>/`, next to the
  `lane.json` record. Outside Herdr a `--cmd` lane is detached with `setsid -f nohup`.
- `status` never reads Herdr's `idle` as finished: an idle agent lane stays `running` until its
  result and PR are checked and it is marked `recorded`. A recycled pid reads as gone.
- `cleanup --go` runs after `/merge-round` and before `/handoff`. It closes a lane tab only when
  every pane in it is settled, the lane is not carried in `HANDOFF.md`, its record (if any) is
  `done` or `recorded`, and its worktree is finished or gone. A tab carried by name protects its
  worktree as well. It then removes, with plain `git worktree remove`, each lane worktree (a
  sibling `<repo>-...` path or a recorded lane cwd) whose newest PR is merged or closed and none is
  open. It holds and reports anything carried, dirty, unpushed, busy, without a PR or still live.
  Protected tabs (planner, loop, supervisor, manager, review server) and other repos' tabs are
  never closed. A tab outside the lane paths is closed only when it is a finished recorded lane's
  tab whose pane reports a parent dir: it is attributed to the record's lane worktree. Any tab that
  cannot be attributed is never closed. The round carries every held lane with its reason.

### Local LLM runs

Every run that holds an `llm=<model-id>` lease, in a lane, a private script or by hand, starts
through `scripts/llm_run.py`. It takes the arguments of `gq run` and stands in for it:

```sh
python3 scripts/llm_run.py -c llm=<model-id> -e 40m -n "<what>" -- bash run_sweep.sh
```

- When the command ends (success, failure, SIGINT, SIGTERM), it unloads each `llm=` model of the
  lease before gq releases it, and returns the command's exit code (128 + N after signal N).
- With a plain model name the model server chooses the card, and the gateway unloads only the exact id
  (`c0.<model-id>`). The script finds that id in the broker's state. A model that has already left
  needs no unload, and the run says so.
- It leaves the model loaded, and says so, when another lease holds the same model (its last holder
  unloads), when the broker does not answer or cannot tell the card, when a plain name is loaded on
  both cards, or when the lease is gone. A failed unload prints `NOT unloaded` with the manual step;
  a run is not done until that step is.
- The gateway address and key come from the environment or the `.env` of this or the main checkout.
- **No idle lease:** when the model server is down, or the run is only waiting (for another service,
  a decision, a retry much later), stop the run so that its lease is released, and start it again
  under a new lease when it can work. Calls that failed in an outage are not answers: the resumed run
  asks them again. With the server down the unload can print `NOT unloaded`: once it is back, check
  whether the model is loaded and do the manual step.
- When the broker does not answer at the end, the run asks again for about 2 minutes, then prints
  `NOT released` with the manual command. After that line, or a SIGKILL (which leaves a running
  command and its lease going; stop with SIGTERM), check `gq status`; if your own lease is still
  there and no `llm_run.py` or `gq run` process of that run is left, run
  `gq release <id>`. Never release the lease of a run that is still working.
- SIGKILL cannot be caught. After a killed run, check `gq status`; when no lease holds the model:

```sh
python3 scripts/llm_run.py --unload <model-id>   # your own model, best its exact id; never empty
```

Never call the gateway's unload address yourself: **without a model id it unloads the models of
every project on the box**, and an unset shell variable is enough for that. The helper refuses an
empty or malformed id and a model that someone holds a lease on.

## The no-endless-wait bound

| Trigger | Default | Response |
|---|---|---|
| Transcript silent (subagents included) | 45 min | Nudge |
| No change in default branch, PR heads or round ledgers | 3 h | Nudge |
| Approval dialog unanswered | 30 min | Notify, refuse with Esc, tell the agent. Never approves |
| Usage limit on screen (Claude Code's notice; agy's quota notice, 429 text or chooser) | until 5 min after the reset time in the notice; without a readable time, however long (agy: 6 h after the notice was said, also when the time is more than 8 days away) | Wait, no nudge or recycle, also in the 5 min after a transcript write unless Herdr reports the session as working; one issue note + notify per episode, repeated at most every 6 h. After the reset: close an open dialog (agy: its quota chooser) with Esc, send one prompt to continue (not a nudge), and count silence, progress and the round cap from its delivery. A refused prompt is tried again after 10 min and restarts no timer; if the notice is then gone, no nudge or recycle for 45 min after the last attempt. An agy notice that still stands 6 h after its reset holds the round no longer |
| Rate-limit error as last item, no reset time | 30 min of silence | Then treated as any silent session |
| 3 nudges with no outward progress | | Recycle: new session; takeoff rebuilds from Git |
| 3 nudges in a row that Herdr could not deliver | | Recycle, named as such; an undelivered nudge spends no nudge |
| Round older than | 12 h | Recycle |
| 2 consecutive recycles | | HALT and notify. A recycled round that waited on a usage limit and did not move the default branch is not counted as one |
| Default branch unchanged over 3 rounds | 5 min → 30 min → 2 h | Back off before the next round; one `watchdog` dashboard note "main unchanged across N rounds; backing off M min". Never halts |

A stall is never a reason to halt. The backoff wait is interruptible by `stop` (halts) and
`stop-after-round` or a deadline (halts at the end of the wait); a round that advances the
default branch resets it. The wait is `backoff_schedule_s` in `Config`, indexed by the number of
consecutive stalled rounds past `max_no_advance`; its last entry holds for every further stall.

Only outward progress refunds nudges, so a session that merely keeps its transcript busy cannot
extend a round forever. `run --set KEY=SECONDS` shortens any timer for a trial.

## Configuration

The supervisor reads `.agent/config.toml`: `[project] default_branch` (default `main`) and an
optional `[supervisor] permission_mode` (default `auto`). Unattended sessions cannot answer
approval dialogs, so the mode must let a round run; the watchdog refuses any dialog left open.
Merges still follow `[policy] merge_authority`: when it is not the planner's, approved PRs are
parked in `HANDOFF.md` and on the dashboard as owed to the operator. `--claude-arg` adds flags to
every session.

Herdr agent names are global across projects, so every name the supervisor uses carries the repo
slug: `[supervisor] name` if set, else the checkout's directory name (lowercased, non-alphanumerics
as `-`). Several repos can then run loops side by side. Two checkouts with the same directory name
need distinct `[supervisor] name` values; `run --dry-run` and `status` print the names, and the
supervisor refuses to adopt a planner agent whose working directory is another checkout. Tabs are
created with `--workspace "$HERDR_WORKSPACE_ID"` (the supervisor's own workspace), never the
focused one, and `run` refuses without that variable. `ROUND_SUPERVISOR_ROOT` points the supervisor at another checkout.

## Models

A CLI started without a model takes the user's own default, whatever it is that day. The loop
therefore names a model at every launch, from one table in `.agent/config.toml`
(`[supervisor.models.<harness>]`):

| Role | Used for |
|---|---|
| `planner` | the round's orchestrator, every round including diagnosing ones |
| `increment` | executor lanes, fixes, reviews |
| `watch` | CI polling, lookups, small chores |
| `consult` | one deliberate question when the loop is badly stuck or a critical question is open; never a round, a lane, a review or anything scheduled |

- **At launch.** `round_supervisor.py run` and `lanes.py start` refuse a harness, role or model the
  table does not list; without a table they refuse an unnamed model. A launcher script that starts
  an agent without a listed model is refused too. `scripts/loop_models.py run <harness> --role <role>
  -- <flags>` starts a headless CLI pinned to the role.
- **Inside Claude sessions.** `lanes.py --agent claude` and `loop_models.py run claude` pass
  `availableModels` and a denial of the `fable-consult` agent through `--settings`, so a lane and its
  subagents cannot select the consult model. The planner can start `fable-consult`, and nothing else
  on that model: it is denied as an Agent parameter. A hand-written `claude -p --model X`
  does not get this; the tracked settings below still apply to it.
- **Tracked `.claude/settings.json`.** Set `model` to the planner's model and deny
  `Agent(model:fable)` and `Agent(model:claude-fable*)`. This covers the manager's session and every
  lane worktree. The `fable-consult` agent pins its own model, so it stays available to the manager and the planner.
- **After each round.** The supervisor reads the transcripts of the planner, its subagents and the
  lane worktrees since the last check and posts one `issue` naming any model outside the table (the
  planner's own `fable-consult` calls are not reported).
  `scripts/loop_models.py audit --hours 24` does the same by hand for lanes.

Limits: codex, agy and opencode have no allow-list here, so a session of theirs could still switch
model; the audit reads Claude and Codex transcripts only, and of a planner only a Claude one. It
covers lanes whose worktree was already removed if a poll (every `fingerprint_s`) saw them. The launcher check reads the commands it
can recognise: flags in a shell variable, or a program that starts an agent itself, pass it and are
seen only by the audit. A running
supervisor keeps its old settings until it is restarted.

## Operating it

State lives in `.agent-runs/supervisor/` (`supervisor.log`, `news.jsonl`, `current.json`,
`complete.json`, `HALT`).

```sh
S=scripts/round_supervisor.py
python3 $S run --dry-run          # policy and preconditions; starts nothing
python3 $S up --for 8h            # tab round-loop-<repo>: supervisor on top, dashboard below
python3 $S status
python3 $S stop-after-round       # the normal stop
python3 $S stop-in 2h
python3 $S stop                   # halt at the next poll; the orchestrator keeps its tab
python3 $S clear-halt             # also clears stop flags and any deadline
```

The dashboard shows state, time limit, lanes, items owed by the operator and a scrollable news feed
(`j`/`k`); `s` toggles stop-after-round and `q` closes only the view. The orchestrator fills the feed
with `note` (at most 140 characters). A restarted supervisor adopts the open round rather than
starting another. `run` refuses if another Claude session is working in the checkout
(`--allow-other` overrides), if `HALT` exists, or if another supervisor holds the lock.

To watch the loop from a separate session, use the [loop-manager](commands/loop-manager.md) helper.

## First run

Check each step before the next: `--dry-run` finds the transcript directory and a working
fingerprint; one `up` round reaches `complete` only after a valid handoff; turnover closes only the
planner tab and leaves a dummy `live-<repo>-*` lane alone; the next round's takeoff lists that lane
and `lanes.py status` reports it; `lanes.py cleanup` holds it while carried and releases it once
finished; a
killed and restarted supervisor adopts the round; then two real rounds and `stop-after-round`.
A stop leaves `HALT`; run `clear-halt` before the next `up`.
