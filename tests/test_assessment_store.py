"""Tests for core.assessment_store (AS-10): append-only assessment and evidence rows."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.assess import Extraction, Quote
from core.assessment_store import (
    _INFERENCE_WRITE,
    AssessmentRow,
    CurrentEvidence,
    EvidenceRow,
    check_basis,
    current_assessments,
    iter_current_assessments,
    record_assessment,
    write_assessment,
)
from core.entity_store import Entity
from core.migrate import migrate_additive
from core.runs import Run, create_all
from core.verify import Route

CRIT = "public_terms"
RUBRIC_VERSION = "0.0.1"


@pytest.fixture
def engine(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path}/dm.sqlite")
    create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def add_entity(engine, name="Acme") -> int:
    with Session(engine) as session, session.begin():
        entity = Entity(
            scope_id="example",
            name=name,
            primary_domain=f"{name.lower()}.example",
            status="in_scope",
        )
        session.add(entity)
        session.flush()
        return entity.id


def add_run(engine) -> int:
    with Session(engine) as session, session.begin():
        run = Run(stage="assess", status="running", started_at=datetime.now(UTC))
        session.add(run)
        session.flush()
        return run.id


def extraction(*quotes: Quote, status: str = "strong") -> Extraction:
    return Extraction(
        status=status,
        quotes=quotes,
        rationale="Published.",
        checks_passed=True,
        failures=(),
    )


def record(engine, entity_id: int, run_id: int, ext: Extraction, routed: Route) -> int:
    return record_assessment(
        engine,
        entity_id=entity_id,
        criterion_id=CRIT,
        extraction=ext,
        route=routed,
        rubric_version=RUBRIC_VERSION,
        extractor_model="extractor-x",
        verifier_model="verifier-y",
        run_id=run_id,
    )


def assert_rows(engine) -> tuple[list[AssessmentRow], list[EvidenceRow]]:
    with Session(engine) as session:
        assessments = list(session.scalars(sa.select(AssessmentRow).order_by(AssessmentRow.id)))
        evidence = list(session.scalars(sa.select(EvidenceRow).order_by(EvidenceRow.id)))
        return assessments, evidence


def test_create_all_creates_assessment_tables(engine) -> None:
    assert {"assessment", "evidence"} <= set(sa.inspect(engine).get_table_names())


def test_record_assessment_round_trip(engine) -> None:
    entity_id = add_entity(engine)
    run_id = add_run(engine)
    quoted = Quote(7, "general terms and conditions", True, "exact", (0, 29))
    invented = Quote(9, "invented text", False, None, None)
    assessment_id = record(
        engine,
        entity_id,
        run_id,
        extraction(quoted, invented),
        Route("adjudicate", None, "verifier disagrees: too generic"),
    )

    assessments, evidence = assert_rows(engine)
    assert len(assessments) == 1
    row = assessments[0]
    assert assessment_id == row.id
    assert row.entity_id == entity_id
    assert row.criterion_id == CRIT
    assert row.status == "strong"
    assert row.confidence is None
    assert row.rationale == "Published."
    assert row.rubric_version == RUBRIC_VERSION
    assert row.extractor_model == "extractor-x"
    assert row.verifier_model == "verifier-y"
    assert row.decided_by == "auto"
    assert row.route_kind == "adjudicate"
    assert row.run_id == run_id
    assert row.created_at.tzinfo == UTC

    assert [(e.assessment_id, e.chunk_id, e.quote, e.grounded) for e in evidence] == [
        (assessment_id, 7, "general terms and conditions", True),
        (assessment_id, 9, "invented text", False),
    ]


@pytest.mark.parametrize("route_kind", ["accept", "adjudicate", "silent"])
def test_route_kind_is_stored(engine, route_kind: str) -> None:
    entity_id = add_entity(engine)
    run_id = add_run(engine)
    confidence = "high" if route_kind == "accept" else None
    record(
        engine,
        entity_id,
        run_id,
        extraction(),
        Route(route_kind, confidence, "reason"),  # type: ignore[arg-type]
    )
    assessments, evidence = assert_rows(engine)
    assert assessments[0].route_kind == route_kind
    assert assessments[0].confidence is None
    assert evidence == []


def test_two_calls_append_two_rows(engine) -> None:
    entity_id = add_entity(engine)
    run_id = add_run(engine)
    quote = Quote(3, "terms", True, "exact", (0, 5))
    first = record(engine, entity_id, run_id, extraction(quote), Route("accept", "high", "ok"))
    second = record(engine, entity_id, run_id, extraction(quote), Route("accept", "high", "ok"))

    assessments, evidence = assert_rows(engine)
    assert first != second
    assert [row.id for row in assessments] == [first, second]
    # Append-only: the first assessment and its evidence are untouched.
    assert [e.assessment_id for e in evidence] == [first, second]


def test_silent_outcome_stores_no_evidence(engine) -> None:
    entity_id = add_entity(engine)
    run_id = add_run(engine)
    assessment_id = record(
        engine,
        entity_id,
        run_id,
        Extraction("silent", (), "No evidence chunks.", True, ()),
        Route("silent", None, "No relevant evidence."),
    )
    assessments, evidence = assert_rows(engine)
    assert [row.id for row in assessments] == [assessment_id]
    assert assessments[0].status == "silent"
    assert evidence == []


def test_failure_writes_nothing_in_one_transaction(engine) -> None:
    entity_id = add_entity(engine)
    run_id = add_run(engine)
    bad = Quote(None, "terms", True, "exact", (0, 5))  # type: ignore[arg-type]
    with pytest.raises(IntegrityError):
        record(engine, entity_id, run_id, extraction(bad), Route("accept", "high", "ok"))
    assessments, evidence = assert_rows(engine)
    assert assessments == []
    assert evidence == []


# --- AS-11: current view ---------------------------------------------------------------------


def record_v(
    engine,
    entity_id: int,
    run_id: int,
    *quotes: Quote,
    criterion_id: str = CRIT,
    rubric_version: str = RUBRIC_VERSION,
    status: str = "strong",
    kind: str = "accept",
) -> int:
    return record_assessment(
        engine,
        entity_id=entity_id,
        criterion_id=criterion_id,
        extraction=extraction(*quotes, status=status),
        route=Route(kind, None, "r"),  # type: ignore[arg-type]
        rubric_version=rubric_version,
        extractor_model="extractor-x",
        verifier_model="verifier-y",
        run_id=run_id,
    )


def set_created(engine, assessment_id: int, when: datetime) -> None:
    with Session(engine) as session, session.begin():
        session.get(AssessmentRow, assessment_id).created_at = when  # type: ignore[union-attr]


def test_current_empty_db(engine) -> None:
    assert current_assessments(engine) == []


def test_current_returns_newer_with_own_evidence(engine) -> None:
    eid, rid = add_entity(engine), add_run(engine)
    old = record_v(engine, eid, rid, Quote(1, "old", True, "exact", (0, 3)), status="weak")
    new = record_v(engine, eid, rid, Quote(2, "new", False, None, None))
    set_created(engine, old, datetime(2026, 1, 1, tzinfo=UTC))
    set_created(engine, new, datetime(2026, 1, 2, tzinfo=UTC))
    rows = current_assessments(engine)
    assert [r.id for r in rows] == [new]
    assert rows[0].status == "strong"
    assert rows[0].evidence == (CurrentEvidence(2, "new", False),)


def test_current_older_id_with_later_time_wins(engine) -> None:
    eid, rid = add_entity(engine), add_run(engine)
    first = record_v(engine, eid, rid)
    second = record_v(engine, eid, rid)
    set_created(engine, first, datetime(2026, 1, 3, tzinfo=UTC))
    set_created(engine, second, datetime(2026, 1, 2, tzinfo=UTC))
    assert [r.id for r in current_assessments(engine)] == [first]


def test_current_tie_resolves_by_id(engine) -> None:
    eid, rid = add_entity(engine), add_run(engine)
    same = datetime(2026, 1, 1, tzinfo=UTC)
    ids = [record_v(engine, eid, rid) for _ in range(3)]
    for i in ids:
        set_created(engine, i, same)
    assert [r.id for r in current_assessments(engine)] == [max(ids)]


def test_current_per_rubric_version_and_filters(engine) -> None:
    a, b, rid = add_entity(engine, "Acme"), add_entity(engine, "Bolt"), add_run(engine)
    a1 = record_v(engine, a, rid, rubric_version="1")
    a2 = record_v(engine, a, rid, rubric_version="2")
    a3 = record_v(engine, a, rid, criterion_id="other", rubric_version="1")
    b1 = record_v(engine, b, rid, rubric_version="1")
    rows = current_assessments(engine)
    assert [(r.entity_id, r.criterion_id, r.rubric_version) for r in rows] == [
        (a, "other", "1"),
        (a, CRIT, "1"),
        (a, CRIT, "2"),
        (b, CRIT, "1"),
    ]
    assert [r.id for r in rows] == [a3, a1, a2, b1]
    assert [r.id for r in current_assessments(engine, entity_id=b)] == [b1]
    assert [r.id for r in current_assessments(engine, criterion_id="other")] == [a3]
    assert [r.id for r in current_assessments(engine, rubric_version="2")] == [a2]
    assert current_assessments(engine, entity_id=b, rubric_version="2") == []


def test_current_silent_row_has_no_evidence(engine) -> None:
    eid, rid = add_entity(engine), add_run(engine)
    aid = record_v(engine, eid, rid, status="unknown", kind="silent")
    (row,) = current_assessments(engine)
    assert (row.id, row.route_kind, row.evidence) == (aid, "silent", ())
    assert row.run_id == rid and row.decided_by == "auto" and row.created_at.tzinfo == UTC


# --- AS-13: streaming current view -------------------------------------------------------------


def streaming_fixture(engine) -> None:
    a, b, rid = add_entity(engine, "Acme"), add_entity(engine, "Bolt"), add_run(engine)
    for ent in (a, b):
        for crit in ("c1", "c2", "c3"):
            record_v(
                engine, ent, rid, Quote(1, f"old-{ent}-{crit}", True, None, None), criterion_id=crit
            )
            record_v(
                engine,
                ent,
                rid,
                Quote(ent, f"{ent}-{crit}-x", True, None, None),
                Quote(9, f"{ent}-{crit}-y", False, None, None),
                criterion_id=crit,
            )
            record_v(
                engine,
                ent,
                rid,
                criterion_id=crit,
                rubric_version="2",
                status="unknown",
                kind="silent",
            )


@pytest.mark.parametrize("batch_size", [1, 2, 3, 500])
def test_iter_current_matches_list_across_batches(engine, batch_size: int) -> None:
    streaming_fixture(engine)
    expected = current_assessments(engine)
    assert len(expected) == 12
    got = list(iter_current_assessments(engine, batch_size=batch_size))
    assert got == expected
    for row in got:
        if row.route_kind == "silent":
            assert row.evidence == ()
        else:
            ent, crit = row.entity_id, row.criterion_id
            assert row.evidence == (
                CurrentEvidence(ent, f"{ent}-{crit}-x", True),
                CurrentEvidence(9, f"{ent}-{crit}-y", False),
            )


@pytest.mark.parametrize(
    "filters",
    [
        {"criterion_id": "c2"},
        {"rubric_version": "2"},
        {"criterion_id": "c1", "rubric_version": RUBRIC_VERSION},
    ],
)
def test_iter_current_filters_match_list(engine, filters) -> None:
    streaming_fixture(engine)
    got = list(iter_current_assessments(engine, batch_size=2, **filters))
    assert got and got == current_assessments(engine, **filters)


def test_iter_current_entity_ids_filter_matches_unfiltered_subset(engine) -> None:
    a, b, c = add_entity(engine, "Acme"), add_entity(engine, "Bolt"), add_entity(engine, "Crisp")
    rid = add_run(engine)
    record_v(engine, a, rid, criterion_id="c1")
    record_v(engine, a, rid, criterion_id="c2")
    record_v(engine, b, rid)
    record_v(engine, c, rid, rubric_version="2")
    full = current_assessments(engine)
    got = list(iter_current_assessments(engine, entity_ids=[a, c]))
    assert [r.id for r in got] == [r.id for r in full if r.entity_id in (a, c)]


def test_iter_current_empty_entity_ids_yields_nothing_without_query(engine) -> None:
    streaming_fixture(engine)
    statements: list[str] = []
    sa.event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    assert list(iter_current_assessments(engine, entity_ids=[])) == []
    assert statements == []


def test_iter_current_is_lazy_generator(engine) -> None:
    streaming_fixture(engine)
    gen = iter_current_assessments(engine, batch_size=2)
    first = next(gen)
    assert first == current_assessments(engine)[0]
    gen.close()


@pytest.mark.parametrize("batch_size", [0, -1])
def test_iter_current_rejects_bad_batch_size(engine, batch_size: int) -> None:
    with pytest.raises(ValueError, match="batch_size"):
        iter_current_assessments(engine, batch_size=batch_size)


def test_record_assessment_stores_retrieved_ids_in_rank_order(engine) -> None:
    from core.assessment_store import AssessmentRetrievalRow

    entity_id = add_entity(engine)
    run_id = add_run(engine)
    aid = record_assessment(
        engine,
        entity_id=entity_id,
        criterion_id=CRIT,
        extraction=extraction(status="silent"),
        route=Route("silent", None, "none"),
        rubric_version=RUBRIC_VERSION,
        extractor_model="e",
        verifier_model="v",
        run_id=run_id,
        retrieved_chunk_ids=(9, 3, 5),
    )
    with Session(engine) as session:
        rows = list(
            session.scalars(sa.select(AssessmentRetrievalRow).order_by(AssessmentRetrievalRow.rank))
        )
    assert [(r.assessment_id, r.chunk_id, r.rank) for r in rows] == [
        (aid, 9, 0),
        (aid, 3, 1),
        (aid, 5, 2),
    ]


def test_source_tier_defaults_null_and_is_stored_when_given(engine) -> None:
    entity_id = add_entity(engine)
    run_id = add_run(engine)
    q1 = Quote(7, "a", True, "exact", (0, 1))
    q2 = Quote(9, "b", True, "exact", (0, 1))
    record(engine, entity_id, run_id, extraction(q1), Route("accept", "high", "ok"))
    record_assessment(
        engine,
        entity_id=entity_id,
        criterion_id=CRIT,
        extraction=extraction(q1, q2),
        route=Route("accept", "high", "ok"),
        rubric_version=RUBRIC_VERSION,
        extractor_model="e",
        verifier_model="v",
        run_id=run_id,
        evidence_sources={7: ("marketing_page", "dedicated")},
    )
    _, evidence = assert_rows(engine)
    assert [(e.source_tier, e.page_kind) for e in evidence] == [
        (None, None),
        ("marketing_page", "dedicated"),
        (None, None),
    ]


@pytest.mark.parametrize("column", ["source_tier", "page_kind"])
def test_source_tier_and_page_kind_are_enum_checked(engine, column: str) -> None:
    entity_id = add_entity(engine)
    run_id = add_run(engine)
    aid = record(engine, entity_id, run_id, extraction(), Route("silent", None, "none"))
    with pytest.raises(IntegrityError), Session(engine) as session, session.begin():
        session.add(
            EvidenceRow(
                assessment_id=aid, chunk_id=1, quote="q", grounded=True, **{column: "bogus"}
            )
        )


@pytest.mark.parametrize(
    ("label", "stored"), [("high", "high"), ("medium", "medium"), (None, None)]
)
def test_route_confidence_label_is_stored(engine, label, stored) -> None:
    """CV-07-RC: the route's confidence label is kept; the float column stays NULL."""
    eid, rid = add_entity(engine), add_run(engine)
    record(engine, eid, rid, extraction(), Route(kind="accept", confidence=label, reason="ok"))
    (row,), _ = assert_rows(engine)
    assert row.route_confidence == stored
    assert row.confidence is None
    (current,) = current_assessments(engine)
    assert current.route_confidence == stored


def test_old_schema_gains_route_confidence_via_migrate_additive(tmp_path) -> None:
    """CV-07-RC: a DB created before the column opens and gets it from migrate_additive."""
    engine = sa.create_engine(f"sqlite:///{tmp_path}/old.sqlite")
    try:
        create_all(engine)
        with engine.begin() as conn:
            conn.execute(sa.text("ALTER TABLE assessment DROP COLUMN route_confidence"))
        before = {c["name"] for c in sa.inspect(engine).get_columns("assessment")}
        assert "route_confidence" not in before
        plan = migrate_additive(engine)
        assert any("route_confidence" in s for s in plan.statements)
        after = {c["name"] for c in sa.inspect(engine).get_columns("assessment")}
        assert "route_confidence" in after
        eid, rid = add_entity(engine), add_run(engine)
        record(engine, eid, rid, extraction(), Route(kind="accept", confidence="high", reason="ok"))
        (row,), _ = assert_rows(engine)
        assert row.route_confidence == "high"
    finally:
        engine.dispose()


def test_omitted_chunks_stored_and_old_schema_gains_it(tmp_path) -> None:  # AS-21
    """The extraction's omitted count is stored; a DB without the column opens and gets it."""
    engine = sa.create_engine(f"sqlite:///{tmp_path}/old.sqlite")
    try:
        create_all(engine)
        with engine.begin() as conn:
            conn.execute(sa.text("ALTER TABLE assessment DROP COLUMN omitted_chunks"))
        eid, rid = add_entity(engine), add_run(engine)
        with engine.begin() as conn:  # a row written before the column existed
            conn.execute(
                sa.text(
                    "INSERT INTO assessment (entity_id, criterion_id, status, rationale,"
                    " rubric_version, extractor_model, verifier_model, decided_by, route_kind,"
                    " run_id, created_at) VALUES (:e, 'c', 'silent', 'r', 'v', 'm', 'm', 'auto',"
                    " 'silent', :r, '2026-01-01 00:00:00')"
                ),
                {"e": eid, "r": rid},
            )
        plan = migrate_additive(engine)
        assert any("omitted_chunks" in s for s in plan.statements)
        ext = dataclasses.replace(extraction(), omitted=3)
        record(engine, eid, rid, ext, Route(kind="accept", confidence="high", reason="ok"))
        with Session(engine) as session:
            rows = list(session.scalars(sa.select(AssessmentRow).order_by(AssessmentRow.id)))
        assert [r.omitted_chunks for r in rows] == [None, 3]
    finally:
        engine.dispose()


# --- CORE-774A: upfront input validation -----------------------------------------------------


class _UnreachableEngine:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"engine should not be touched before validation ({name})")


class _UnreachableSession:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"session should not be touched before validation ({name})")


def _valid_write_kwargs() -> dict[str, Any]:
    return {
        "entity_id": 1,
        "criterion_id": CRIT,
        "extraction": extraction(),
        "route": Route("accept", "high", "ok"),
        "rubric_version": RUBRIC_VERSION,
        "extractor_model": "extractor-x",
        "verifier_model": "verifier-y",
        "run_id": 1,
    }


@pytest.mark.parametrize("basis", [None, "stated", "asserted"])
def test_check_basis_accepts_valid_direct_values(basis: str | None) -> None:
    check_basis(basis)


def test_check_basis_inferred_requires_context_var() -> None:
    with pytest.raises(ValueError, match="inference record"):
        check_basis("inferred")
    token = _INFERENCE_WRITE.set(True)
    try:
        check_basis("inferred")
    finally:
        _INFERENCE_WRITE.reset(token)


@pytest.mark.parametrize(
    "bad_basis",
    ["", "   ", "bogus", "stated\n", 123, True, False, b"stated", ["stated"], object()],
)
def test_check_basis_rejects_invalid_and_non_str(bad_basis: Any) -> None:
    with pytest.raises(ValueError, match="basis"):
        check_basis(bad_basis)


_BAD_WRITE_KWARGS: list[dict[str, Any]] = [
    {"entity_id": -1},
    {"entity_id": True},
    {"entity_id": False},
    {"entity_id": "1"},
    {"entity_id": 1.5},
    {"entity_id": None},
    {"run_id": 0},
    {"run_id": -1},
    {"run_id": True},
    {"run_id": False},
    {"run_id": "1"},
    {"run_id": 1.5},
    {"run_id": None},
    {"criterion_id": ""},
    {"criterion_id": "   "},
    {"criterion_id": "c\n1"},
    {"criterion_id": "c\r1"},
    {"criterion_id": 123},
    {"criterion_id": None},
    {"rubric_version": ""},
    {"rubric_version": "   "},
    {"rubric_version": "1\n2"},
    {"rubric_version": "1\r2"},
    {"rubric_version": 1},
    {"rubric_version": None},
    {"extractor_model": "m\nx"},
    {"extractor_model": "m\rx"},
    {"extractor_model": 123},
    {"extractor_model": None},
    {"verifier_model": "v\nx"},
    {"verifier_model": "v\rx"},
    {"verifier_model": 123},
    {"verifier_model": None},
    {"extraction": None},
    {"extraction": "strong"},
    {"extraction": {}},
    {"extraction": object()},
    {"route": None},
    {"route": "accept"},
    {"route": {}},
    {"route": object()},
    {"pipeline": ""},
    {"pipeline": "other"},
    {"pipeline": "flat\n"},
    {"pipeline": 123},
    {"pipeline": None},
    {"pipeline": True},
    {"entity_brief_id": 0},
    {"entity_brief_id": -1},
    {"entity_brief_id": True},
    {"entity_brief_id": False},
    {"entity_brief_id": "1"},
    {"entity_brief_id": 1.5},
    {"abstain_reason": ""},
    {"abstain_reason": "   "},
    {"abstain_reason": "a\nb"},
    {"abstain_reason": "a\rb"},
    {"abstain_reason": 123},
    {"abstain_reason": True},
    {"precap_status": ""},
    {"precap_status": "   "},
    {"precap_status": "s\nb"},
    {"precap_status": "s\rb"},
    {"precap_status": 123},
    {"precap_status": False},
    {"cap_reason": ""},
    {"cap_reason": "   "},
    {"cap_reason": "r\nb"},
    {"cap_reason": "r\rb"},
    {"cap_reason": 123},
    {"own_abstain_reason": ""},
    {"own_abstain_reason": "   "},
    {"own_abstain_reason": "o\nb"},
    {"own_abstain_reason": "o\rb"},
    {"own_abstain_reason": 123},
    {"criterion_sha256": ""},
    {"criterion_sha256": "   "},
    {"criterion_sha256": "abc\n"},
    {"criterion_sha256": "abc\r"},
    {"criterion_sha256": 123},
    {"basis": "inferred"},
    {"basis": "bogus"},
    {"basis": ""},
    {"basis": 123},
    {"basis": True},
    {"basis": b"stated"},
    {"retrieved_chunk_ids": "12"},
    {"retrieved_chunk_ids": b"12"},
    {"retrieved_chunk_ids": bytearray(b"12")},
    {"retrieved_chunk_ids": 123},
    {"retrieved_chunk_ids": None},
    {"retrieved_chunk_ids": {1: 2}},
    {"retrieved_chunk_ids": [0]},
    {"retrieved_chunk_ids": [-1]},
    {"retrieved_chunk_ids": [True]},
    {"retrieved_chunk_ids": [False]},
    {"retrieved_chunk_ids": ["1"]},
    {"retrieved_chunk_ids": [1, 0]},
    {"retrieved_chunk_ids": [1, True]},
    {"evidence_sources": []},
    {"evidence_sources": "abc"},
    {"evidence_sources": 123},
    {"evidence_sources": {-1: ("registry", "dedicated")}},
    {"evidence_sources": {True: ("registry", "dedicated")}},
    {"evidence_sources": {False: ("registry", "dedicated")}},
    {"evidence_sources": {"1": ("registry", "dedicated")}},
    {"evidence_sources": {1.5: ("registry", "dedicated")}},
    {"evidence_sources": {1: ("registry",)}},
    {"evidence_sources": {1: ("registry", "dedicated", "extra")}},
    {"evidence_sources": {1: ["registry", "dedicated"]}},
    {"evidence_sources": {1: "registry"}},
    {"evidence_sources": {1: None}},
    {"evidence_sources": {1: ("bogus", "dedicated")}},
    {"evidence_sources": {1: ("", "dedicated")}},
    {"evidence_sources": {1: (123, "dedicated")}},
    {"evidence_sources": {1: ("registry", "bogus")}},
    {"evidence_sources": {1: ("registry", "")}},
    {"evidence_sources": {1: ("registry", 123)}},
    {"vote_statuses": "strong"},
    {"vote_statuses": b"strong"},
    {"vote_statuses": bytearray(b"strong")},
    {"vote_statuses": 123},
    {"vote_statuses": None},
    {"vote_statuses": {"strong": 1}},
    {"vote_statuses": [""]},
    {"vote_statuses": ["   "]},
    {"vote_statuses": ["strong\n"]},
    {"vote_statuses": ["strong\r"]},
    {"vote_statuses": [123]},
    {"vote_statuses": [None]},
    {"vote_statuses": ["strong", ""]},
]


@pytest.mark.parametrize("bad_kwargs", _BAD_WRITE_KWARGS)
def test_record_assessment_rejects_invalid_inputs_before_engine(
    bad_kwargs: dict[str, Any],
) -> None:
    kwargs = {**_valid_write_kwargs(), **bad_kwargs}
    with pytest.raises(ValueError):
        record_assessment(_UnreachableEngine(), **kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_kwargs", _BAD_WRITE_KWARGS)
def test_write_assessment_rejects_invalid_inputs_before_session(
    bad_kwargs: dict[str, Any],
) -> None:
    kwargs = {**_valid_write_kwargs(), **bad_kwargs}
    with pytest.raises(ValueError):
        write_assessment(_UnreachableSession(), **kwargs)  # type: ignore[arg-type]


def test_record_assessment_accepts_generators_and_zero_evidence_source_key(engine) -> None:
    from core.assessment_store import AssessmentRetrievalRow, AssessmentVoteRow

    eid, rid = add_entity(engine), add_run(engine)
    q0 = Quote(0, "quote zero", True, "exact", (0, 10))
    aid = record_assessment(
        engine,
        entity_id=eid,
        criterion_id=CRIT,
        extraction=extraction(q0),
        route=Route("accept", "high", "ok"),
        rubric_version=RUBRIC_VERSION,
        extractor_model="e",
        verifier_model="v",
        run_id=rid,
        retrieved_chunk_ids=(cid for cid in (4, 2)),  # type: ignore[arg-type]
        evidence_sources={0: ("marketing_page", None)},
        pipeline="staged",
        vote_statuses=(s for s in ("strong", "weak")),  # type: ignore[arg-type]
    )
    with Session(engine) as session:
        retrievals = list(
            session.scalars(sa.select(AssessmentRetrievalRow).order_by(AssessmentRetrievalRow.rank))
        )
        votes = list(
            session.scalars(sa.select(AssessmentVoteRow).order_by(AssessmentVoteRow.sample))
        )
    assert [(r.assessment_id, r.chunk_id, r.rank) for r in retrievals] == [
        (aid, 4, 0),
        (aid, 2, 1),
    ]
    assert [(v.assessment_id, v.sample, v.status) for v in votes] == [
        (aid, 0, "strong"),
        (aid, 1, "weak"),
    ]


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"entity_id": -1},
        {"entity_id": True},
        {"entity_id": False},
        {"entity_id": "1"},
        {"entity_id": 1.5},
        {"criterion_id": ""},
        {"criterion_id": "   "},
        {"criterion_id": "c\n1"},
        {"criterion_id": "c\r1"},
        {"criterion_id": 123},
        {"rubric_version": ""},
        {"rubric_version": "   "},
        {"rubric_version": "1\n"},
        {"rubric_version": "1\r"},
        {"rubric_version": 1},
    ],
)
def test_current_assessments_rejects_invalid_inputs_before_engine(
    bad_kwargs: dict[str, Any],
) -> None:
    with pytest.raises(ValueError):
        current_assessments(_UnreachableEngine(), **bad_kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"batch_size": 0},
        {"batch_size": -1},
        {"batch_size": True},
        {"batch_size": False},
        {"batch_size": "10"},
        {"batch_size": 1.5},
        {"batch_size": None},
        {"entity_id": -1},
        {"entity_id": True},
        {"entity_id": False},
        {"entity_id": "1"},
        {"entity_id": 1.5},
        {"entity_ids": "12"},
        {"entity_ids": b"12"},
        {"entity_ids": bytearray(b"12")},
        {"entity_ids": 123},
        {"entity_ids": {1: 2}},
        {"entity_ids": [-1]},
        {"entity_ids": [True]},
        {"entity_ids": [False]},
        {"entity_ids": ["1"]},
        {"entity_ids": [1, -1]},
        {"entity_ids": [1, True]},
        {"criterion_id": ""},
        {"criterion_id": "   "},
        {"criterion_id": "c\n1"},
        {"criterion_id": "c\r1"},
        {"criterion_id": 123},
        {"rubric_version": ""},
        {"rubric_version": "   "},
        {"rubric_version": "1\n"},
        {"rubric_version": "1\r"},
        {"rubric_version": 1},
        {"entity_ids": [], "batch_size": 0},
        {"entity_ids": [], "criterion_id": ""},
    ],
)
def test_iter_current_assessments_rejects_invalid_inputs_eagerly_before_engine(
    bad_kwargs: dict[str, Any],
) -> None:
    # Call without consuming the iterator: validation must happen eagerly.
    with pytest.raises(ValueError):
        iter_current_assessments(_UnreachableEngine(), **bad_kwargs)  # type: ignore[arg-type]


def test_iter_current_empty_entity_ids_does_not_touch_engine() -> None:
    assert list(iter_current_assessments(_UnreachableEngine(), entity_ids=[])) == []  # type: ignore[arg-type]
    assert list(iter_current_assessments(_UnreachableEngine(), entity_ids=(i for i in ()))) == []  # type: ignore[arg-type]


def test_iter_current_accepts_generator_entity_ids(engine) -> None:
    a, b = add_entity(engine, "Acme"), add_entity(engine, "Bolt")
    rid = add_run(engine)
    aid = record_v(engine, a, rid, criterion_id="c1")
    record_v(engine, b, rid, criterion_id="c1")
    got = list(iter_current_assessments(engine, entity_ids=(x for x in (a,))))  # type: ignore[arg-type]
    assert [r.id for r in got] == [aid]


def test_accepts_zero_entity_id_and_empty_model_names(engine) -> None:
    rid = add_run(engine)
    aid_record = record_assessment(
        engine,
        entity_id=0,
        criterion_id=CRIT,
        extraction=extraction(),
        route=Route("accept", "high", "ok"),
        rubric_version=RUBRIC_VERSION,
        extractor_model="",
        verifier_model="",
        run_id=rid,
    )
    with Session(engine) as session, session.begin():
        aid_write = write_assessment(
            session,
            entity_id=0,
            criterion_id="other_crit",
            extraction=extraction(),
            route=Route("accept", "high", "ok"),
            rubric_version=RUBRIC_VERSION,
            extractor_model="",
            verifier_model="",
            run_id=rid,
        )

    rows_by_id = current_assessments(engine, entity_id=0)
    assert [r.id for r in rows_by_id] == [aid_write, aid_record]
    assert all(r.entity_id == 0 for r in rows_by_id)
    assert all(r.extractor_model == "" and r.verifier_model == "" for r in rows_by_id)

    rows_by_ids = list(iter_current_assessments(engine, entity_ids=[0]))
    assert rows_by_ids == rows_by_id
