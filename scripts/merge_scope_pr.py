#!/usr/bin/env python3
"""Merge one reviewed PR in a local private scope checkout under scopes/<name>/.

Usage: python3 scripts/merge_scope_pr.py --scope SCOPE_DIR PR --head FULL_REVIEWED_SHA

Keeps raw `gh pr merge` denied everywhere (both Claude and agy) while giving planners a safe,
guarded merge path for private scope repositories without naming any scope in tracked files (D-003).
The target GitHub repo is derived from `scopes/<SCOPE_DIR>`'s git `origin` remote and is refused if
it matches the main repository. Checks OPEN, not draft, MERGEABLE, target branch, exact 40-char
reviewed head (--match-head-commit), and no failed CI checks, then re-reads the PR to confirm
MERGED. Leaves the head branch in place so active worktrees are not disturbed.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCOPES_DIR = ROOT / "scopes"
FAILED_CI = {"FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED"}
REPO_RE = re.compile(r"(?:github\.com[:/])([^/\s]+/[^/\s]+?)(?:\.git)?/?$")
Run = Callable[[Sequence[str]], tuple[int, str]]


def _run(cmd: Sequence[str]) -> tuple[int, str]:
    done = subprocess.run(list(cmd), capture_output=True, text=True, timeout=120, cwd=ROOT)
    return done.returncode, (done.stdout + done.stderr).strip()


def parse_github_repo(url: str) -> str | None:
    match = REPO_RE.search(url.strip())
    return match.group(1) if match else None


def origin_repo(repo_dir: Path, run: Run) -> str:
    rc, out = run(["git", "-C", str(repo_dir), "remote", "get-url", "origin"])
    if rc or not out.strip():
        raise RuntimeError(f"cannot read git origin in {repo_dir}: {out[:300]}")
    slug = parse_github_repo(out)
    if not slug:
        raise RuntimeError(f"origin in {repo_dir} is not a GitHub URL: {out.strip()}")
    return slug


def resolve_scope_repo(
    scope: str, *, run: Run, root: Path = ROOT, scopes_dir: Path = SCOPES_DIR
) -> str:
    if not scope or "/" in scope or "\\" in scope or scope in (".", "..", "_example"):
        raise ValueError(f"invalid scope directory name: {scope!r}")
    scope_path = scopes_dir / scope
    if not (scope_path / ".git").exists():
        raise ValueError(f"scope checkout not found (no .git): {scope_path}")
    scope_slug = origin_repo(scope_path, run)
    main_slug = origin_repo(root, run)
    if scope_slug.casefold() == main_slug.casefold():
        raise ValueError(
            f"refusing: scope {scope!r} points to main repo {main_slug}; use scripts/merge_guard.py"
        )
    return scope_slug


def view(pr: int, repo: str, run: Run) -> dict:
    fields = "state,isDraft,mergeable,headRefOid,baseRefName,statusCheckRollup"
    rc, out = run(["gh", "pr", "view", str(pr), "-R", repo, "--json", fields])
    if rc:
        raise RuntimeError(f"gh pr view {pr} -R {repo} failed: {out[:300]}")
    return json.loads(out)


def problems(record: dict, head: str, branch: str) -> list[str]:
    found = []
    if record.get("state") != "OPEN":
        found.append(f"state is {record.get('state')}, not OPEN")
    if record.get("isDraft"):
        found.append("PR is a draft")
    if record.get("mergeable") != "MERGEABLE":
        found.append(f"mergeable is {record.get('mergeable')}")
    if record.get("baseRefName") != branch:
        found.append(f"base is {record.get('baseRefName')}, not {branch}")
    if record.get("headRefOid") != head:
        found.append(f"head is {record.get('headRefOid')}, not the reviewed {head}")
    for entry in record.get("statusCheckRollup") or []:
        if entry.get("__typename") == "StatusContext" or "state" in entry:
            outcome = (entry.get("state") or "").upper()
            name = entry.get("context")
            bad = outcome in {"FAILURE", "ERROR"}
        else:
            outcome = (entry.get("conclusion") or "").upper()
            name = entry.get("name")
            bad = outcome in FAILED_CI
        if bad:
            found.append(f"CI check {name} concluded {outcome}")
    return found


def merge_scope(
    scope: str,
    pr: int,
    head: str,
    *,
    branch: str = "main",
    dry_run: bool = False,
    run: Run = _run,
    root: Path = ROOT,
    scopes_dir: Path = SCOPES_DIR,
) -> int:
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        print("refusing: --head must be the full 40-character reviewed SHA", file=sys.stderr)
        return 2
    try:
        repo = resolve_scope_repo(scope, run=run, root=root, scopes_dir=scopes_dir)
    except (ValueError, RuntimeError) as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        return 1
    record = view(pr, repo, run)
    found = problems(record, head, branch)
    if found:
        for problem in found:
            print(f"refusing {repo}#{pr}: {problem}", file=sys.stderr)
        return 1
    if dry_run:
        print(f"dry-run ok: would merge {repo}#{pr} at reviewed head {head}")
        return 0
    rc, out = run(
        ["gh", "pr", "merge", str(pr), "-R", repo, "--merge", "--match-head-commit", head]
    )
    if rc:
        print(f"gh pr merge {repo}#{pr} failed: {out[:300]}", file=sys.stderr)
        return 1
    state = view(pr, repo, run).get("state")
    if state != "MERGED":
        print(f"{repo}#{pr} state is {state} after merge; not merged", file=sys.stderr)
        return 1
    print(f"merged {repo}#{pr} at reviewed head {head}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pr", type=int)
    parser.add_argument("--scope", required=True, help="directory name under scopes/")
    parser.add_argument("--head", required=True, help="full 40-character reviewed head SHA")
    parser.add_argument("--branch", default="main", help="expected base branch (default: main)")
    parser.add_argument("--dry-run", action="store_true", help="validate without merging")
    args = parser.parse_args(argv)
    return merge_scope(args.scope, args.pr, args.head, branch=args.branch, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
