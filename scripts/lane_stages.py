#!/usr/bin/env python3
"""Run a lane's named stages in order; stop and exit non-zero at the first failed stage (LR-03).

Usage (normally as the ``--cmd`` of ``scripts/lanes.py start``, which exports LANE_RUN_DIR)::

    LANE_RUN_DIR=/abs/run/dir python3 scripts/lane_stages.py spec.json

``spec.json``::

    {"stages": [
        {"name": "fetch", "cmd": "uv run python ...", "output": "/abs/raw.jsonl"},
        {"name": "parse", "cmd": "...", "input": "/abs/raw.jsonl"},
        {"name": "score", "cmd": "...", "input": "/abs/x.jsonl", "newer_than": "fetch"}
    ]}

Behaviour:

- Refuses to start (exit 2, nothing run) if LANE_RUN_DIR is unset or relative, or if the spec is
  malformed (duplicate names, ``newer_than`` naming a stage that is not earlier or has no
  ``output``).
- Each ``cmd`` runs under ``bash -euo pipefail -c``. Start, end and rc of every stage are
  appended with UTC timestamps to ``$LANE_RUN_DIR/stages.log``.
- A stage's ``input`` must exist and be newer than the run start (default) or than the named
  earlier stage's ``output`` (``newer_than``); otherwise the stage is refused before it runs.
- ``$LANE_RUN_DIR/status`` ends as ``ok`` or ``failed:<stage>:<rc>`` (rc 1 for refused input);
  the script exits 0 only for ``ok``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

STALE_RC = 1


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _validate(spec: Any) -> list[dict[str, str]]:
    if not isinstance(spec, dict) or not isinstance(spec.get("stages"), list):
        raise ValueError("spec must be an object with a 'stages' list")
    stages: list[dict[str, str]] = spec["stages"]
    if not stages:
        raise ValueError("spec has no stages")
    seen: dict[str, dict[str, str]] = {}
    for stage in stages:
        if not isinstance(stage, dict):
            raise ValueError(f"stage entry must be an object: {stage!r}")
        name, cmd = stage.get("name"), stage.get("cmd")
        if not isinstance(name, str) or not name or not isinstance(cmd, str) or not cmd:
            raise ValueError(f"stage needs non-empty 'name' and 'cmd': {stage!r}")
        if name in seen:
            raise ValueError(f"duplicate stage name {name!r}")
        for field in ("input", "output", "newer_than"):
            if field in stage and not isinstance(stage[field], str):
                raise ValueError(f"stage {name!r}: {field!r} must be a string")
        prior = stage.get("newer_than")
        if prior is not None:
            if "input" not in stage:
                raise ValueError(f"stage {name!r}: 'newer_than' needs 'input'")
            if prior not in seen or "output" not in seen[prior]:
                raise ValueError(
                    f"stage {name!r}: newer_than {prior!r} is not an earlier stage with 'output'"
                )
        seen[name] = stage
    return stages


def _stale_reason(
    stage: dict[str, str], by_name: dict[str, dict[str, str]], start_ns: int
) -> str | None:
    if "input" not in stage:
        return None
    path = Path(stage["input"])
    if not path.is_file():
        return f"input missing: {path}"
    prior = stage.get("newer_than")
    if prior is None:
        floor, what = start_ns, "run start"
    else:
        ref = Path(by_name[prior]["output"])
        if not ref.is_file():
            return f"output of {prior} missing: {ref}"
        floor, what = ref.stat().st_mtime_ns, f"output of {prior}"
    if path.stat().st_mtime_ns < floor:
        return f"stale input {path}: older than {what}"
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: lane_stages.py SPEC.json", file=sys.stderr)
        return 2
    raw = os.environ.get("LANE_RUN_DIR", "")
    if not raw or not Path(raw).is_absolute():
        print(f"LANE_RUN_DIR must be set to an absolute path (got {raw!r})", file=sys.stderr)
        return 2
    try:
        stages = _validate(json.loads(Path(argv[0]).read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        print(f"bad spec: {exc}", file=sys.stderr)
        return 2
    run_dir = Path(raw)
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path, status_path = run_dir / "stages.log", run_dir / "status"
    # Run start is a file mtime so it shares the clock that stamps stage outputs.
    marker = run_dir / "run-start"
    marker.write_text(_now() + "\n", encoding="utf-8")
    start_ns = marker.stat().st_mtime_ns
    status_path.write_text("running\n", encoding="utf-8")
    by_name = {s["name"]: s for s in stages}

    with log_path.open("a", encoding="utf-8") as log:

        def note(line: str) -> None:
            log.write(f"{_now()} {line}\n")
            log.flush()

        note(f"run start stages={len(stages)}")
        for stage in stages:
            name = stage["name"]
            reason = _stale_reason(stage, by_name, start_ns)
            if reason is not None:
                note(f"refused {name}: {reason}")
                status_path.write_text(f"failed:{name}:{STALE_RC}\n", encoding="utf-8")
                print(f"stage {name} refused: {reason}", file=sys.stderr)
                return STALE_RC
            note(f"start {name}")
            rc = subprocess.run(["bash", "-euo", "pipefail", "-c", stage["cmd"]]).returncode
            note(f"end {name} rc={rc}")
            if rc != 0:
                status_path.write_text(f"failed:{name}:{rc}\n", encoding="utf-8")
                print(f"stage {name} failed rc={rc}", file=sys.stderr)
                return rc if 0 < rc < 256 else 1
        note("run ok")
    status_path.write_text("ok\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
