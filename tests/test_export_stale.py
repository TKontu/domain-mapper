"""SA-08: the assessment ``export`` marks cells whose stored criterion text differs from the pack's."""

from __future__ import annotations

import csv
import json

from typer.testing import CliRunner

from app import cli
from tests.test_cli_scores_export import EXAMPLE_SCOPE, add_entity, add_run, add_screen
from tests.test_cli_scores_export import engine  # noqa: F401
from tests.test_scores_export_stale import _add, _criterion, _seed


def _run(out, fmt: str):
    args = ["export", "--scope", EXAMPLE_SCOPE, "--format", fmt, "--out", str(out)]
    return CliRunner().invoke(cli.app, args)


def test_json_marks_only_edited_criterion(engine, tmp_path) -> None:  # noqa: F811
    _seed(engine)
    out = tmp_path / "e.jsonl"
    assert _run(out, "json").exit_code == 0
    rows = {o["criterion_id"]: o for o in map(json.loads, out.read_text().splitlines())}
    assert rows["iso17100"]["criterion_stale"] is True
    assert rows["public_terms"]["criterion_stale"] is False


def test_csv_marks_only_edited_criterion(engine, tmp_path) -> None:  # noqa: F811
    _seed(engine)
    out = tmp_path / "e.csv"
    assert _run(out, "csv").exit_code == 0
    rows = list(csv.DictReader(out.read_text().splitlines()))
    by = {r["criterion_id"]: r for r in rows}
    assert by["iso17100"]["criterion_stale"] == "True"
    assert by["public_terms"]["criterion_stale"] == "False"


def test_unrecorded_hash_not_marked(engine, tmp_path) -> None:  # noqa: F811
    rid = add_run(engine)
    a = add_entity(engine, "alpha")
    add_screen(engine, rid, a, ["agency"])
    _add(engine, rid, a, "iso17100", None)
    assert _criterion("iso17100")
    out = tmp_path / "e.jsonl"
    assert _run(out, "json").exit_code == 0
    assert json.loads(out.read_text())["criterion_stale"] is False
