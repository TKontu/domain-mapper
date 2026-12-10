"""Tests for XP-307: ``abstain_reason`` in ``export``, ``entity_status`` in ``scores-export``."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.assess import Extraction
from core.assessment_store import iter_current_assessments, record_assessment
from core.entity_store import Entity
from core.verify import Route
from tests._fact_free_scope import fact_free_example
from tests.test_cli_scores_export import (  # noqa: F401  (engine is a fixture)
    EXAMPLE_SCOPE,
    VERSION,
    add,
    add_entity,
    add_run,
    add_screen,
    engine,
)


def _seed(engine) -> None:  # noqa: ANN001, F811
    rid = add_run(engine)
    add(engine, rid, 1, "iso17100", "strong")  # flat: no reason stored
    record_assessment(
        engine,
        entity_id=1,
        criterion_id="public_terms",
        extraction=Extraction("silent", (), "r", True, ()),
        route=Route("silent", None, "r"),
        rubric_version=VERSION,
        extractor_model="e",
        verifier_model="v",
        run_id=rid,
        pipeline="staged",
        abstain_reason="not_addressed",
    )


def _scope(command: str) -> str:
    """CE-03: ``export`` columns are pinned on the example pack without attributes."""
    return fact_free_example() if command == "export" else EXAMPLE_SCOPE


def _run(command: str, out: Path, *args: str) -> None:
    result = CliRunner().invoke(
        cli.app, [command, "--scope", _scope(command), "--out", str(out), *args]
    )
    assert result.exit_code == 0, result.output


def test_current_view_carries_the_reason_in_the_same_queries(engine) -> None:  # noqa: F811
    _seed(engine)
    statements: list[str] = []
    sa.event.listen(
        engine, "before_cursor_execute", lambda c, cur, stmt, *rest: statements.append(stmt)
    )
    rows = list(iter_current_assessments(engine))
    assert [r.abstain_reason for r in rows] == [None, "not_addressed"]
    assert len(statements) == 2  # one batch of rows plus its evidence, as before


def test_export_json_key(engine, tmp_path) -> None:  # noqa: F811
    _seed(engine)
    out = tmp_path / "e.jsonl"
    _run("export", out, "--format", "json")
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [r["abstain_reason"] for r in rows] == [None, "not_addressed"]
    assert list(rows[0])[-12:-5] == [
        "evidence",
        "abstain_reason",
        "precap_status",
        "cap_reason",
        "basis",
        "cell_state",
        "receipt",
    ]  # earlier keys kept


def test_export_csv_column(engine, tmp_path) -> None:  # noqa: F811
    _seed(engine)
    out = tmp_path / "e.csv"
    _run("export", out, "--format", "csv")
    with out.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [r["abstain_reason"] for r in rows] == ["", "not_addressed"]
    assert list(rows[0])[-21:-17] == ["abstain_reason", "evidence_tiers", "basis", "cell_state"]


@pytest.mark.parametrize("status", ["in_scope", "out_of_scope", "borderline"])
def test_scores_export_jsonl_carries_stored_entity_status(
    engine,  # noqa: F811
    tmp_path,
    status,
) -> None:
    rid = add_run(engine)
    entity = add_entity(engine, "alpha")
    add_screen(engine, rid, entity, ["agency"])
    with Session(engine) as session, session.begin():
        session.execute(sa.update(Entity).values(status=status))
    out = tmp_path / "s.jsonl"
    _run("scores-export", out)
    (line,) = out.read_text(encoding="utf-8").splitlines()
    assert json.loads(line)["entity_status"] == status
    _run("scores-export", tmp_path / "s.csv", "--format", "csv")
    assert "entity_status" not in (tmp_path / "s.csv").read_text(encoding="utf-8")
