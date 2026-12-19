#!/usr/bin/env python3
"""Run the plan/execute/review/merge/reconcile/handoff loop, one fresh Claude session per round.

Optional add-on: the core workflow never depends on it. Needs POSIX, Herdr, Claude Code and an
authenticated `gh`. See .agent/supervisor.md.

A plain process (no LLM) in its own Herdr pane. Each round gets a new ``claude`` process with a
supervisor-chosen session id, so "cleared" holds by construction. Completion is an explicit,
validated sentinel, never Herdr's ``idle``: an orchestrator waiting on CI is idle too.

Live lanes carry over untouched: they run in their own ``live-<repo>-<lane>`` Herdr tabs, and the
only tab this process ever closes is the one it created for the round's orchestrator.

Watchdog: transcript silence or no outward progress (main, PR heads, round manifests) earns a
nudge; only outward progress refunds nudges, so a heartbeat that merely keeps the transcript
growing cannot wait forever. Exhausted nudges recycle the session; repeated recycles halt.

    up [--for 8h] | watch | run [--dry-run] | status | stop-after-round | stop-in 8h | stop
    clear-halt | complete --outcome ... | note --kind ... --text ...
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import fcntl
import importlib.util
import json
import os
import re
import select
import shutil
import subprocess
import sys
import termios
import textwrap
import time
import tomllib
import tty
import uuid
import zoneinfo
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(os.environ.get("ROUND_SUPERVISOR_ROOT", Path(__file__).resolve().parents[1]))
STATE = ROOT / ".agent-runs" / "supervisor"  # .agent-runs/ is already gitignored by bootstrap


def project_config(root: Path = ROOT) -> dict[str, Any]:
    """`.agent/config.toml`, or {} when absent or unreadable (defaults apply)."""
    try:
        return tomllib.loads((root / ".agent" / "config.toml").read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def repo_names(root: Path, config: dict[str, Any]) -> dict[str, str]:
    """Herdr agent names are global across projects, so every name carries this repo's slug.

    The slug is `[supervisor] name` from .agent/config.toml, else the checkout's directory name.
    """
    raw = str(config.get("supervisor", {}).get("name") or root.name)
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-") or "repo"
    return {
        "slug": slug,
        "agent": f"round-planner-{slug}",
        "loop_tab": f"round-loop-{slug}",
        "lane_prefix": f"live-{slug}-",
    }


CONFIG = project_config()
NAMES = repo_names(ROOT, CONFIG)
AGENT = NAMES["agent"]
TAB_LABEL = NAMES["agent"]
LANE_PREFIX = NAMES["lane_prefix"]
BRANCH = CONFIG.get("project", {}).get("default_branch", "main")
SUPPORTED_AGENTS = ("claude", "agy")
_CONFIGURED_AGENT = str(CONFIG.get("supervisor", {}).get("agent") or "claude")
DEFAULT_AGENT_KIND = _CONFIGURED_AGENT if _CONFIGURED_AGENT in SUPPORTED_AGENTS else "claude"
# Unattended sessions cannot answer approval dialogs; `auto` lets the round run. Set
# [supervisor] permission_mode in .agent/config.toml to choose another mode.
PERMISSION_ARGS = (
    "--permission-mode", CONFIG.get("supervisor", {}).get("permission_mode", "auto"),
)  # fmt: skip
PROJECT_LOGS = Path.home() / ".claude" / "projects" / re.sub(r"[/.]", "-", str(ROOT))
AGY_LOGS = Path.home() / ".gemini" / "antigravity-cli" / "brain"


def _load_loop_models() -> Any:
    """scripts/loop_models.py, beside this file: the role/model table and its checks."""
    path = Path(__file__).resolve().with_name("loop_models.py")
    spec = importlib.util.spec_from_file_location("loop_models", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


loop_models = _load_loop_models()


def default_agent_args(agent_kind: str) -> tuple[str, ...]:
    if agent_kind == "agy":
        return ("--dangerously-skip-permissions",)
    return PERMISSION_ARGS


def agent_session_id(agent: dict[str, Any] | None) -> str:
    if not isinstance(agent, dict):
        return ""
    session = agent.get("agent_session")
    if isinstance(session, dict) and isinstance(session.get("value"), str):
        return session["value"]
    return ""


# A limited round is waited for without end, so the words alone never count: todo rows, diffs,
# sources and reports carry them too. `limit_on_screen` takes a line for Claude's own notice only by
# - shape: the line begins with the notice after a tool-result or bullet glyph, and the notice ends
#   there or goes on with a separator or its known next sentence, never with running text;
# - place: it is the last item of the transcript (no later message, tool call or prompt above the
#   input box or dialog) and not the first output line of a tool call.
# Undecidable from the text: a message that is exactly the notice (held until the next item), and a
# wording not listed here (not held: nudged and recycled as any silent session).
_LIMIT_END = r"\s*(?:$|[·∙]|\.\s*(?:$|Your limit|Run /|See Usage|Switch ))"
_LIMIT_REACHED = r"(?:usage|weekly|session|5-hour|opus|sonnet|fable) limit reached(?: again)?"
LIMIT_RE = re.compile(
    r"^\s{0,4}(?:[●⏺⎿✻]\s+(?:"
    r"You['’]ve (?:hit|reached) your (?:[\w'’-]+ ){0,4}limit"
    rf"|(?:Claude (?:AI |Code )?)?{_LIMIT_REACHED}"
    r"|(?:You['’]re |Your org(?:anization)? is )?out of (?:extra )?usage(?: credits)?"
    r"|(?:API Error\b.*\b)?rate.limited"
    rf"){_LIMIT_END}"
    # Claude's status line may stand without a glyph; its second half is as telling as one.
    rf"|{_LIMIT_REACHED}\s*[·∙]\s*(?:resets|set to continue)\b)",
    re.I,
)
LIMIT_KEPT_RE = re.compile(r"^\s{0,4}(?:[●⏺⎿✻]\s+)?Automatic continue cancelled\b")
LIMIT_OVER_RE = re.compile(r"^\s{0,4}(?:[●⏺⎿✻]\s+)?(?:Your )?usage limit (?:has )?reset\b", re.I)
# agy (Antigravity CLI) words its notice differently and draws no item glyphs, so the same two tests
# are put to paragraphs. `agy_limit_on_screen` takes a paragraph for agy's own notice only by
# - shape: it begins with one of the wordings below (its screen notice, its chooser and the texts of
#   its HTTP 429 answers), which ends there or goes on with a new sentence, never with running text;
# - place: it is the last paragraph of the transcript, or it stands below the input box, where agy
#   draws its quota chooser.
AGY_LIMIT_RE = re.compile(
    r"(?:⚠\W?\s*)?(?:Antigravity CLI\s+)?"
    r"(?:(?:transport error \(ResourceExhausted, HTTP 429\)|RESOURCE_EXHAUSTED \(code 429\)):\s+)?"
    r"(?:You['’]ve reached your (?:[\w'’-]+ ){0,4}quota limit"
    r"|(?:[\w-]+ ){0,2}quota (?:limit )?reached"
    r"|(?:[\w-]+ ){0,3}usage limit reached"
    r")(?:\s*$|\.(?:\s|$)|\s+\()",
    re.I,
)
ITEM_RE = re.compile(r"^(?:\s{0,4}[●⏺⎿]|❯\s+\S)")  # a message, tool call, tool result or prompt
TOOL_CALL_RE = re.compile(r"^\s{0,2}[●⏺]\s+(?:[A-Z]\w*|\S.* \(MCP\))\(")
BOX_RE = re.compile(r"^\s*[─▔━]{3}")  # top edge of the input box or of a dialog
OPTION_RE = re.compile(r"^\s*❯\s*\d+\.\s")  # the highlighted choice of an open dialog
# agy's chooser: its highlighted choice or its key line ("... enter Select  esc Close").
AGY_OPTION_RE = re.compile(r"^\s*(?:>\s+\S|Keyboard:.*\besc Close\b)")
# Surely transcript, never part of a dialog: a message or tool call at the left edge (the agent list
# in the footer is indented) or a tool result.
PAST_RE = re.compile(r"^(?:[●⏺]|\s{0,4}⎿)")
# A transient server error, not a used-up allowance: it never names a reset time.
RATE_LIMITED_RE = re.compile(r"^\s{0,4}[●⏺⎿✻]\s+(?:API Error\b.*\b)?rate.limited", re.I)
# `resets 2pm (UTC)`, `resets Dec 18, 2:30pm (Europe/Helsinki)`, `will reset at 2pm (UTC)`.
RESET_RE = re.compile(
    r"\bresets?\s+(?:at\s+)?(?:(?P<month>[A-Z][a-z]{2})[a-z]*\s+(?P<day>\d{1,2}),?\s+(?:at\s+)?)?"
    r"(?P<hour>1[0-2]|[1-9])(?::(?P<minute>[0-5]\d))?\s*(?P<half>[ap])m\s*\((?P<zone>[^)]+)\)",
    re.I,
)
# agy names no zone: `Resets in 162h32m13s` (a 429 answer), `Resets Dec 24 at 3:59 PM` (its notice).
AGY_RESET_IN_RE = re.compile(r"\bresets\s+in\s+((?:\d+(?:\.\d+)?[dhms])+)", re.I)
AGY_RESET_AT_RE = re.compile(
    r"\bresets\s+(?:(?P<month>[A-Z][a-z]{2})[a-z]*\s+(?P<day>\d{1,2}),?\s+)?(?:at\s+)?"
    r"(?P<hour>1[0-2]|[1-9])(?::(?P<minute>[0-5]\d))?\s*(?P<half>[ap])m\b"
    r"(?:\s*\((?P<zone>[^)]+)\))?",
    re.I,
)
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
DATE_PAST_DAYS = 14  # a notice read late still names the reset that has just passed
WRAP_SLACK = 8  # columns Claude may leave free at the right edge when it wraps a line
NOTICE_TAIL_BYTES = 1 << 20  # the notice is among a limited transcript's last few rows
SELF = Path(__file__).resolve()
LANES = SELF.with_name("lanes.py")

ROUND_PROMPT = """You are the orchestrator of supervised round {round}, in a fresh session.
Run /takeoff (.agent/commands/takeoff.md) for orientation, then (overriding its "stop") run exactly
one full round: /plan-round, /execute-task in isolated lanes, /review-round, fix simple findings or
dispatch fixers, /merge-round, /reconcile, /handoff. Keep the round ledger with
python3 scripts/round.py throughout. Decide routine choices as recommended; record significant
decisions in HANDOFF.md.
- Merge only within the merge authority in .agent/config.toml. If that authority is not yours,
  park approved PRs in HANDOFF.md as owed to the operator and open a dashboard item for them.
- Merge only with python3 scripts/merge_guard.py PR --head FULL_REVIEWED_SHA (raw gh pr merge is
  denied); it refuses what D-002 leaves to the operator, so park those as owed.
- Before planning new work, run python3 {lanes} status and take over every finished lane it or
  HANDOFF.md names: done (write-up owed), blocked or dead (check its result and its PR; an idle
  agent is not a finished lane). Record it if it is not recorded yet, then mark it with
  python3 {lanes} recorded <lane> --note "<round, PR>". Lanes still running stay carried.
- Live or long work runs only as Herdr lanes, started with
  python3 {lanes} start <lane> --cwd <lane worktree> (--cmd <script> | --agent <kind>
  [--role increment|watch] [--model <model>]), which names the agent and tab
  {lane_prefix}<lane> in this workspace, refuses duplicates and records pid, log and exit code;
  never create a Herdr workspace. Never wait for a lane to finish: carry
  it in HANDOFF.md and end the round. Never halt, relaunch or take over a carried lane; each
  continues across rounds until it completes. A dead lane is resumed with the command status prints.
- After /merge-round and again before /handoff run python3 {lanes} cleanup --go. It closes
  finished lanes' tabs and removes their worktrees by rule; carry every lane it holds, with its
  reason, in HANDOFF.md. Never close lane tabs or remove lane worktrees by hand.
- HANDOFF.md must name every carried lane: its tab, owner, what it is doing, how to check it, and
  that it carries over and must not be halted or duplicated.
- While waiting on CI or subagents, keep a background wake-up armed so the session resumes.
- A blocked critical path is not a halt: plan other lanes.
- Report news for the operator's dashboard, plain language, one line, only what they would want to
  know: python3 {script} note --kind KIND --text "..." --ref "<record>"
  KIND: result (a significant outcome), issue (a significant obstacle), decision (a significant one
  you made), open (a decision owed by the operator; --ref is required, and note --close REF when
  it is settled). A problem states its cause. Expect a handful per round, not a diary. At each
  phase change also run: note --kind stage --text "<phase>".
- Your very last action, after every subagent has finished and handoff has validated:
    python3 {script} complete --outcome continue
  Only for a reached goal, an operator instruction or an obstacle blocking all future lanes, use
  --outcome halt --reason "<why>" instead. Then end your turn; a new session takes the next round.
"""
SILENT_NUDGE = (
    "Supervisor: this session has been silent for {minutes} minutes and round {round} is not "
    "complete. Re-check every pending subagent, PR and CI state directly, act on what you find, "
    "arm a heartbeat. If nothing is left, run handoff and the complete command."
)
PROGRESS_NUDGE = (
    "Supervisor: no outward progress (main, PR heads, round manifests) for {minutes} minutes. "
    "Name what the round is waiting on and unblock it. Do not wait on live lanes: carry them. If "
    "this round cannot advance, run reconcile and handoff, then the complete command."
)
DENIED_NUDGE = (
    "Supervisor: the approval dialog went unanswered, so that action was refused. Do it another "
    "way, or park it in HANDOFF.md as owed to the operator, and continue the round."
)
LIMIT_RESET_PROMPT = (
    "Supervisor: the usage limit has reset. Continue round {round} from where it stopped: re-check "
    "every subagent, PR and lane directly, restart what the limit cut off, and re-arm your wake-up."
)


@dataclass(frozen=True)
class Config:
    poll_s: int = 60
    fingerprint_s: int = 300
    silence_s: int = 45 * 60  # above the 25-minute heartbeat
    no_progress_s: int = 3 * 3600
    nudge_gap_s: int = 45 * 60
    blocked_s: int = 30 * 60
    settle_s: int = 10 * 60
    round_cap_s: int = 12 * 3600
    limit_max_s: int = 6 * 3600  # between reports; agy: wait without a named reset, hold after it
    limit_margin_s: int = 5 * 60  # after the named reset time; Claude's own continue goes first
    limit_reset_max_s: int = 8 * 86400  # agy: a named reset further off than this is not believed
    limit_transient_s: int = 30 * 60  # silence after which a rate-limit error stops holding
    max_nudges: int = 3
    max_recycles: int = 2
    max_no_advance: int = 3
    # Stall backoff: the k-th consecutive stalled round at or past max_no_advance (k = 0, 1, ...)
    # waits backoff_schedule_s[min(k, len - 1)] before the next round: 5 min, 30 min, then 2 h,
    # holding at the last entry. Never a halt.
    backoff_schedule_s: tuple[int, ...] = (5 * 60, 30 * 60, 2 * 3600)
    gap_s: int = 60


@dataclass
class Tracker:
    """Per-round watchdog memory, plus the across-round breaker counters."""

    round: int = 0
    started: float = 0.0
    last_progress: float = 0.0
    last_nudge: float = 0.0
    nudges: int = 0
    blocked_since: float | None = None
    done_since: float | None = None
    limited_since: float | None = None
    limit_reported: float | None = None  # last usage-limit report in this episode
    limit_prompted: float | None = None  # newest reset time whose one prompt was delivered
    limit_tried: float = 0.0  # last attempt at that prompt; a refused one is tried again
    resumed: float = 0.0  # when it was delivered: silence, progress and cap count from here
    limit_met: bool = False  # the round waited on a usage limit: its recycle is not held against it
    undelivered: int = 0  # consecutive nudges that Herdr could not deliver
    recycles: int = 0
    no_advance: int = 0
    main_at_start: str = ""


@dataclass(frozen=True)
class Observation:
    now: float
    status: str | None  # Herdr agent_status; None = the agent is gone
    sentinel: dict[str, Any] | None  # already matched to this round
    activity: float  # newest transcript write, subagents included
    limited: bool = False
    limit_fresh: bool = False  # a used-up allowance on screen, but the transcript was just written
    limit_reset: float | None = None  # reset time named in the notice, if readable
    limit_transient: bool = False  # a rate-limit error, not a used-up allowance
    stop_now: bool = False
    stop_after_round: bool = False


@dataclass(frozen=True)
class Action:
    kind: str  # wait|nudge_silent|nudge_progress|deny|resume|next|recycle|halt|backoff
    reason: str = ""
    delay_s: int = 0  # backoff only
    report: bool = False  # usage limit: emit one issue note and notify


def _unwrapped(lines: Sequence[str], i: int, width: int) -> str:
    """Line i with the lines the terminal wrapped off it; a hard line break is not joined."""
    text = last = lines[i].rstrip()
    for line in lines[i + 1 :]:
        words = line.split()
        wrapped = words and len(last) + 1 + len(words[0]) > width - WRAP_SLACK
        if not wrapped or BOX_RE.match(line) or re.match(r"\s*[●⏺⎿✻❯]", line):
            break
        text, last = f"{text} {' '.join(words)}", line.rstrip()
    return text


def limit_on_screen(screen: str) -> str:
    """Claude's own usage-limit notice if the visible screen ends in it (rule at `LIMIT_RE`).

    The rule is applied to each line and, so that a narrow pane shows the same notice as a wide
    one, to a line that begins an item joined with what was wrapped off it. Rate-limit errors are
    left out of the second: they may hold any text, so a long sentence could pass for one.
    """
    lines = screen.splitlines()
    width = max((len(x.rstrip()) for x in lines if BOX_RE.match(x)), default=0)
    notice, boxed, tool_call = "", False, False
    for i, line in enumerate(lines):
        is_output = tool_call and line.lstrip().startswith("⎿")
        text = _unwrapped(lines, i, width) if width else line
        is_notice = LIMIT_RE.match(line) or (
            re.match(r"\s{0,4}[●⏺⎿✻]", line)
            and LIMIT_RE.match(text)
            and not RATE_LIMITED_RE.match(text)
        )
        if is_notice and not is_output:
            notice, boxed, tool_call = text, False, False
        elif LIMIT_OVER_RE.match(line):
            notice = ""
        elif BOX_RE.match(line):
            boxed = True  # what follows a notice from here on is input box, dialog or footer
        elif ITEM_RE.match(line) and not LIMIT_KEPT_RE.match(line):
            notice = notice if boxed else ""
            tool_call = bool(TOOL_CALL_RE.match(line))
    return notice


def dialog_open(screen: str, option: re.Pattern[str] = OPTION_RE) -> bool:
    """Whether a choice is highlighted where a live dialog can be; typed text could answer it.

    That is below the last box edge. A low pane may cut the edge off; a live dialog is then still
    the last thing on the screen, so only a highlight above a later transcript item is old. In
    doubt the answer is yes, and no text is sent.
    """
    lines = screen.splitlines()
    edges = [i for i, line in enumerate(lines) if BOX_RE.match(line)]
    start = max(edges or [i for i, line in enumerate(lines) if PAST_RE.match(line)], default=0)
    return any(option.match(line) for line in lines[start:])


def agy_limit_on_screen(screen: str) -> str:
    """agy's own quota notice if the visible screen ends in it (rule at `AGY_LIMIT_RE`).

    The answer is the notice with what follows it on the screen, because the reset time may stand
    in a later line of the paragraph or of the chooser. A paragraph is tried as its first line and
    as a whole, so that a notice wrapped inside its phrase in a narrow pane is still one.
    """
    lines = screen.splitlines()
    edges = [i for i, line in enumerate(lines) if BOX_RE.match(line)]
    box = edges[-2] if len(edges) > 1 else edges[-1] if edges else len(lines)  # the input box
    notice, start = "", None
    for i, line in enumerate(lines):
        if i > 0 and lines[i - 1].strip() and not BOX_RE.match(lines[i - 1]):
            continue  # not the first line of a paragraph
        if BOX_RE.match(line) or not line.strip():
            continue
        end = next(
            (j for j in range(i, len(lines)) if BOX_RE.match(lines[j]) or not lines[j].strip()),
            len(lines),
        )
        text = " ".join(x.strip() for x in lines[i:end])
        if AGY_LIMIT_RE.match(line.strip()) or AGY_LIMIT_RE.match(text):
            if i < box:
                notice = text  # the newest in the transcript; a later paragraph takes it back
            elif start is None:
                start = i
        elif i < box:
            notice = ""
    chooser = " ".join(" ".join(lines[start:]).split()) if start is not None else ""
    return f"{notice} {chooser}".strip()


def limit_reset(notice: str, seen: float, pattern: re.Pattern[str] = RESET_RE) -> float | None:
    """The reset time a notice names, given when it was said; None when it cannot be read.

    A clock time alone is the first such time after `seen`; a date takes the first year
    that does not put it more than DATE_PAST_DAYS before `seen`. Where the pattern lets a notice
    name no zone (agy's), the time is local.
    """
    match = pattern.search(notice)
    if not match:
        return None
    try:
        zone = zoneinfo.ZoneInfo(re.sub(r"\s", "", match["zone"])) if match["zone"] else None
        said = datetime.fromtimestamp(seen, zone)
    except (KeyError, ValueError, OSError):  # unknown, malformed or a directory of zones
        return None
    hour = int(match["hour"]) % 12 + (12 if match["half"].lower() == "p" else 0)
    clock = said.replace(hour=hour, minute=int(match["minute"] or 0), second=0, microsecond=0)
    if not match["month"]:
        at = clock.timestamp()
        return at if at > seen else (clock + timedelta(days=1)).timestamp()
    if match["month"].lower() not in MONTHS:
        return None
    month = MONTHS.index(match["month"].lower()) + 1
    for year in (said.year - 1, said.year, said.year + 1):
        with contextlib.suppress(ValueError):  # 29 February, or no such day at all
            date = clock.replace(year=year, month=month, day=int(match["day"]), fold=0)
            if date >= said - timedelta(days=DATE_PAST_DAYS):
                return date.timestamp()
    return None


def agy_limit_reset(notice: str, seen: float) -> float | None:
    """The reset time an agy notice names, given when it was said; None when it names none.

    "Resets in 162h32m13s" stays on the screen as it was written, so it counts from `seen` and
    not from the poll that reads it; "Resets Dec 24 at 3:59 PM" is read as `limit_reset` reads.
    """
    span = AGY_RESET_IN_RE.search(notice)
    if not span:
        return limit_reset(notice, seen, AGY_RESET_AT_RE)
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    parts = re.findall(r"([\d.]+)([dhms])", span[1].lower())
    return seen + sum(float(n) * units[unit] for n, unit in parts)


def decide(cfg: Config, t: Tracker, o: Observation) -> Action:
    """The whole policy; mutates only the tracker's timers."""
    if o.stop_now:
        return Action("halt", "operator stop")
    if o.sentinel is not None:
        if o.status == "working":
            t.done_since = t.done_since or o.now
            if o.now - t.done_since < cfg.settle_s:
                return Action("wait", "sentinel written; agent settling")
        if o.sentinel.get("outcome") == "halt":
            return Action("halt", f"round asked to halt: {o.sentinel.get('reason', '')}")
        if o.stop_after_round:
            return Action("halt", "operator stop after round")
        return Action("next", "round complete")
    if o.status is None:
        return Action("recycle", "agent is gone without completing the round")

    # A usage limit wins over everything below: the session cannot act until it clears, so
    # nudges, dialog refusals and recycles only waste the reset. It is reported once per episode,
    # and again at most once per limit_max_s while it lasts; clearing re-arms the report.
    # The notice stays on the screen after the reset, so that time passing earns one prompt. A
    # transient rate-limit error names no time and holds only while the silence is short.
    if o.limited and not (o.limit_transient and o.now - o.activity >= cfg.limit_transient_s):
        t.blocked_since = None
        t.limited_since = t.limited_since or o.now
        t.limit_met = t.limit_met or not o.limit_transient
        if (
            o.limit_reset is not None
            and o.now >= o.limit_reset + cfg.limit_margin_s
            and (t.limit_prompted is None or o.limit_reset > t.limit_prompted)
            and o.now - t.limit_tried >= cfg.settle_s
        ):
            return Action("resume", "usage limit has reset")
        report = t.limit_reported is None or o.now - t.limit_reported >= cfg.limit_max_s
        if report:
            t.limit_reported = o.now
        return Action("wait", "usage limit", report=report)
    if o.limit_fresh:  # the rules above take over once the transcript is quiet
        t.blocked_since = None
        return Action("wait", "usage limit, transcript just written")
    t.limited_since = t.limit_reported = None

    if o.status == "blocked":
        t.blocked_since = t.blocked_since or o.now
        if o.now - t.blocked_since >= cfg.blocked_s:
            t.blocked_since = None
            return Action("deny", "approval dialog timed out")
        return Action("wait", "blocked on a dialog")
    t.blocked_since = None

    # A refused prompt restarts no timer. While the notice stands it is tried again; if the notice
    # is gone, the days waited must not end the round at once, so the rules below hold off for one
    # silence period after the last attempt, and no longer.
    if t.limit_tried > t.resumed and o.now - t.limit_tried < cfg.silence_s:
        return Action("wait", "prompt after the usage limit was refused")

    if o.now - max(t.started, t.resumed) >= cfg.round_cap_s:
        return Action("recycle", "round exceeded its time cap")

    silent = o.now - max(o.activity, t.last_nudge, t.started, t.resumed) >= cfg.silence_s
    stuck = o.now - max(t.last_progress, t.resumed) >= cfg.no_progress_s
    if not (silent or stuck):
        return Action("wait")
    if o.now - t.last_nudge < cfg.nudge_gap_s:
        return Action("wait", "nudge spacing")
    if t.undelivered >= cfg.max_nudges:  # the supervisor could not speak; the planner was not asked
        return Action("recycle", f"{t.undelivered} nudges could not be delivered")
    if t.nudges >= cfg.max_nudges:
        return Action("recycle", f"{t.nudges} nudges without outward progress")
    return Action("nudge_silent" if silent else "nudge_progress")


def after_round(cfg: Config, t: Tracker, *, recycled: bool, main_sha: str) -> Action | None:
    """Circuit breaker between rounds: halt on repeated recycles; back off on a frozen main.

    A recycled round that waited on a usage limit and did not advance the default branch is no
    recycle here: the limit says nothing about the work, so it must not lead to a halt. It still
    counts as a round without an advance, so a row of them backs off."""
    advanced = bool(main_sha) and main_sha != t.main_at_start
    t.no_advance = 0 if advanced else t.no_advance + 1
    if not (recycled and t.limit_met and not advanced):
        t.recycles = t.recycles + 1 if recycled else 0
    if t.recycles >= cfg.max_recycles:
        return Action("halt", f"{t.recycles} consecutive recycled rounds")
    if t.no_advance >= cfg.max_no_advance:
        k = t.no_advance - cfg.max_no_advance
        delay = cfg.backoff_schedule_s[min(k, len(cfg.backoff_schedule_s) - 1)]
        reason = f"main unchanged across {t.no_advance} rounds; backing off {delay // 60} min"
        return Action("backoff", reason, delay)
    return None


Run = Callable[[Sequence[str], float], tuple[int, str]]
NOTE_MAX = 140
FEED_KINDS = ("result", "issue", "decision", "open", "round", "watchdog", "halt")
ICONS = {
    "result": ("✔", "32"),
    "issue": ("⚠", "31"),
    "decision": ("◆", "36"),
    "open": ("?", "35"),
    "round": ("↻", "2"),
    "watchdog": ("⏱", "33"),
    "halt": ("■", "31"),
}


def _run(cmd: Sequence[str], timeout: float = 90) -> tuple[int, str]:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=ROOT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    return done.returncode, done.stdout + done.stderr


def _dump(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(path)


def _load(path: Path) -> dict[str, Any] | None:
    try:
        loaded = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def log(message: str) -> None:
    line = f"{time.strftime('%FT%TZ', time.gmtime())} {message}"
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "supervisor.log").open("a") as fh:
        fh.write(line + "\n")
    with contextlib.suppress(OSError):  # a closed terminal must not take the supervisor down
        print(line, flush=True)


def own_workspace() -> list[str]:
    """`--workspace <id>` for the supervisor's own Herdr workspace.

    Without it `tab create` uses whichever workspace is focused, so a planner could open in another
    repo's workspace. preflight refuses to run without HERDR_WORKSPACE_ID.
    """
    workspace = os.environ.get("HERDR_WORKSPACE_ID", "")
    return ["--workspace", workspace] if workspace else []


class Herdr:
    def __init__(self, run: Run = _run) -> None:
        self.run = run

    def _json(self, *args: str, timeout: float = 90) -> dict[str, Any]:
        rc, out = self.run(["herdr", *args], timeout)
        if rc:
            raise RuntimeError(f"herdr {' '.join(args)}: {out[:300]}")
        result: dict[str, Any] = json.loads(out)["result"]
        return result

    def agents(self) -> list[dict[str, Any]]:
        agents: list[dict[str, Any]] = self._json("agent", "list")["agents"]
        return agents

    def agent(self, name: str = AGENT) -> dict[str, Any] | None:
        return next((a for a in self.agents() if a.get("name") == name), None)

    def new_tab(self) -> tuple[str, str]:
        made = self._json(
            "tab", "create", *own_workspace(), "--cwd", str(ROOT), "--label", TAB_LABEL,
            "--no-focus",
            "--env", f"ROUND_SUPERVISOR_ROOT={ROOT}",
        )  # fmt: skip
        return made["tab"]["tab_id"], made["root_pane"]["pane_id"]

    def start(
        self,
        pane: str,
        session: str,
        round_no: int,
        extra: Sequence[str],
        *,
        agent_kind: str = "claude",
    ) -> None:
        if agent_kind == "agy":
            tail = ("--", *extra) if extra else ()
            self._json(
                "agent", "start", AGENT, "--kind", "agy", "--pane", pane, "--timeout", "120000",
                *tail,
                timeout=150,
            )  # fmt: skip
            return
        self._json(
            "agent", "start", AGENT, "--kind", "claude", "--pane", pane, "--timeout", "120000",
            "--", "--session-id", session, "-n", f"round-{round_no}", *extra,
            timeout=150,
        )  # fmt: skip

    def prompt(self, text: str) -> tuple[int, str]:
        return self.run(["herdr", "agent", "prompt", AGENT, text], 60)

    def keys(self, *keys: str) -> None:
        self.run(["herdr", "agent", "send-keys", AGENT, *keys], 30)

    def screen(self) -> str:
        return self.run(["herdr", "agent", "read", AGENT, "--source", "visible"], 30)[1]

    def close_tab(self, tab: str) -> None:
        self.run(["herdr", "tab", "close", tab], 30)

    def notify(self, title: str, body: str) -> None:
        self.run(["herdr", "notification", "show", title, "--body", body, "--sound", "request"], 30)


def main_sha(run: Run = _run) -> str:
    rc, out = run(["git", "ls-remote", "origin", f"refs/heads/{BRANCH}"], 60)
    return out.split()[0] if rc == 0 and out.strip() else ""


def fingerprint(run: Run = _run) -> str | None:
    """Outward state of the project; None when a probe failed (never counts as a change)."""
    sha = main_sha(run)
    rc, prs = run(["gh", "pr", "list", "--json", "number,headRefOid"], 60)
    if not sha or rc:
        return None
    manifests = sorted(
        f"{p}:{p.stat().st_mtime_ns}" for p in (ROOT / ".agent-runs").glob("*/round.json")
    )
    return json.dumps([sha, sorted(prs.split()), manifests])


def _past_time(value: Any, now: float) -> float | None:
    """A saved time if it is a number between 0 and now (so not NaN either), else None."""
    valid = isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= now
    return value if valid else None


def newest_activity(session: str, floor: float, *, agent_kind: str = "claude") -> float:
    if agent_kind == "agy":
        if not session:
            return floor
        logs = AGY_LOGS / session / ".system_generated" / "logs"
        paths = [logs / "transcript.jsonl", logs / "transcript_full.jsonl"]
        return max([floor, *(p.stat().st_mtime for p in paths if p.exists())])
    base = PROJECT_LOGS
    paths = [base / f"{session}.jsonl", *(base / session / "subagents").glob("**/*.jsonl")]
    return max([floor, *(p.stat().st_mtime for p in paths if p.exists())])


def notice_time(session: str, notice: str) -> float | None:
    """When the transcript last recorded a notice naming the same reset; None if it cannot tell."""
    shown = RESET_RE.search(notice)
    try:
        with (PROJECT_LOGS / f"{session}.jsonl").open("rb") as fh:
            fh.seek(max(fh.seek(0, os.SEEK_END) - NOTICE_TAIL_BYTES, 0))
            rows = fh.read().splitlines()
    except OSError:
        return None
    for raw in reversed(rows if shown else []):
        if b"<synthetic>" not in raw:
            continue
        with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError):
            row = json.loads(raw)
            if row["type"] != "assistant" or row["message"]["model"] != "<synthetic>":
                continue
            said = RESET_RE.search(" ".join(c.get("text", "") for c in row["message"]["content"]))
            if said and shown and said.groups() == shown.groups():
                return datetime.fromisoformat(row["timestamp"]).timestamp()
    return None


def read_sentinel(round_no: int) -> dict[str, Any] | None:
    data = _load(STATE / "complete.json")
    return data if data and data.get("round") == round_no else None


class Supervisor:
    def __init__(
        self,
        cfg: Config,
        extra: Sequence[str],
        herdr: Herdr | None = None,
        prompt: str = ROUND_PROMPT,
        *,
        agent_kind: str = DEFAULT_AGENT_KIND,
    ) -> None:
        self.prompt = prompt
        self.agent_kind = agent_kind
        self.cfg = cfg
        self.user_extra = tuple(extra)
        self.model = ""  # set by pin_model
        self.extra = (*default_agent_args(agent_kind), *extra)
        self.herdr = herdr or Herdr()
        self.t = Tracker()
        self.tab = ""
        self.session = ""
        self.print_last = ""
        self.fp: str | None = None
        self.fp_at = 0.0

    def pin_model(self) -> None:
        """Settle the planner's model before anything starts; never the CLI's own default."""
        try:
            self.model, flags = loop_models.planner_flags(
                loop_models.parse_table(CONFIG), self.agent_kind, self.user_extra
            )
        except loop_models.ModelError as exc:
            sys.exit(f"refusing: {exc}")
        self.extra = (*default_agent_args(self.agent_kind), *flags)

    def audit_models(self, now: float) -> None:
        """After a round: one dashboard issue when a loop session ran on a model no role lists.

        Covers the time since the previous audit, so lanes that ran between two rounds count too.
        """
        path = STATE / "models_audit.json"
        since = float((_load(path) or {}).get("at") or self.t.started)
        try:
            table = loop_models.parse_table(CONFIG)
            found = loop_models.audit(
                table,
                since,
                lanes=loop_models.seen_lanes(path, ROOT),
                root=ROOT,
                session=self.session,
            )
        except Exception as exc:  # noqa: BLE001 - a check after the fact must not stop the loop
            log(f"model audit failed: {exc!r}")
            return
        _dump(path, {"at": now})
        if found:
            detail = ", ".join(f"{model} x{count} in {where}" for model, where, count in found)
            log(f"round {self.t.round}: models outside the table: {detail}")
            news("issue", f"Models outside the table: {detail}"[:NOTE_MAX], "models")

    def preflight(self, *, allow_other: bool) -> None:
        if os.environ.get("HERDR_ENV") != "1":
            sys.exit("refusing: not inside a Herdr pane")
        if not os.environ.get("HERDR_WORKSPACE_ID"):
            sys.exit("refusing: HERDR_WORKSPACE_ID unset; planner tabs must open in this workspace")
        if (STATE / "HALT").exists():
            sys.exit(f"refusing: {STATE / 'HALT'} exists; see `status`, then `clear-halt`")
        others = [
            a.get("name") or a.get("pane_id")
            for a in self.herdr.agents()
            if a.get("agent") in SUPPORTED_AGENTS
            and a.get("cwd") == str(ROOT)
            and a.get("name") != AGENT
            and a.get("pane_id") != os.environ.get("HERDR_PANE_ID")
            and a.get("agent_status") == "working"
        ]
        if others and not allow_other:
            sys.exit(f"refusing: other agent sessions are working in {ROOT}: {others}")

    def begin_round(self, round_no: int) -> None:
        (STATE / "complete.json").unlink(missing_ok=True)
        self.session = "" if self.agent_kind == "agy" else str(uuid.uuid4())
        self.tab, pane = self.herdr.new_tab()
        now = time.time()
        sha = main_sha(self.herdr.run)
        _dump(
            STATE / "current.json",
            {"round": round_no, "session": self.session, "tab": self.tab, "started": now,
             "main_at_start": sha, "agent_kind": self.agent_kind, "model": self.model},
        )  # fmt: skip
        keep = dataclasses.asdict(self.t)
        keep.update(
            round=round_no, started=now, last_progress=now, last_nudge=0.0, nudges=0,
            blocked_since=None, done_since=None, limited_since=None, limit_reported=None,
            limit_prompted=None, limit_tried=0.0, resumed=0.0, limit_met=False, undelivered=0,
            main_at_start=sha,
        )  # fmt: skip
        self.t = Tracker(**keep)
        time.sleep(2)  # the new tab's shell must reach its prompt
        self.herdr.start(pane, self.session, round_no, self.extra, agent_kind=self.agent_kind)
        if self.agent_kind == "agy":
            if sid := agent_session_id(self.herdr.agent()):
                self.session = sid
                if cur := _load(STATE / "current.json"):
                    _dump(STATE / "current.json", {**cur, "session": self.session})
        text = self.prompt.format(round=round_no, script=SELF, lane_prefix=LANE_PREFIX, lanes=LANES)
        if self.agent_kind == "agy":
            text += (
                "- Use harness subagents (invoke_subagent) for in-round execute/review tasks;"
                " use lanes.py start --agent agy (or --cmd) only for live, long, or"
                " cross-round work.\n"
            )
        text += "".join(f"{line}\n" for line in model_rules())
        rc, out = self.herdr.prompt(text)
        if rc:
            raise RuntimeError(f"round prompt refused: {out[:300]}")
        news("round", f"Round {round_no} started")
        log(
            f"round {round_no} started agent={self.agent_kind} session={self.session or '-'} "
            f"tab={self.tab} main={sha[:8]}"
        )

    def adopt(self) -> bool:
        """A restarted supervisor resumes the live round instead of duplicating it."""
        cur = _load(STATE / "current.json")
        agent = self.herdr.agent()
        if not cur or agent is None:
            return False
        if agent.get("cwd") not in (None, str(ROOT)):
            sys.exit(
                f"refusing: agent {AGENT} belongs to {agent.get('cwd')}; set [supervisor] name"
            )
        if cur.get("agent_kind") in SUPPORTED_AGENTS:
            agent_changed = self.agent_kind != cur["agent_kind"]
            self.agent_kind = cur["agent_kind"]
            if self.model:  # already pinned for the configured kind: pin for the adopted one
                if agent_changed:  # a --model given for the other CLI means nothing here
                    self.user_extra = loop_models.take_model(self.user_extra)[1]
                self.pin_model()
        self.session = cur.get("session") or agent_session_id(agent)
        self.tab = cur["tab"]
        now = time.time()
        self.t = Tracker(round=cur["round"], started=cur["started"], last_progress=now,
                         main_at_start=cur.get("main_at_start", ""),
                         limit_prompted=_past_time(cur.get("limit_prompted"), now),
                         resumed=_past_time(cur.get("resumed"), now) or 0.0)  # fmt: skip
        log(f"adopted round {cur['round']} agent={self.agent_kind} session={self.session or '-'}")
        return True

    def end_session(self) -> None:
        """Exit gracefully so the transcript flushes; then close only the tab we created."""
        if self.herdr.agent() is not None:
            self.herdr.keys("esc")
            time.sleep(3)
            self.herdr.prompt("/exit")
            deadline = time.time() + 60
            while time.time() < deadline and self.herdr.agent() is not None:
                time.sleep(3)
        if self.tab:
            self.herdr.close_tab(self.tab)

    def observe(self, now: float) -> Observation:
        agent = self.herdr.agent()
        status = agent.get("agent_status") if agent else None
        if self.agent_kind == "agy" and not self.session and agent:
            if sid := agent_session_id(agent):
                self.session = sid
                if cur := _load(STATE / "current.json"):
                    _dump(STATE / "current.json", {**cur, "session": self.session})
        activity = (
            newest_activity(self.session, self.t.started)
            if self.agent_kind == "claude"
            else newest_activity(self.session, self.t.started, agent_kind=self.agent_kind)
        )
        notice = reset = None
        fresh = now - activity < self.cfg.poll_s * 5
        # A working session may show the words in passing, so it is never held while it writes. One
        # that has stopped on the notice is only kept from the time rules until its writes end.
        agy = self.agent_kind == "agy"
        if status is not None and not (fresh and status == "working"):
            screen = self.herdr.screen()
            notice = agy_limit_on_screen(screen) if agy else limit_on_screen(screen)
        limit_fresh = bool(fresh and notice and not RATE_LIMITED_RE.match(notice))
        if fresh:
            notice = None
        if notice:
            # A clock time counts from when the notice was said. The transcript knows, also after a
            # restart; its last write is never earlier; without one, when this process first saw it.
            seen = notice_time(self.session, notice)
            if seen is None:
                first_seen = self.t.limited_since or now
                seen = activity if activity > self.t.started else first_seen
            reset = agy_limit_reset(notice, seen) if agy else limit_reset(notice, seen)
        if notice and agy:
            # No endless wait on an agy notice. Without a time, or with one too far off to believe,
            # it is taken to reset limit_max_s after it was said. And it holds the round for at most
            # limit_max_s after its reset: by then the prompt did not get through, or the same
            # notice stands again, and the rules for a silent session apply.
            if reset is None or reset - seen > self.cfg.limit_reset_max_s:
                reset = seen + self.cfg.limit_max_s
            if now >= reset + self.cfg.limit_margin_s + self.cfg.limit_max_s:
                notice = reset = None
        return Observation(
            now=now,
            status=status,
            sentinel=read_sentinel(self.t.round),
            activity=activity,
            limited=bool(notice),
            limit_fresh=limit_fresh,
            limit_reset=reset,
            limit_transient=bool(notice and RATE_LIMITED_RE.match(notice) and reset is None),
            stop_now=(STATE / "STOP").exists(),
            stop_after_round=stop_requested(),
        )

    def refresh_progress(self, now: float) -> None:
        if now - self.fp_at < self.cfg.fingerprint_s:
            return
        self.fp_at = now
        loop_models.track_lanes(STATE / "models_audit.json", ROOT)  # before a cleanup removes them
        new = fingerprint(self.herdr.run)
        if new is None:
            return
        if self.fp is not None and new != self.fp:
            self.t.last_progress, self.t.nudges, self.t.undelivered = now, 0, 0
            log("outward progress")
        self.fp = new

    def halt(self, reason: str) -> None:
        _dump(STATE / "HALT", {"reason": reason, "round": self.t.round, "at": time.time()})
        log(f"HALT: {reason}")
        news("halt", reason)
        self.herdr.notify(f"Round loop {NAMES['slug']} halted", reason[:200])

    def resume(self, now: float, observed: Observation) -> None:
        """Tell the limited session that its limit has reset; delivery restarts the timers.

        An open dialog is closed with Esc, which chooses nothing. While one stays open no text is
        sent, because it could pick an option; this and a refused prompt are tried again later.
        """
        self.t.limit_tried = now
        option = AGY_OPTION_RE if self.agent_kind == "agy" else OPTION_RE
        if observed.status == "blocked" or dialog_open(self.herdr.screen(), option):
            self.herdr.keys("esc")  # agy's quota chooser closes on it too ("esc Close")
            time.sleep(2)
        if dialog_open(self.herdr.screen(), option):
            log("usage limit has reset, but a dialog stays open; not prompted")
            return
        rc, out = self.herdr.prompt(LIMIT_RESET_PROMPT.format(round=self.t.round))
        if rc:
            log(f"prompt after the usage limit refused: {out[:300]}")
            return
        self.t.limit_prompted, self.t.resumed = observed.limit_reset, now
        if cur := _load(STATE / "current.json"):  # for `adopt`
            _dump(STATE / "current.json",
                  {**cur, "limit_prompted": observed.limit_reset, "resumed": now})  # fmt: skip
        news("watchdog", "The usage limit has reset; told the planner to continue")

    def step(self) -> bool:
        """One poll; False ends the supervisor."""
        now = time.time()
        self.refresh_progress(now)
        observed = self.observe(now)
        action = decide(self.cfg, self.t, observed)
        if action.kind != "wait" or action.reason != self.print_last:
            log(f"round {self.t.round}: {action.kind} {action.reason}")
            self.print_last = action.reason
        minutes = int((now - self.t.last_progress) // 60)
        if action.report:
            since = int((now - (self.t.limited_since or now)) // 60)
            news("issue", f"Round {self.t.round} paused on a usage limit ({since} min); waiting")
            self.herdr.notify(
                f"Round loop {NAMES['slug']}: usage limit", f"round {self.t.round} waiting"
            )
        if action.kind in ("nudge_silent", "nudge_progress"):
            latest = (
                newest_activity(self.session, self.t.started)
                if self.agent_kind == "claude"
                else newest_activity(self.session, self.t.started, agent_kind=self.agent_kind)
            )
            quiet = int((now - latest) // 60)
            text = SILENT_NUDGE if action.kind == "nudge_silent" else PROGRESS_NUDGE
            rc, out = self.herdr.prompt(text.format(minutes=quiet or minutes, round=self.t.round))
            if rc:  # not delivered is not the same as not answered: it spends no nudge
                self.t.undelivered += 1
                log(f"round {self.t.round}: nudge not delivered: {out[:300]}")
                news("watchdog", "A nudge did not reach the planner")
            else:
                self.t.nudges, self.t.undelivered = self.t.nudges + 1, 0
                news("watchdog", f"Nudged the planner: {action.kind.removeprefix('nudge_')}")
            self.t.last_nudge = now
        elif action.kind == "resume":
            self.resume(now, observed)
        elif action.kind == "deny":
            self.herdr.notify(
                f"Round loop {NAMES['slug']}: dialog timed out", f"round {self.t.round}"
            )
            news("watchdog", "An unanswered approval dialog was refused")
            self.herdr.keys("esc")
            time.sleep(2)
            self.herdr.prompt(DENIED_NUDGE)
            self.t.last_nudge = now
        elif action.kind == "halt":
            self.halt(action.reason)
            return False
        elif action.kind in ("next", "recycle"):
            if action.kind == "recycle":
                news("watchdog", f"Replaced the planner session: {action.reason}")
            return self.finish_round(recycled=action.kind == "recycle")
        return True

    def finish_round(self, *, recycled: bool) -> bool:
        """Close the round, apply the breaker, and start the next; False ends the supervisor."""
        self.end_session()
        self.audit_models(time.time())
        sha = main_sha(self.herdr.run)
        after = after_round(self.cfg, self.t, recycled=recycled, main_sha=sha)
        if after and after.kind == "halt":
            self.halt(after.reason)
            return False
        if after and after.kind == "backoff":
            log(f"BACKOFF: {after.reason}")
            news("watchdog", after.reason)
            if not self.wait_interruptibly(after.delay_s):
                self.halt("operator stop")
                return False
        if stop_requested():
            self.halt("operator stop after round")
            return False
        time.sleep(self.cfg.gap_s)
        self.begin_round(self.t.round + 1)
        return True

    def wait_interruptibly(self, delay_s: float) -> bool:
        """Sleep in poll-sized slices; False as soon as the operator asks to stop."""
        end = time.time() + delay_s
        while (left := end - time.time()) > 0:
            if (STATE / "STOP").exists():
                return False
            if stop_requested():
                return True  # the caller halts after the round
            time.sleep(min(self.cfg.poll_s, left))
        return True

    def run(self, *, allow_other: bool) -> None:
        self.pin_model()
        self.preflight(allow_other=allow_other)
        STATE.mkdir(parents=True, exist_ok=True)
        with (STATE / "lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                sys.exit("refusing: another supervisor holds the lock")
            if not self.adopt():
                self.begin_round(self.t.round + 1)
            while True:
                try:
                    if not self.step():
                        return
                except Exception as exc:  # a probe hiccup must not orphan the round
                    log(f"tick error: {exc!r}")
                time.sleep(self.cfg.poll_s)


def stop_requested(now: float | None = None) -> bool:
    if (STATE / "STOP_AFTER_ROUND").exists():
        return True
    deadline = _load(STATE / "deadline.json")
    return deadline is not None and (now or time.time()) >= deadline["at"]


def parse_duration(text: str) -> int:
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?", text)
    if not match or not text:
        raise ValueError(f"not a duration like 8h or 90m: {text}")
    return int(match[1] or 0) * 3600 + int(match[2] or 0) * 60


def set_deadline(duration: str) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    _dump(STATE / "deadline.json", {"at": time.time() + parse_duration(duration)})


def news(kind: str, text: str, ref: str = "") -> None:
    cur = _load(STATE / "current.json") or {}
    entry = {"at": time.time(), "round": cur.get("round"), "kind": kind, "text": text, "ref": ref}
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "news.jsonl").open("a") as fh:
        fh.write(json.dumps(entry) + "\n")


def read_news() -> list[dict[str, Any]]:
    try:
        lines = (STATE / "news.jsonl").read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        with contextlib.suppress(ValueError):
            out.append(json.loads(line))
    return out


def note(kind: str | None, text: str, ref: str, close: str) -> int:
    """The orchestrator's channel to the dashboard; refuses anything that is not a TL;DR."""
    if close:
        news("closed", "", close)
        return 0
    if not kind or not text:
        print("note needs --kind and --text, or --close", file=sys.stderr)
        return 2
    if len(text) > NOTE_MAX:
        print(f"{len(text)} characters; shorten to {NOTE_MAX}, link the rest", file=sys.stderr)
        return 2
    if kind == "open" and not ref:
        print("--kind open needs --ref, so it can be closed later", file=sys.stderr)
        return 2
    news(kind, text, ref)
    return 0


def _age(seconds: float) -> str:
    minutes = int(seconds // 60)
    return f"{minutes // 60}h{minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"


def _supervisor_alive() -> bool:
    try:
        with (STATE / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    return False


def open_items(events: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    items: dict[str, dict[str, Any]] = {}
    for event in events:
        if event["kind"] == "open":
            items[event["ref"]] = event
        elif event["kind"] == "closed":
            items.pop(event["ref"], None)
    return list(items.values())


def phase_of(*, halt: dict[str, Any] | None, alive: bool, stopping: bool) -> tuple[str, str]:
    if halt:
        return "HALTED", str(halt.get("reason", ""))
    if not alive:
        return "SUPERVISOR DOWN", "nothing is guarding the round"
    return ("STOPPING", "after this round") if stopping else ("RUNNING", "")


def _paint(text: str, code: str) -> str:
    return f"\x1b[{code}m{text}\x1b[0m"


def _entry(event: dict[str, Any], now: float, width: int) -> list[str]:
    icon, code = ICONS[event["kind"]]
    head = f"{_age(now - event['at']):>6}  r{event.get('round') or '-':<3} "
    text = event["text"] + (f"  [{event['ref']}]" if event.get("ref") else "")
    body = textwrap.wrap(text, max(width - len(head) - 3, 20)) or [""]
    first = _paint(head, "2") + _paint(icon, code) + "  " + body[0]
    return [first, *(" " * (len(head) + 3) + line for line in body[1:])]


def render(view: dict[str, Any], width: int, rows: int, offset: int) -> list[str]:
    """Fixed status at the top; the news below scrolls. Pure, so it is testable."""
    now, events = view["now"], view["news"]
    phase, detail = view["phase"]
    code = {"RUNNING": "1;32", "STOPPING": "1;33"}.get(phase, "1;31")
    facts = [
        f"round {view['round'] or '-'}",
        _age(now - view["started"]) if view["started"] else "",
    ]
    stage = next((e["text"] for e in reversed(events) if e["kind"] == "stage"), "")
    if stage:
        facts.append(stage)
    if view["deadline"]:
        left = view["deadline"] - now
        facts.append(f"time limit in {_age(left)}" if left > 0 else "time limit reached")
    top = [
        _paint(f" {phase} ", code + ";7") + "  " + "  ·  ".join(f for f in facts if f),
    ]
    if detail:
        top.append(_paint(detail, "2"))
    rule = _paint("─" * width, "2")
    opens = open_items(events)
    top += [rule, _paint(f"OWED BY YOU ({len(opens)})", "1;35")]
    top += [line for item in opens[-5:] for line in _entry(item, now, width)] or [
        _paint("none", "2")
    ]
    lanes = "   ".join(f"{name} {state}" for name, state in view["lanes"]) or "none"
    kind = view.get("lanes_kind", "(agent state, not lane state)")
    top += [rule, _paint("LANES ", "1") + _paint(kind, "2")]
    top += textwrap.wrap(lanes, width) or []
    top += [rule, _paint("NEWS ", "1") + _paint("newest first", "2")]
    feed = [
        line
        for event in reversed(events)
        if event["kind"] in FEED_KINDS
        for line in _entry(event, now, width)
    ]
    room = max(rows - len(top) - 1, 3)
    offset = min(offset, max(len(feed) - room, 0))
    shown = feed[offset : offset + room]
    keys = (
        f"j/k scroll ({offset + len(shown)}/{len(feed)})   s stop after round on/off   q quit view"
    )
    return [*top, *shown, *[""] * (room - len(shown)), _paint(keys, "2")]


def lane_states(herdr: Herdr) -> tuple[list[tuple[str, str]], str]:
    """Lane state from scripts/lanes.py records when present, else each lane agent's Herdr state."""
    try:
        spec = importlib.util.spec_from_file_location("lanes", LANES)
        if spec is None or spec.loader is None:
            raise ImportError(LANES)
        mod = importlib.util.module_from_spec(spec)
        sys.modules.setdefault("lanes", mod)
        spec.loader.exec_module(mod)
        rows = mod.status_rows(ROOT)
    except Exception:  # noqa: BLE001 - the dashboard must never die on an optional helper
        rows = []
    if rows:
        active = [(str(r["label"]), str(r["state"])) for r in rows if str(r["state"]) != "recorded"]
        return active, "(lane state)"
    try:
        agents = [
            (a["name"], a.get("agent_status", "?"))
            for a in herdr.agents()
            if str(a.get("name", "")).startswith(LANE_PREFIX)
        ]
    except (RuntimeError, ValueError):
        agents = []
    return agents, "(agent state, not lane state)"


def gather_view(herdr: Herdr) -> dict[str, Any]:
    cur = _load(STATE / "current.json") or {}
    lanes, lanes_kind = lane_states(herdr)
    halt = _load(STATE / "HALT")
    return {
        "now": time.time(),
        "phase": phase_of(halt=halt, alive=_supervisor_alive(), stopping=stop_requested()),
        "round": cur.get("round"),
        "started": cur.get("started"),
        "deadline": (_load(STATE / "deadline.json") or {}).get("at"),
        "lanes": lanes,
        "lanes_kind": lanes_kind,
        "news": read_news(),
    }


def watch(refresh_s: float = 3.0) -> int:
    """The operator's dashboard; closing it never affects the loop."""
    herdr, offset, fd = Herdr(), 0, sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    tty.setcbreak(fd)
    sys.stdout.write("\x1b[?1049h\x1b[?25l")
    try:
        while True:
            size = shutil.get_terminal_size()
            lines = render(gather_view(herdr), size.columns, size.lines, offset)
            sys.stdout.write("\x1b[H\x1b[J" + "\n".join(lines))
            sys.stdout.flush()
            if not select.select([fd], [], [], refresh_s)[0]:
                continue
            key = os.read(fd, 1).decode(errors="ignore")
            if key == "q":
                return 0
            if key == "j":
                offset += 3
            elif key == "k":
                offset = max(offset - 3, 0)
            elif key == "s":
                flag = STATE / "STOP_AFTER_ROUND"
                if flag.exists():
                    flag.unlink()
                else:
                    STATE.mkdir(parents=True, exist_ok=True)
                    flag.touch()
    finally:
        sys.stdout.write("\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def up(run_args: Sequence[str], herdr: Herdr | None = None) -> int:
    """One command: a round-loop tab with the supervisor on top and the dashboard below."""
    herdr = herdr or Herdr()
    me = f"python3 {SELF}"
    made = herdr._json(
        "tab", "create", *own_workspace(), "--cwd", str(ROOT), "--label", NAMES["loop_tab"],
        "--no-focus",
        "--env", f"ROUND_SUPERVISOR_ROOT={ROOT}",
    )  # fmt: skip
    top = made["root_pane"]["pane_id"]
    split = herdr._json(
        "pane", "split", top, "--direction", "down", "--ratio", "0.25", "--cwd", str(ROOT),
        "--env", f"ROUND_SUPERVISOR_ROOT={ROOT}", "--no-focus",
    )  # fmt: skip
    time.sleep(2)  # both shells must reach their prompts
    herdr.run(["herdr", "pane", "run", top, " ".join([me, "run", *run_args])], 30)
    herdr.run(["herdr", "pane", "run", split["pane"]["pane_id"], f"{me} watch"], 30)
    print(f"started in tab {made['tab']['tab_id']}")
    return 0


def complete(outcome: str, reason: str, run: Run = _run) -> int:
    """Called by the orchestrator as its last action; refuses an unfinished handoff."""
    cur = _load(STATE / "current.json")
    if cur is None:
        print("no supervised round is open", file=sys.stderr)
        return 2
    handoff = ROOT / "HANDOFF.md"
    if not handoff.exists() or handoff.stat().st_mtime < cur["started"]:
        print("HANDOFF.md was not written this round; run handoff first", file=sys.stderr)
        return 1
    rc, out = run(
        [sys.executable, str(SELF.parent / "round.py"), "check-handoff", str(handoff)], 120
    )
    if rc:
        print(f"HANDOFF.md is invalid:\n{out}", file=sys.stderr)
        return 1
    if outcome == "halt" and not reason:
        print("--outcome halt needs --reason", file=sys.stderr)
        return 2
    payload = {"round": cur["round"], "outcome": outcome, "reason": reason, "at": time.time()}
    _dump(STATE / "complete.json", payload)
    news("round", f"Round {cur['round']} complete" + (f": halt, {reason}" if reason else ""))
    print(f"round {cur['round']} recorded complete ({outcome}); end your turn")
    return 0


def status() -> int:
    print("names:", NAMES)
    print("current:", _load(STATE / "current.json"))
    print("complete:", _load(STATE / "complete.json"))
    print("halt:", _load(STATE / "HALT"))
    for flag in ("STOP", "STOP_AFTER_ROUND"):
        print(f"{flag}:", (STATE / flag).exists())
    return 0


def model_rules() -> list[str]:
    """Round-prompt lines naming the models per role; none without a table in the config."""
    rules: list[str] = loop_models.prompt_rules(loop_models.parse_table(CONFIG))
    return rules


def dry_run(cfg: Config, agent_kind: str = DEFAULT_AGENT_KIND, extra: Sequence[str] = ()) -> int:
    """Show the policy and the read-only preconditions; start and change nothing."""
    logs = AGY_LOGS if agent_kind == "agy" else PROJECT_LOGS
    print(f"root={ROOT}\nstate={STATE}\ntranscripts={logs} exists={logs.is_dir()}")
    print(f"config={dataclasses.asdict(cfg)}")
    print(f"agent={agent_kind}")
    try:
        model, flags = loop_models.planner_flags(loop_models.parse_table(CONFIG), agent_kind, extra)
        print(f"model={model} args={(*default_agent_args(agent_kind), *flags)}")
    except loop_models.ModelError as exc:
        print(f"REFUSED: {exc}")
    try:
        agents = Herdr().agents()
    except RuntimeError as exc:  # no herdr binary (e.g. CI): dry-run stays read-only and exits 0
        print(f"herdr unavailable: {exc}")
        agents = []
    print("named agents:", [a.get("name") for a in agents if a.get("name")])
    holder = next((a for a in agents if a.get("name") == AGENT), None)
    print(f"names={NAMES}")
    cwd_note = f"(cwd {holder.get('cwd')})" if holder else ""
    print(f"name {AGENT} in use:", holder is not None, cwd_note)
    print("HALT present:", (STATE / "HALT").exists())
    print("fingerprint ok:", fingerprint() is not None)
    first = ROUND_PROMPT.format(round=1, script=SELF, lane_prefix=LANE_PREFIX, lanes=LANES)
    first += "".join(f"{line}\n" for line in model_rules())
    print("first prompt:\n" + first)
    return 0


def with_overrides(cfg: Config, pairs: Sequence[str]) -> Config:
    """Apply KEY=INT overrides (shortened timers for a trial); unknown keys are an error.

    A tuple-typed field takes comma-separated positive ints: backoff_schedule_s=60,120.
    """
    changes: dict[str, Any] = {}
    for key, _, value in (pair.partition("=") for pair in pairs):
        if isinstance(getattr(cfg, key, None), tuple):
            changes[key] = _positive_ints(key, value)
        else:
            changes[key] = int(value)
    return dataclasses.replace(cfg, **changes)


def _positive_ints(key: str, value: str) -> tuple[int, ...]:
    try:
        items = tuple(int(part) for part in value.split(","))
    except ValueError:
        raise ValueError(f"{key}: expected comma-separated positive ints, got {value!r}") from None
    if any(item <= 0 for item in items):
        raise ValueError(f"{key}: expected comma-separated positive ints, got {value!r}")
    return items


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    run_p = sub.add_parser("run")
    run_p.add_argument("--dry-run", action="store_true")
    run_p.add_argument("--allow-other", action="store_true")
    run_p.add_argument("--agent", choices=SUPPORTED_AGENTS, default=DEFAULT_AGENT_KIND)
    run_p.add_argument("--claude-arg", action="append", default=[])
    run_p.add_argument("--agent-arg", action="append", default=[])
    run_p.add_argument("--prompt-file", type=Path, help="trial only: replaces the round prompt")
    run_p.add_argument("--set", action="append", default=[], metavar="KEY=SECONDS[,SECONDS...]")
    for name in ("status", "stop-after-round", "stop", "clear-halt", "watch"):
        sub.add_parser(name)
    sub.add_parser("stop-in").add_argument("duration")
    up_p = sub.add_parser("up")
    up_p.add_argument("--for", dest="limit", help="finish the current round, then stop: 8h, 90m")
    up_p.add_argument("--agent", choices=SUPPORTED_AGENTS, default=DEFAULT_AGENT_KIND)
    up_p.add_argument("--prompt-file")
    up_p.add_argument("--allow-other", action="store_true")
    up_p.add_argument("--set", action="append", default=[], metavar="KEY=SECONDS[,SECONDS...]")
    note_p = sub.add_parser("note")
    note_p.add_argument("--kind", choices=(*FEED_KINDS[:4], "stage"))
    note_p.add_argument("--text", default="")
    note_p.add_argument("--ref", default="")
    note_p.add_argument("--close", default="")
    done_p = sub.add_parser("complete")
    done_p.add_argument("--outcome", choices=("continue", "halt"), required=True)
    done_p.add_argument("--reason", default="")
    args = parser.parse_args(argv)

    if args.cmd == "note":
        return note(args.kind, args.text, args.ref, args.close)
    if args.cmd == "watch":
        return watch()
    if args.cmd == "stop-in":
        set_deadline(args.duration)
        return 0
    if args.cmd == "up":
        if args.limit:
            set_deadline(args.limit)
        extra = [f"--agent={args.agent}"] if args.agent != "claude" else []
        extra += [f"--set={item}" for item in args.set]
        extra += ["--allow-other"] if args.allow_other else []
        return up([*extra, *([f"--prompt-file={args.prompt_file}"] if args.prompt_file else [])])
    cfg = Config()
    if args.cmd == "run":
        cfg = with_overrides(cfg, args.set)
        if args.dry_run:
            return dry_run(cfg, agent_kind=args.agent, extra=[*args.claude_arg, *args.agent_arg])
        prompt = args.prompt_file.read_text() if args.prompt_file else ROUND_PROMPT
        extra_args = [*args.claude_arg, *args.agent_arg]
        Supervisor(cfg, extra_args, prompt=prompt, agent_kind=args.agent).run(
            allow_other=args.allow_other
        )
        return 0
    if args.cmd == "complete":
        return complete(args.outcome, args.reason)
    if args.cmd == "status":
        return status()
    STATE.mkdir(parents=True, exist_ok=True)
    if args.cmd == "clear-halt":
        for name in ("HALT", "STOP", "STOP_AFTER_ROUND", "deadline.json"):
            (STATE / name).unlink(missing_ok=True)
        return 0
    (STATE / {"stop": "STOP", "stop-after-round": "STOP_AFTER_ROUND"}[args.cmd]).touch()
    return 0


if __name__ == "__main__":
    sys.exit(main())
