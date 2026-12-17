"""CV-04b: additive migration of a pre-CV-04 database (missing tables and nullable columns)."""

from __future__ import annotations

import os
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

import core.attribute_store  # noqa: F401 - registers attribute_value (evidence FK)
import core.brief_store  # noqa: F401 - registers entity_brief/offering on Base
from core.assess import Quote
from core.assessment_store import AssessmentRow as AR
from core.assessment_store import current_assessments
from core.llm_calls import LlmCall
from core.migrate import MigrationRefused, migrate_additive, plan_additive
from core.runs import Base, create_all
from core.screen_store import ScreenResultRow
from core.snapshot_store import SnapshotRow, latest_snapshot_ids
from core.verify import Route
from tests.test_assessment_store import CRIT, add_entity, add_run, extraction, record

CV04_TABLES = {"entity_brief", "offering", "assessment", "evidence"}

PRE_CV04_DDL = (
    """CREATE TABLE assessment (
        id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL, criterion_id VARCHAR(128) NOT NULL,
        status VARCHAR(64) NOT NULL, confidence FLOAT, rationale TEXT NOT NULL,
        rubric_version VARCHAR(64) NOT NULL, extractor_model VARCHAR(128) NOT NULL,
        verifier_model VARCHAR(128) NOT NULL, decided_by VARCHAR(16) NOT NULL,
        route_kind VARCHAR(16) NOT NULL, run_id INTEGER NOT NULL REFERENCES run(id),
        created_at DATETIME NOT NULL)""",
    """CREATE TABLE evidence (
        id INTEGER PRIMARY KEY, assessment_id INTEGER REFERENCES assessment(id),
        attribute_value_id INTEGER REFERENCES attribute_value(id), chunk_id INTEGER NOT NULL,
        quote TEXT NOT NULL, grounded BOOLEAN NOT NULL)""",
    """INSERT INTO assessment (entity_id, criterion_id, status, rationale, rubric_version,
        extractor_model, verifier_model, decided_by, route_kind, run_id, created_at)
        VALUES (1, 'old', 'weak', 'r', '0.0.1', 'x', 'y', 'auto', 'silent', 1,
        '2026-01-01 00:00:00.000000')""",
)


def pre_cv04_engine(path) -> sa.Engine:
    engine = sa.create_engine(f"sqlite:///{path}/old.sqlite")
    old = [t for t in Base.metadata.sorted_tables if t.name not in CV04_TABLES]
    Base.metadata.create_all(engine, tables=old)
    with engine.begin() as conn:
        for ddl in PRE_CV04_DDL:
            conn.execute(sa.text(ddl))
    return engine


def columns(engine, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(engine).get_columns(table)}


def test_pre_cv04_db_is_migrated_and_usable(tmp_path) -> None:
    engine = pre_cv04_engine(tmp_path)
    try:
        add_run(engine)
        plan = migrate_additive(engine)
        added = {stmt.split(" ADD COLUMN ")[1].split()[0] for stmt in plan.statements}
        # The CV-04 columns; later models may add more (the helper is generic over the ORM).
        assert {"abstain_reason", "pipeline", "entity_brief_id", "offering_row_id"} <= added
        assert {"entity_brief", "offering"} <= set(sa.inspect(engine).get_table_names())
        assert {"abstain_reason", "pipeline", "entity_brief_id"} <= columns(engine, "assessment")
        assert "offering_row_id" in columns(engine, "evidence")
        indexes = {i["name"] for i in sa.inspect(engine).get_indexes("assessment")}
        assert "ix_assessment_entity_brief_id" in indexes

        entity_id = add_entity(engine)
        quote = Quote(chunk_id=1, text="q", grounded=True, method="exact", span=(0, 1))
        record(engine, entity_id, 1, extraction(quote), Route("accept", "high", "ok"))
        rows = {r.criterion_id: r for r in current_assessments(engine)}
        assert set(rows) == {"old", CRIT}
        assert len(rows[CRIT].evidence) == 1
        with Session(engine) as session:
            pipelines = dict(session.execute(sa.select(AR.criterion_id, AR.pipeline)).all())
        assert pipelines == {"old": "flat", CRIT: "flat"}  # pre-CV-04 NULL reads as flat
    finally:
        engine.dispose()


def test_second_run_is_a_no_op(tmp_path) -> None:
    engine = pre_cv04_engine(tmp_path)
    try:
        migrate_additive(engine)
        assert migrate_additive(engine).statements == []
    finally:
        engine.dispose()


def test_fresh_db_issues_no_alter(tmp_path) -> None:
    engine = sa.create_engine(f"sqlite:///{tmp_path}/fresh.sqlite")
    try:
        assert migrate_additive(engine).statements == []
    finally:
        engine.dispose()


def test_missing_not_null_column_without_default_is_refused(tmp_path) -> None:
    engine = sa.create_engine(f"sqlite:///{tmp_path}/nn.sqlite")
    md = sa.MetaData()
    sa.Table("t", md, sa.Column("id", sa.Integer, primary_key=True))
    md.create_all(engine)
    md2 = sa.MetaData()
    sa.Table(
        "t",
        md2,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("must", sa.Integer, nullable=False),
        sa.Column("ok", sa.Integer, nullable=True),
    )
    try:
        assert plan_additive(engine, md2).refused == ["t.must"]
        with pytest.raises(MigrationRefused, match="t.must"):
            migrate_additive(engine, md2)
        assert columns(engine, "t") == {"id"}  # nothing added before the refusal
    finally:
        engine.dispose()


POSTGRES_URL = os.environ.get("DM_TEST_DATABASE_URL")


@pytest.mark.skipif(
    not POSTGRES_URL, reason="DM_TEST_DATABASE_URL is not set; PostgreSQL path not exercised"
)
def test_postgres_second_run_is_a_no_op() -> None:
    assert POSTGRES_URL is not None
    pg = sa.create_engine(POSTGRES_URL)
    try:
        migrate_additive(pg)
        assert migrate_additive(pg).statements == []
    finally:
        pg.dispose()


def test_entity_brief_digest_cap_added_to_old_db(tmp_path) -> None:
    """BO-15: an entity_brief table from before digest_cap gains the nullable column."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(sa.text("ALTER TABLE entity_brief DROP COLUMN digest_cap"))
        assert "digest_cap" not in columns(engine, "entity_brief")
        plan = migrate_additive(engine)
        assert any("entity_brief" in s and "digest_cap" in s for s in plan.statements)
        assert "digest_cap" in columns(engine, "entity_brief")
    finally:
        engine.dispose()


def test_snapshot_parsed_chunks_added_to_old_db(tmp_path) -> None:
    """CR-346: old snapshot rows read NULL (unknown), so the newest is still the current one."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(sa.text("ALTER TABLE snapshot DROP COLUMN parsed_chunks"))
            for day in (1, 2):
                conn.execute(
                    sa.text(
                        "INSERT INTO snapshot (id, entity_id, url, final_url, content_type, sha256,"
                        " fetched_at, source_kind) VALUES (:d, 1, 'https://example.com/',"
                        " 'https://example.com/', 'text/html', 'x', :at, 'web')"
                    ),
                    {"d": day, "at": f"2026-01-0{day} 00:00:00.000000"},
                )
            conn.execute(
                sa.text(
                    "INSERT INTO chunk (snapshot_id, seq, text, heading_path, char_start, char_end)"
                    " VALUES (1, 0, 'old', '[]', 0, 3)"
                )
            )
        create_all(engine)
        assert "parsed_chunks" in columns(engine, "snapshot")
        with engine.connect() as conn:
            assert conn.scalars(sa.select(SnapshotRow.parsed_chunks)).all() == [None, None]
            assert conn.scalars(latest_snapshot_ids(1)).all() == [2]
    finally:
        engine.dispose()


def test_llm_call_prompt_bytes_added_to_old_db(tmp_path) -> None:
    """BG-03: an llm_call table from before prompt_bytes gains it; old rows read NULL."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    try:
        Base.metadata.create_all(engine)
        add_run(engine)
        with engine.begin() as conn:
            conn.execute(sa.text("ALTER TABLE llm_call DROP COLUMN prompt_bytes"))
            conn.execute(
                sa.text(
                    "INSERT INTO llm_call (run_id, model, purpose, prompt_hash, tokens_in,"
                    " tokens_out, cost, latency_ms, cache_hit, status, created_at) VALUES"
                    " (1, 'm', 'p', 'h', 1, 1, 0, 0, 0, 'ok', '2026-01-01 00:00:00.000000')"
                )
            )
        plan = migrate_additive(engine)
        assert any("llm_call" in s and "prompt_bytes" in s for s in plan.statements)
        with Session(engine) as session:
            assert session.scalars(sa.select(LlmCall.prompt_bytes)).all() == [None]
        assert migrate_additive(engine).statements == []
    finally:
        engine.dispose()


def test_screen_result_enough_text_added_to_old_db(tmp_path) -> None:
    """SC-06: a screen_result table from before enough_text gains it; old rows read NULL."""
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    try:
        Base.metadata.create_all(engine)
        add_run(engine)
        with engine.begin() as conn:
            conn.execute(sa.text("ALTER TABLE screen_result DROP COLUMN enough_text"))
            conn.execute(
                sa.text(
                    "INSERT INTO screen_result (entity_id, run_id, in_scope, segments, confidence,"
                    " reason, borderline, created_at) VALUES"
                    " (1, 1, 0, '[]', 0.9, 'r', 0, '2026-01-01 00:00:00.000000')"
                )
            )
        plan = migrate_additive(engine)
        assert any("screen_result" in s and "enough_text" in s for s in plan.statements)
        with Session(engine) as session:
            row = session.scalars(sa.select(ScreenResultRow)).one()
            assert (row.enough_text, row.in_scope, row.confidence) == (None, False, 0.9)
        assert migrate_additive(engine).statements == []
    finally:
        engine.dispose()


def test_shorter_varchar_is_widened_on_postgres_not_sqlite() -> None:
    from sqlalchemy.dialects import postgresql, sqlite

    from core.migrate import widen_statements

    md = sa.MetaData()
    table = sa.Table("support_check", md, sa.Column("decided_by", sa.String(128)))
    reflected = {"decided_by": {"name": "decided_by", "type": sa.String(16)}}
    stmts = widen_statements(postgresql.dialect(), table, reflected)
    assert stmts == ["ALTER TABLE support_check ALTER COLUMN decided_by TYPE VARCHAR(128)"]
    assert widen_statements(sqlite.dialect(), table, reflected) == []
    same = {"decided_by": {"name": "decided_by", "type": sa.String(128)}}
    assert widen_statements(postgresql.dialect(), table, same) == []


@pytest.mark.parametrize("bad_dialect", [None, "postgresql", 123, object()])
def test_widen_statements_rejects_invalid_dialect(bad_dialect: Any) -> None:
    from core.migrate import widen_statements

    md = sa.MetaData()
    table = sa.Table("t", md, sa.Column("name", sa.String(128)))
    with pytest.raises(ValueError, match="dialect"):
        widen_statements(bad_dialect, table, {})


@pytest.mark.parametrize("bad_table", [None, "t", 123, object()])
def test_widen_statements_rejects_invalid_table_for_both_dialects(bad_table: Any) -> None:
    from sqlalchemy.dialects import postgresql, sqlite

    from core.migrate import widen_statements

    for dialect in (postgresql.dialect(), sqlite.dialect()):
        with pytest.raises(ValueError, match="table"):
            widen_statements(dialect, bad_table, {})


@pytest.mark.parametrize("bad_reflected", [None, "bad", 123, [("name", {})]])
def test_widen_statements_rejects_invalid_reflected_for_both_dialects(bad_reflected: Any) -> None:
    from sqlalchemy.dialects import postgresql, sqlite

    from core.migrate import widen_statements

    md = sa.MetaData()
    table = sa.Table("t", md, sa.Column("name", sa.String(128)))
    for dialect in (postgresql.dialect(), sqlite.dialect()):
        with pytest.raises(ValueError, match="reflected"):
            widen_statements(dialect, table, bad_reflected)


@pytest.mark.parametrize("bad_engine", [None, "sqlite:///:memory:", 123, object()])
def test_plan_additive_rejects_invalid_engine_before_inspect(monkeypatch, bad_engine: Any) -> None:
    def _fail_inspect(_obj: Any) -> Any:
        raise AssertionError("sa.inspect must not be called")

    monkeypatch.setattr(sa, "inspect", _fail_inspect)
    with pytest.raises(ValueError, match="engine"):
        plan_additive(bad_engine)


@pytest.mark.parametrize("bad_metadata", ["bad", 123, object(), sa.Table("t", sa.MetaData())])
def test_plan_additive_rejects_invalid_metadata_before_inspect(
    monkeypatch, bad_metadata: Any
) -> None:
    eng = sa.create_engine("sqlite:///:memory:")

    def _fail_inspect(_obj: Any) -> Any:
        raise AssertionError("sa.inspect must not be called")

    monkeypatch.setattr(sa, "inspect", _fail_inspect)
    try:
        with pytest.raises(ValueError, match="metadata"):
            plan_additive(eng, bad_metadata)
    finally:
        eng.dispose()


@pytest.mark.parametrize("bad_engine", [None, "sqlite:///:memory:", 123, object()])
def test_migrate_additive_rejects_invalid_engine_before_create_all(
    monkeypatch, bad_engine: Any
) -> None:
    def _fail_create_all(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("create_all must not be called")

    monkeypatch.setattr(Base.metadata, "create_all", _fail_create_all)
    with pytest.raises(ValueError, match="engine"):
        migrate_additive(bad_engine)


@pytest.mark.parametrize("bad_metadata", ["bad", 123, object(), sa.Table("t", sa.MetaData())])
def test_migrate_additive_rejects_invalid_metadata_before_db(
    monkeypatch, bad_metadata: Any
) -> None:
    eng = sa.create_engine("sqlite:///:memory:")

    def _fail_inspect(_obj: Any) -> Any:
        raise AssertionError("sa.inspect must not be called")

    monkeypatch.setattr(sa, "inspect", _fail_inspect)
    try:
        with pytest.raises(ValueError, match="metadata"):
            migrate_additive(eng, bad_metadata)
    finally:
        eng.dispose()
