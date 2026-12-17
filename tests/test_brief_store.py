"""Tests for core.brief_store (CV-04): append-only entity briefs and offering inventory."""

from __future__ import annotations

import inspect
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import core.brief_store as brief_store
from core.assess import Extraction
from core.assessment_store import (
    PIPELINE_FLAT,
    AssessmentRow,
    EvidenceRow,
    record_assessment,
)
from core.brief_store import (
    BriefInput,
    EntityBriefRow,
    OfferingInput,
    OfferingRow,
    current_briefs,
    record_entity_brief,
)
from core.runs import Run, create_all
from core.verify import Route

SILENT = Extraction(status="silent", quotes=(), rationale="r", checks_passed=True, failures=())
SILENT_ROUTE = Route(kind="silent", confidence=None, reason="silent")


@pytest.fixture
def engine(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path}/dm.sqlite")
    create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def add_run(engine) -> int:
    with Session(engine) as session, session.begin():
        run = Run(stage="understand")
        session.add(run)
        session.flush()
        return run.id


def brief(entity_id: int, run_id: int, summary: str = "A translator", **kw) -> BriefInput:
    base = dict(
        entity_id=entity_id,
        digest_sha256="a" * 64,
        summary=summary,
        roles_json='["provider"]',
        customers="b2b",
        site_kind="company",
        coverage_json='{"pages": 3}',
        path="long",
        model="m1",
        prompt_version="p1",
        run_id=run_id,
    )
    base.update(kw)
    return BriefInput(**base)


def offering(offering_id: str, relation: str = "self_delivered") -> OfferingInput:
    return OfferingInput(
        offering_id=offering_id,
        label=offering_id.replace("_", " "),
        relation=relation,
        confidence="high",
        markers_json="[]",
        verifier_json="{}",
    )


def write(engine, b: BriefInput, offs) -> int:
    with Session(engine) as session:
        return record_entity_brief(session, b, offs)


def test_round_trip_brief_with_two_offerings(engine):
    run_id = add_run(engine)
    brief_id = write(
        engine, brief(7, run_id), [offering("certified_translation"), offering("dtp", "resold")]
    )
    (current,) = list(current_briefs(engine))
    assert current.id == brief_id
    assert current.entity_id == 7
    assert current.summary == "A translator"
    assert current.path == "long"
    assert current.created_at.tzinfo is not None
    assert [(o.offering_id, o.relation) for o in current.offerings] == [
        ("certified_translation", "self_delivered"),
        ("dtp", "resold"),
    ]
    with Session(engine) as session:
        rows = session.scalars(sa.select(OfferingRow)).all()
    assert {r.entity_brief_id for r in rows} == {brief_id}
    assert {r.entity_id for r in rows} == {7}


def test_second_brief_supersedes_first_and_keeps_history(engine):
    run_id = add_run(engine)
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    first = write(engine, brief(7, run_id, "old", created_at=t0), [offering("a")])
    second = write(
        engine, brief(7, run_id, "new", created_at=t0 + timedelta(days=1)), [offering("b")]
    )
    (current,) = list(current_briefs(engine))
    assert current.id == second != first
    assert current.summary == "new"
    assert [o.offering_id for o in current.offerings] == ["b"]
    with Session(engine) as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(EntityBriefRow)) == 2
        assert session.scalar(sa.select(sa.func.count()).select_from(OfferingRow)) == 2


def test_tie_on_created_at_broken_by_id(engine):
    run_id = add_run(engine)
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    write(engine, brief(7, run_id, "old", created_at=t0), [])
    second = write(engine, brief(7, run_id, "new", created_at=t0), [])
    (current,) = list(current_briefs(engine))
    assert current.id == second
    assert current.offerings == ()


def test_batched_read_over_three_entities(engine):
    run_id = add_run(engine)
    for entity_id in (3, 1, 2):
        write(engine, brief(entity_id, run_id), [offering("a"), offering("b")])
    got = list(current_briefs(engine, batch=1))
    assert [b.entity_id for b in got] == [1, 2, 3]
    assert all(len(b.offerings) == 2 for b in got)


def test_entity_ids_filter_and_empty(engine):
    run_id = add_run(engine)
    for entity_id in (1, 2, 3):
        write(engine, brief(entity_id, run_id), [])
    assert [b.entity_id for b in current_briefs(engine, entity_ids=[1, 3])] == [1, 3]
    assert list(current_briefs(engine, entity_ids=[])) == []
    with pytest.raises(ValueError):
        list(current_briefs(engine, batch=0))


def test_writer_is_one_transaction(engine):
    run_id = add_run(engine)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TRIGGER fail_offering BEFORE INSERT ON offering "
                "BEGIN SELECT RAISE(ABORT, 'boom'); END;"
            )
        )
    with pytest.raises(IntegrityError), Session(engine) as session:
        record_entity_brief(session, brief(7, run_id), [offering("a")])
    with Session(engine) as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(EntityBriefRow)) == 0
        assert session.scalar(sa.select(sa.func.count()).select_from(OfferingRow)) == 0


def test_path_is_constrained(engine):
    run_id = add_run(engine)
    with pytest.raises(IntegrityError), Session(engine) as session, session.begin():
        session.add(
            EntityBriefRow(
                entity_id=7,
                digest_sha256="a" * 64,
                summary="s",
                roles_json="[]",
                customers=None,
                site_kind=None,
                coverage_json="{}",
                path="other",
                model="m1",
                prompt_version="p1",
                run_id=run_id,
            )
        )


def test_module_has_no_update_or_delete_path():
    source = inspect.getsource(brief_store)
    for word in ("sa.update", "sa.delete", "session.delete", ".update(", ".delete("):
        assert word not in source


def test_new_assessment_and_evidence_columns_default(engine):
    run_id = add_run(engine)
    assessment_id = record_assessment(
        engine,
        entity_id=1,
        criterion_id="c",
        extraction=SILENT,
        route=SILENT_ROUTE,
        rubric_version="v",
        extractor_model="e",
        verifier_model="v",
        run_id=run_id,
    )
    with Session(engine) as session:
        row = session.get_one(AssessmentRow, assessment_id)
        assert row.pipeline == PIPELINE_FLAT == "flat"
        assert row.abstain_reason is None
        assert row.entity_brief_id is None
        assert EvidenceRow.__table__.c.offering_row_id.nullable


def test_null_pipeline_reads_as_flat(engine):
    run_id = add_run(engine)
    assessment_id = record_assessment(
        engine,
        entity_id=1,
        criterion_id="c",
        extraction=SILENT,
        route=SILENT_ROUTE,
        rubric_version="v",
        extractor_model="e",
        verifier_model="v",
        run_id=run_id,
    )
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE assessment SET pipeline = NULL"))
    with Session(engine) as session:
        assert session.get_one(AssessmentRow, assessment_id).pipeline == "flat"


def test_assessment_links_to_brief_and_evidence_to_offering(engine):
    run_id = add_run(engine)
    brief_id = write(engine, brief(1, run_id), [offering("a")])
    with Session(engine) as session, session.begin():
        off = session.scalars(sa.select(OfferingRow)).one()
        row = AssessmentRow(
            entity_id=1,
            criterion_id="c",
            status="silent",
            rationale="r",
            rubric_version="v",
            extractor_model="e",
            verifier_model="v",
            route_kind="silent",
            run_id=run_id,
            pipeline="staged",
            abstain_reason="not_in_inventory",
            entity_brief_id=brief_id,
        )
        session.add(row)
        session.flush()
        session.add(EvidenceRow(chunk_id=1, quote="q", grounded=True, offering_row_id=off.id))


POSTGRES_URL = os.environ.get("DM_TEST_DATABASE_URL")


@pytest.mark.skipif(
    not POSTGRES_URL, reason="DM_TEST_DATABASE_URL is not set; PostgreSQL path not exercised"
)
def test_postgres_round_trip():
    assert POSTGRES_URL is not None
    pg = sa.create_engine(POSTGRES_URL)
    try:
        create_all(pg)
        run_id = add_run(pg)
        t0 = datetime(2026, 1, 1, tzinfo=UTC)
        write(pg, brief(910_001, run_id, "old", created_at=t0), [offering("a")])
        second = write(
            pg,
            brief(910_001, run_id, "new", created_at=t0 + timedelta(days=1)),
            [offering("a"), offering("b")],
        )
        (current,) = list(current_briefs(pg, entity_ids=[910_001], batch=1))
        assert current.id == second
        assert [o.offering_id for o in current.offerings] == ["a", "b"]
    finally:
        pg.dispose()


def test_digest_cap_round_trip_and_null_default(engine):
    """BO-15: the digest cap a brief was built with is stored; NULL when not given."""
    run_id = add_run(engine)
    write(engine, brief(7, run_id, digest_cap=1234), [])
    write(engine, brief(8, run_id), [])
    caps = {b.entity_id: b.digest_cap for b in current_briefs(engine)}
    assert caps == {7: 1234, 8: None}


class _BrokenSession:
    def __getattr__(self, name: str):
        raise AssertionError(f"session.{name} must not be touched on invalid input")


class _BrokenEngine:
    def __getattr__(self, name: str):
        raise AssertionError(f"engine.{name} must not be touched")


@pytest.mark.parametrize("bad_brief", [None, {}, "brief", 123])
def test_record_entity_brief_rejects_non_brief_input_before_session(bad_brief):
    with pytest.raises(ValueError, match="BriefInput"):
        record_entity_brief(_BrokenSession(), bad_brief, [])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "overrides",
    [
        {"entity_id": True},
        {"entity_id": False},
        {"entity_id": 0},
        {"entity_id": -1},
        {"entity_id": "1"},
        {"run_id": True},
        {"run_id": False},
        {"run_id": 0},
        {"run_id": -5},
        {"run_id": "1"},
        {"digest_sha256": ""},
        {"digest_sha256": "   "},
        {"digest_sha256": "a\nb"},
        {"digest_sha256": "a\rb"},
        {"digest_sha256": 123},
        {"model": ""},
        {"model": " \t "},
        {"model": "m\n1"},
        {"model": "m\r1"},
        {"model": None},
        {"prompt_version": ""},
        {"prompt_version": "   "},
        {"prompt_version": "p\n1"},
        {"prompt_version": "p\r1"},
        {"prompt_version": 1},
        {"summary": None},
        {"summary": 123},
        {"roles_json": None},
        {"roles_json": ["provider"]},
        {"coverage_json": None},
        {"coverage_json": {}},
        {"customers": 123},
        {"site_kind": 123},
        {"offering_hash": ""},
        {"offering_hash": "   "},
        {"offering_hash": "h\n1"},
        {"offering_hash": "h\r1"},
        {"offering_hash": 123},
        {"digest_cap": True},
        {"digest_cap": False},
        {"digest_cap": 0},
        {"digest_cap": -1},
        {"digest_cap": "100"},
        {"path": "other"},
        {"path": ""},
        {"path": None},
        {"path": 123},
        {"created_at": datetime(2026, 1, 1)},
        {"created_at": "2026-01-01T00:00:00Z"},
        {"created_at": 123},
    ],
)
def test_record_entity_brief_rejects_invalid_brief_fields_before_session(overrides):
    bad = replace(brief(7, 1), **overrides)
    with pytest.raises(ValueError):
        record_entity_brief(_BrokenSession(), bad, [])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_offerings",
    [
        "abc",
        b"abc",
        bytearray(b"abc"),
        None,
        123,
        {"offering_id": "a"},
        [object()],
        [{"offering_id": "a"}],
    ],
)
def test_record_entity_brief_rejects_invalid_offerings_container_before_session(bad_offerings):
    with pytest.raises(ValueError):
        record_entity_brief(_BrokenSession(), brief(7, 1), bad_offerings)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"offering_id": ""},
        {"offering_id": "   "},
        {"offering_id": "a\nb"},
        {"offering_id": "a\rb"},
        {"offering_id": 123},
        {"confidence": ""},
        {"confidence": "   "},
        {"confidence": "high\n"},
        {"confidence": "high\r"},
        {"confidence": None},
        {"label": None},
        {"label": 123},
        {"markers_json": None},
        {"markers_json": []},
        {"verifier_json": None},
        {"verifier_json": {}},
        {"relation": "bogus"},
        {"relation": ""},
        {"relation": None},
        {"relation": 123},
    ],
)
def test_record_entity_brief_rejects_invalid_offering_fields_before_session(kwargs):
    base = dict(
        offering_id="certified_translation",
        label="certified translation",
        relation="self_delivered",
        confidence="high",
        markers_json="[]",
        verifier_json="{}",
    )
    base.update(kwargs)
    bad_item = OfferingInput(**base)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        record_entity_brief(_BrokenSession(), brief(7, 1), [bad_item])  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_batch", [True, False, 0, -1, "1", 1.5, None])
def test_current_briefs_rejects_invalid_batch_before_engine(bad_batch):
    with pytest.raises(ValueError, match="batch"):
        current_briefs(_BrokenEngine(), batch=bad_batch)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_ids",
    [
        "12",
        b"12",
        bytearray(b"12"),
        123,
        {1: 2},
        [True],
        [False],
        [0],
        [-1],
        ["1"],
        [1, True],
        [1, 0],
    ],
)
def test_current_briefs_rejects_invalid_entity_ids_before_engine(bad_ids):
    with pytest.raises(ValueError):
        current_briefs(_BrokenEngine(), entity_ids=bad_ids)  # type: ignore[arg-type]


def test_current_briefs_empty_entity_ids_does_not_touch_engine():
    assert list(current_briefs(_BrokenEngine(), entity_ids=[])) == []  # type: ignore[arg-type]
