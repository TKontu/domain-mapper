"""LR-03: the lane stage launcher stops at the first failed stage and refuses stale input."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "lane_stages.py"


def _run(
    spec: dict[str, Any], run_dir: str | Path | None, tmp_path: Path
) -> subprocess.CompletedProcess[str]:
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "LANE_RUN_DIR"}
    if run_dir is not None:
        env["LANE_RUN_DIR"] = str(run_dir)
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(spec_path)],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )


def _stage(name: str, cmd: str, **extra: str) -> dict[str, str]:
    return {"name": name, "cmd": cmd, **extra}


def _status(run_dir: Path) -> str:
    return (run_dir / "status").read_text(encoding="utf-8").strip()


def test_failing_middle_stage_stops_run(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    marker = tmp_path / "third-ran"
    spec = {
        "stages": [
            _stage("fetch", "true"),
            _stage("parse", "exit 3"),
            _stage("score", f"touch {marker}"),
        ]
    }
    proc = _run(spec, run_dir, tmp_path)
    assert proc.returncode != 0
    assert not marker.exists()
    assert _status(run_dir) == "failed:parse:3"
    log = (run_dir / "stages.log").read_text(encoding="utf-8")
    assert "start fetch" in log and "end fetch rc=0" in log
    assert "end parse rc=3" in log
    assert "score" not in log


def test_all_stages_pass(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    spec = {"stages": [_stage("a", "true"), _stage("b", "echo hi")]}
    proc = _run(spec, run_dir, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert _status(run_dir) == "ok"
    log = (run_dir / "stages.log").read_text(encoding="utf-8")
    assert "end b rc=0" in log
    assert "Z " in log  # UTC timestamps


def test_pipeline_failure_inside_stage_counts(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    proc = _run({"stages": [_stage("p", "false | cat")]}, run_dir, tmp_path)
    assert proc.returncode != 0
    assert _status(run_dir) == "failed:p:1"


def test_stale_input_older_than_run_start_refused(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    stale = tmp_path / "old.jsonl"
    stale.write_text("x")
    os.utime(stale, (1_000_000, 1_000_000))
    marker = tmp_path / "ran"
    spec = {"stages": [_stage("parse", f"touch {marker}", input=str(stale))]}
    proc = _run(spec, run_dir, tmp_path)
    assert proc.returncode != 0
    assert not marker.exists()
    assert _status(run_dir).startswith("failed:parse:")
    assert "stale" in (run_dir / "stages.log").read_text(encoding="utf-8")


def test_missing_input_refused(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    spec = {"stages": [_stage("parse", "true", input=str(tmp_path / "nope"))]}
    proc = _run(spec, run_dir, tmp_path)
    assert proc.returncode != 0
    assert _status(run_dir).startswith("failed:parse:")


def test_input_fresh_from_this_run_accepted(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    out = tmp_path / "out.jsonl"
    spec = {
        "stages": [
            _stage("fetch", f"touch {out}", output=str(out)),
            _stage("parse", "true", input=str(out)),
        ]
    }
    proc = _run(spec, run_dir, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert _status(run_dir) == "ok"


def test_input_older_than_named_stage_output_refused(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    other = tmp_path / "other.jsonl"
    other.write_text("x")
    os.utime(other, (1_000_000, 1_000_000))
    out = tmp_path / "out.jsonl"
    marker = tmp_path / "ran"
    spec = {
        "stages": [
            _stage("fetch", f"touch {out}", output=str(out)),
            _stage("parse", f"touch {marker}", input=str(other), newer_than="fetch"),
        ]
    }
    proc = _run(spec, run_dir, tmp_path)
    assert proc.returncode != 0
    assert not marker.exists()
    assert _status(run_dir).startswith("failed:parse:")


def test_newer_than_unknown_stage_rejected_before_any_stage(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    marker = tmp_path / "ran"
    spec = {
        "stages": [
            _stage("a", f"touch {marker}"),
            _stage("b", "true", input="x", newer_than="later"),
        ]
    }
    proc = _run(spec, run_dir, tmp_path)
    assert proc.returncode != 0
    assert not marker.exists()


def test_relative_run_dir_refused(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    proc = _run({"stages": [_stage("a", f"touch {marker}")]}, "rel/run", tmp_path)
    assert proc.returncode != 0
    assert not marker.exists()
    assert "LANE_RUN_DIR" in proc.stderr
    assert not (tmp_path / "rel").exists()


def test_unset_run_dir_refused(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    proc = _run({"stages": [_stage("a", f"touch {marker}")]}, None, tmp_path)
    assert proc.returncode != 0
    assert not marker.exists()
    assert "LANE_RUN_DIR" in proc.stderr


def test_non_object_stage_entry_rejected_before_any_stage(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    marker = tmp_path / "ran"
    spec = {"stages": [_stage("a", f"touch {marker}"), "x"]}
    result = _run(spec, run_dir, tmp_path)
    assert result.returncode == 2
    assert "Traceback" not in result.stderr
    assert "stage" in result.stderr
    assert not marker.exists()


def test_non_string_input_or_output_rejected(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    for field in ("input", "output"):
        spec = {"stages": [{"name": "a", "cmd": f"touch {marker}", field: 1}]}
        result = _run(spec, tmp_path / f"run-{field}", tmp_path)
        assert result.returncode == 2, field
        assert "Traceback" not in result.stderr
        assert field in result.stderr
        assert not marker.exists()
