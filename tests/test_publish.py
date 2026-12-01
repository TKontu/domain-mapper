"""Tests for EV-05 ``landscape publish`` release gate; scopes/_example and tmp_path only."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from app.cli import app
from core.publish import PublishError, build_bundle

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
runner = CliRunner()


def _report(path: Path, criteria: dict[str, str]) -> Path:
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "overall": "pass" if all(v == "release" for v in criteria.values()) else "fail",
                "criteria": {
                    c: {"release": v, "reasons": [] if v == "release" else ["n<10"]}
                    for c, v in criteria.items()
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def _export(path: Path) -> Path:
    rows = [
        {"entity_id": 1, "criterion_id": "a", "release": "release"},
        {"entity_id": 2, "criterion_id": "b", "release": "experimental"},
        {"entity_id": 3, "criterion_id": "c", "release": "ungated"},
        {"entity_id": 4, "criterion_id": "a", "release": "release"},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _run(tmp_path: Path, *extra: str, scope: Path = EXAMPLE, report: Path | None = None):
    rep = (
        report
        if report is not None
        else _report(tmp_path / "gate.json", {"a": "release", "b": "experimental"})
    )
    args = [
        "publish",
        "--scope",
        str(scope),
        "--export",
        str(_export(tmp_path / "export.jsonl")),
        "--gate-report",
        str(rep),
        "--out",
        str(tmp_path / "bundle.json"),
        *extra,
    ]
    return runner.invoke(app, args)


def test_bundle_keeps_release_marks_experimental_drops_ungated(tmp_path: Path) -> None:
    result = _run(tmp_path)
    assert result.exit_code == 0, result.output
    bundle = json.loads((tmp_path / "bundle.json").read_text(encoding="utf-8"))
    rows = bundle["rows"]
    assert [r["entity_id"] for r in rows] == [1, 2, 4]
    assert [r["experimental"] for r in rows] == [False, True, False]
    header = bundle["header"]
    assert header["purpose"] == "internal_evaluation"
    gate = tmp_path / "gate.json"
    assert header["gate_report"]["path"] == str(gate)
    assert header["gate_report"]["sha256"] == hashlib.sha256(gate.read_bytes()).hexdigest()
    assert header["counts"] == {
        "release": {"kept": 2, "dropped": 0},
        "experimental": {"kept": 1, "dropped": 0},
        "ungated": {"kept": 0, "dropped": 1},
    }
    assert header["hide_experimental"] is False


def test_hide_experimental_drops_experimental(tmp_path: Path) -> None:
    result = _run(tmp_path, "--hide-experimental")
    assert result.exit_code == 0, result.output
    bundle = json.loads((tmp_path / "bundle.json").read_text(encoding="utf-8"))
    assert [r["entity_id"] for r in bundle["rows"]] == [1, 4]
    assert bundle["header"]["counts"]["experimental"] == {"kept": 0, "dropped": 1}
    assert bundle["header"]["hide_experimental"] is True


def test_no_purpose_refuses_exit_2(tmp_path: Path) -> None:
    scope = tmp_path / "scope"
    shutil.copytree(EXAMPLE, scope)
    yaml = scope / "scope.yaml"
    yaml.write_text(
        "".join(
            line
            for line in yaml.read_text(encoding="utf-8").splitlines(keepends=True)
            if not line.startswith("purpose:")
        ),
        encoding="utf-8",
    )
    result = _run(tmp_path, scope=scope)
    assert result.exit_code == 2
    assert "purpose" in result.output
    assert not (tmp_path / "bundle.json").exists()


def test_missing_gate_report_exit_1(tmp_path: Path) -> None:
    result = _run(tmp_path, report=tmp_path / "absent.json")
    assert result.exit_code == 1
    assert "absent.json" in result.output
    assert not (tmp_path / "bundle.json").exists()


def test_unreadable_gate_report_exit_1(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    result = _run(tmp_path, report=bad)
    assert result.exit_code == 1
    assert not (tmp_path / "bundle.json").exists()


def test_gate_report_without_criteria_exit_1(tmp_path: Path) -> None:
    result = _run(tmp_path, report=_report(tmp_path / "empty.json", {}))
    assert result.exit_code == 1
    assert "no criterion" in result.output
    assert not (tmp_path / "bundle.json").exists()


def test_build_bundle_rejects_row_without_release(tmp_path: Path) -> None:
    export = tmp_path / "e.jsonl"
    export.write_text(json.dumps({"entity_id": 1}) + "\n", encoding="utf-8")
    gate = _report(tmp_path / "g.json", {"a": "release"})
    with pytest.raises(PublishError, match="release"):
        build_bundle(export, gate, purpose="internal_evaluation", hide_experimental=False)
