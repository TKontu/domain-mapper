#!/usr/bin/env python3
"""Lane pre-flight (LR-02): refuse a live lane whose start would lose data or fail on the way.

``scripts/lanes.py start`` calls :func:`preflight` before it spawns anything; a refusal means no
spawn and no record. Checks, each named in the refusal:

- a data path (``RAW_STORE_DIR``, ``LANE_RUN_DIR``, every ``--data-path``) resolves inside the
  lane worktree, which ``git worktree remove`` would delete with its ignored files;
- a declared python module (``--needs-module``) does not import in the lane's interpreter
  (``uv run python -c "import x"`` in the lane worktree);
- a declared service URL (``--needs-url``, e.g. a MinerU endpoint) does not answer (HEAD, then GET,
  short timeout; any HTTP status counts as reachable);
- a planned cloud spend (``--plan-usd``) exceeds the CS-01 ledger headroom: cap
  (``DM_CLOUD_TOTAL_BUDGET_USD``, else legacy ``DM_CLOUD_CUMULATIVE_CAP_USD``, default 25) minus the
  sum of ``cost_usd`` in ``DM_CLOUD_SPEND_LEDGER``, read from the process environment, falling
  back per key to the lane checkout's ``.env`` (only those three keys are read), or
  ``--headroom-usd`` when given.

Standalone use prints ``ok`` or the refusals and exits 0 or 1::

    lane_preflight.py --cwd DIR [--data-path P]... [--needs-module M]... [--needs-url U]...
                      [--plan-usd X [--headroom-usd H]]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CAP_USD = 25.0  # core/config.py DEFAULT_CLOUD_CUMULATIVE_CAP_USD
URL_TIMEOUT_S = 5.0
IMPORT_TIMEOUT_S = 120.0
Check = Callable[..., tuple[bool, str]]


@dataclass
class Spec:
    """What the lane declares it needs; empty means only the data-path check runs."""

    data_paths: list[Path] = field(default_factory=list)
    needs_modules: list[str] = field(default_factory=list)
    needs_urls: list[str] = field(default_factory=list)
    plan_usd: float | None = None
    headroom_usd: float | None = None


@dataclass
class Checks:
    """Seams: tests fake every probe that would run a process or touch the network."""

    import_ok: Callable[[str, Path], tuple[bool, str]]
    url_ok: Callable[[str], tuple[bool, str]]


def _import_ok(module: str, cwd: Path) -> tuple[bool, str]:
    cmd = ["uv", "run", "python", "-c", f"import {module}"]
    try:
        done = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, timeout=IMPORT_TIMEOUT_S
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    lines = (done.stderr or done.stdout).strip().splitlines()
    return done.returncode == 0, lines[-1] if lines else f"rc {done.returncode}"


def _url_ok(url: str) -> tuple[bool, str]:
    last = ""
    for method in ("HEAD", "GET"):
        try:
            with urllib.request.urlopen(  # noqa: S310 - operator-declared service URL
                urllib.request.Request(url, method=method), timeout=URL_TIMEOUT_S
            ) as resp:
                return True, f"HTTP {resp.status}"
        except urllib.error.HTTPError as exc:
            return True, f"HTTP {exc.code}"  # the service answered
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last = str(getattr(exc, "reason", exc))
    return False, last


def default_checks() -> Checks:
    return Checks(import_ok=_import_ok, url_ok=_url_ok)


def _inside(path: Path, tree: Path) -> bool:
    return path == tree or tree in path.parents


LEDGER_KEYS = ("DM_CLOUD_SPEND_LEDGER", "DM_CLOUD_TOTAL_BUDGET_USD", "DM_CLOUD_CUMULATIVE_CAP_USD")


def read_ledger_dotenv(path: Path) -> dict[str, str]:
    """Only the ``LEDGER_KEYS`` from a ``.env`` file; every other line is ignored unseen."""
    found: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return found
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or key not in LEDGER_KEYS:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        found[key] = value
    return found


def ledger_headroom(env: Mapping[str, str], dotenv: Path | None = None) -> tuple[float | None, str]:
    """Cap minus ledger total; None (with the reason) when it cannot be known.

    Each ledger key comes from ``env`` when set there, else from ``dotenv`` (the lane's ``.env``).
    """
    file_values = read_ledger_dotenv(dotenv) if dotenv is not None else {}
    merged: dict[str, str] = {}
    sources: set[str] = set()
    for key in LEDGER_KEYS:
        for origin, values in (("environment", env), (".env", file_values)):
            if (values.get(key) or "").strip():
                merged[key] = values[key]
                sources.add(origin)
                break
    source = " and ".join(s for s in ("environment", ".env") if s in sources)
    env = merged
    ledger = (env.get("DM_CLOUD_SPEND_LEDGER") or "").strip()
    if not ledger:
        return None, (
            "DM_CLOUD_SPEND_LEDGER is not set in the environment or .env; give --headroom-usd"
        )
    raw_cap = (env.get("DM_CLOUD_TOTAL_BUDGET_USD") or "").strip() or (
        env.get("DM_CLOUD_CUMULATIVE_CAP_USD") or ""
    ).strip()
    try:
        cap = float(raw_cap) if raw_cap else DEFAULT_CAP_USD
    except ValueError:
        return None, f"the cloud cap in the {source} is not a number"
    total = 0.0
    try:
        with open(ledger, encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    entry = None
                cost = entry.get("cost_usd") if isinstance(entry, dict) else None
                if (
                    isinstance(cost, bool)
                    or not isinstance(cost, int | float)
                    or not math.isfinite(cost)
                ):
                    return None, f"cloud spend ledger line {number} is malformed"
                total += float(cost)
    except FileNotFoundError:
        pass
    except OSError as exc:
        return None, f"cloud spend ledger unreadable: {exc.strerror}"
    return cap - total, f"{source}: cap {cap:.2f} - spent {total:.2f}"


def preflight(
    cwd: Path,
    spec: Spec,
    *,
    env: Mapping[str, str] | None = None,
    checks: Checks | None = None,
    removable: bool = True,
) -> list[str]:
    """Every reason the lane must not start; empty when it may.

    ``removable=False`` (the lane runs in the main checkout, which cleanup never removes) skips
    the data-path check.
    """
    env = os.environ if env is None else env
    checks = checks or default_checks()
    tree = cwd.resolve()
    reasons: list[str] = []
    named = [(n, env.get(n, "")) for n in ("RAW_STORE_DIR", "LANE_RUN_DIR")]
    named += [("--data-path", str(p)) for p in spec.data_paths]
    for name, value in named if removable else []:
        if not value.strip():
            continue
        path = Path(value.strip())
        path = (path if path.is_absolute() else tree / path).resolve()
        if _inside(path, tree):
            reasons.append(f"data path {name}={path} is inside the lane worktree {tree}")
    for module in spec.needs_modules:
        ok, detail = checks.import_ok(module, tree)
        if not ok:
            reasons.append(f"module {module} does not import in the lane: {detail}")
    for url in spec.needs_urls:
        ok, detail = checks.url_ok(url)
        if not ok:
            reasons.append(f"service {url} is unreachable: {detail}")
    if spec.plan_usd is not None:
        if spec.headroom_usd is not None:
            headroom, basis = spec.headroom_usd, "--headroom-usd"
        else:
            headroom, basis = ledger_headroom(env, tree / ".env")
        if headroom is None:
            reasons.append(f"planned spend {spec.plan_usd:.2f} USD: headroom unknown ({basis})")
        elif spec.plan_usd > headroom:
            reasons.append(
                f"planned spend {spec.plan_usd:.2f} USD exceeds headroom {headroom:.2f} USD"
                f" ({basis})"
            )
    return reasons


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """The pre-flight flags, shared with ``lanes.py start``."""
    parser.add_argument("--data-path", type=Path, action="append", default=[])
    parser.add_argument("--needs-module", action="append", default=[])
    parser.add_argument("--needs-url", action="append", default=[])
    parser.add_argument("--plan-usd", type=float, default=None)
    parser.add_argument("--headroom-usd", type=float, default=None)


def spec_from_args(args: argparse.Namespace) -> Spec:
    return Spec(
        data_paths=list(args.data_path),
        needs_modules=list(args.needs_module),
        needs_urls=list(args.needs_url),
        plan_usd=args.plan_usd,
        headroom_usd=args.headroom_usd,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--cwd", type=Path, required=True, help="the lane worktree")
    add_arguments(parser)
    args = parser.parse_args(argv)
    reasons = preflight(args.cwd, spec_from_args(args))
    for reason in reasons:
        print(f"lane_preflight.py: refused: {reason}", file=sys.stderr)
    if not reasons:
        print("ok")
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
