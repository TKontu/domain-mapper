"""SO-04 option B step 1: the nullable ``basis`` mark on assessment, attribute_value and
market_presence, its writers, the additive migration and the exports; SQLite only."""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.assess import Extraction, Quote
from core.assessment_store import AssessmentRow, current_assessments, record_assessment
from core.attribute_extract import AttributeExtraction, store_attribute_extraction
from core.attribute_store import AttributeValueRow, record_attribute_value
from core.entity_store import Entity
from core.migrate import migrate_additive
from core.presence_store import MarketPresenceRow, record_presence
from core.runs import Base, create_all
from core.scope_pack import Attribute, load_scope_pack
from core.verify import Route
from tests.test_assessment_store import add_run

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
INT_ATTR = Attribute(id="headcount", label="Headcount", type="int")
BASIS_TABLES = ("assessment", "attribute_value", "market_presence")


@pytest.fixture
def engine(tmp_path, monkeypatch) -> Engine:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    engine = create_engine(url)
    create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def add_entity(engine: Engine) -> int:
    scope_id = load_scope_pack(EXAMPLE_SCOPE).scope.id
    with Session(engine) as session, session.begin():
        entity = Entity(
            scope_id=scope_id, name="Acme", primary_domain="acme.example", status="in_scope"
        )
        session.add(entity)
        session.flush()
        return entity.id


def assess(engine: Engine, entity_id: int, run_id: int, basis: str | None = None) -> int:
    return record_assessment(
        engine,
        entity_id=entity_id,
        criterion_id="c1",
        extraction=Extraction(
            status="strong", quotes=(), rationale="x", checks_passed=True, failures=()
        ),
        route=Route("accept", None, "r"),
        rubric_version="1",
        extractor_model="e",
        verifier_model="v",
        run_id=run_id,
        basis=basis,
    )


def stored(engine: Engine, column: sa.ColumnElement[str | None]) -> list[str | None]:
    with engine.connect() as conn:
        return list(conn.execute(sa.select(column)).scalars())


# --- writers -----------------------------------------------------------------------------------


@pytest.mark.parametrize("basis", [None, "stated", "asserted"])
def test_record_assessment_stores_basis(engine, basis) -> None:
    assess(engine, add_entity(engine), add_run(engine), basis)
    assert stored(engine, AssessmentRow.basis) == [basis]
    assert [row.basis for row in current_assessments(engine)] == [basis]


@pytest.mark.parametrize("basis", ["inferred", "guessed", ""])
def test_record_assessment_refuses_inferred_and_unknown(engine, basis) -> None:
    entity_id, run_id = add_entity(engine), add_run(engine)
    with pytest.raises(ValueError, match="basis"):
        assess(engine, entity_id, run_id, basis)
    assert stored(engine, AssessmentRow.basis) == []


def test_record_attribute_value_stores_and_validates_basis(engine) -> None:
    with Session(engine) as session, session.begin():
        record_attribute_value(session, 1, INT_ATTR, 1)
        record_attribute_value(session, 1, INT_ATTR, 2, basis="asserted")
        for bad in ("inferred", "x"):
            with pytest.raises(ValueError, match="basis"):
                record_attribute_value(session, 1, INT_ATTR, 3, basis=bad)
    assert stored(engine, AttributeValueRow.basis) == [None, "asserted"]


def test_store_attribute_extraction_marks_stated(engine) -> None:
    extraction = AttributeExtraction(
        value=5, quotes=(Quote(7, "5 staff", True, "exact", (0, 7)),), checks_passed=True,
        failures=(),
    )  # fmt: skip
    with Session(engine) as session, session.begin():
        store_attribute_extraction(session, 1, INT_ATTR, extraction)
    assert stored(engine, AttributeValueRow.basis) == ["stated"]


def test_record_presence_stores_fills_and_validates_basis(engine) -> None:
    entity_id = add_entity(engine)
    first = record_presence(engine, entity_id, "XA", "hq")
    assert record_presence(engine, entity_id, "XA", "hq", basis="stated") == first
    assert record_presence(engine, entity_id, "XA", "hq", basis="asserted") == first
    with pytest.raises(ValueError, match="basis"):
        record_presence(engine, entity_id, "XB", "hq", basis="inferred")
    assert stored(engine, MarketPresenceRow.basis) == ["stated"]  # NULL filled, then kept


def test_attribute_set_and_presence_set_mark_asserted(engine, tmp_path) -> None:
    entity_id = add_entity(engine)
    runner = CliRunner()
    result = runner.invoke(
        cli.app,
        ["attribute-set", "--scope", str(EXAMPLE_SCOPE), "--entity", str(entity_id),
         "--attribute", "headcount", "--value", "42"],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    result = runner.invoke(
        cli.app,
        ["presence-set", "--scope", str(EXAMPLE_SCOPE), "--entity", str(entity_id),
         "--country", "XA", "--type", "hq"],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert stored(engine, AttributeValueRow.basis) == ["asserted"]
    assert stored(engine, MarketPresenceRow.basis) == ["asserted"]


# --- migration -----------------------------------------------------------------------------------


def test_migration_adds_nullable_basis_to_old_db(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path}/old.sqlite")
    try:
        create_all(engine)
        with engine.begin() as conn:
            for table in BASIS_TABLES:
                conn.execute(sa.text(f"ALTER TABLE {table} DROP COLUMN basis"))
        assert all(
            "basis" not in {c["name"] for c in sa.inspect(engine).get_columns(t)}
            for t in BASIS_TABLES
        )
        run_id = add_run(engine)
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO assessment (entity_id, criterion_id, status, rationale,"
                    " rubric_version, extractor_model, verifier_model, decided_by, route_kind,"
                    " pipeline, run_id, created_at) VALUES (1, 'old', 'weak', 'r', '1', 'x', 'y',"
                    f" 'auto', 'silent', 'flat', {run_id}, '2026-01-01 00:00:00.000000')"
                )
            )
        plan = migrate_additive(engine, Base.metadata)
        assert sorted(s for s in plan.statements if "basis" in s) == [
            f"ALTER TABLE {t} ADD COLUMN basis VARCHAR(16)" for t in BASIS_TABLES
        ]
        assert [row.basis for row in current_assessments(engine)] == [None]
        assess(engine, 1, run_id, "stated")
        assert stored(engine, AssessmentRow.basis) == [None, "stated"]
        assert migrate_additive(engine, Base.metadata).statements == []
    finally:
        engine.dispose()


# --- exports -------------------------------------------------------------------------------------


def test_landscape_export_json_and_csv_show_basis(engine, tmp_path) -> None:
    run_id = add_run(engine)
    assess(engine, 1, run_id)
    assess(engine, 2, run_id, "stated")
    out = tmp_path / "x.json"
    args = ["export", "--scope", str(EXAMPLE_SCOPE), "--out", str(out), "--format"]
    result = CliRunner().invoke(cli.app, [*args, "json"])
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [row["basis"] for row in rows] == [None, "stated"]

    out = tmp_path / "x.csv"
    args[4] = str(out)
    result = CliRunner().invoke(cli.app, [*args, "csv"])
    assert result.exit_code == 0, result.output
    table = list(csv.reader(io.StringIO(out.read_text(encoding="utf-8"), newline="")))
    column = table[0].index("basis")
    assert [row[column] for row in table[1:]] == ["", "stated"]


def test_attributes_export_jsonl_shows_basis(engine, tmp_path) -> None:
    entity_id = add_entity(engine)
    extra = Attribute(id="language_pairs", label="Language pairs", type="int")
    with Session(engine) as session, session.begin():
        record_attribute_value(session, entity_id, INT_ATTR, 1, basis="asserted")
        record_attribute_value(session, entity_id, extra, 2)
    out = tmp_path / "a.jsonl"
    result = CliRunner().invoke(
        cli.app, ["attributes-export", "--scope", str(EXAMPLE_SCOPE), "--out", str(out)]
    )
    assert result.exit_code == 0, result.output
    obj = json.loads(out.read_text(encoding="utf-8"))
    assert obj["basis"] == {"headcount": "asserted", "language_pairs": None}


def test_example_pack_declares_the_exported_attributes() -> None:
    attrs = {a.id for a in load_scope_pack(EXAMPLE_SCOPE).attributes.attributes}
    assert {"headcount", "language_pairs"} <= attrs
