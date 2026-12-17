"""Tests for core.attribute_store (AT-01): typed attribute values and the current view."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.attribute_store import (
    AttributeValueRow,
    attribute_evidence_many,
    attribute_value_receipts_many,
    current_attribute_value_rows_many,
    current_attribute_values,
    current_attribute_values_many,
    record_attribute_value,
)
from core.runs import Run, create_all
from core.scope_pack import Attribute, load_scope_pack

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"

INT_ATTR = Attribute(id="headcount", label="Headcount", type="int")
FLOAT_ATTR = Attribute(id="rating", label="Rating", type="float", unit="points")
ENUM_ATTR = Attribute(id="pricing", label="Pricing", type="enum", values=["per_word", "per_page"])
BOOL_ATTR = Attribute(id="certified", label="Certified", type="bool")
DATE_ATTR = Attribute(id="founded", label="Founded", type="date")


@pytest.fixture
def engine(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path}/dm.sqlite")
    create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def current(engine, entity_id: int) -> dict[str, object]:
    with Session(engine) as session:
        return current_attribute_values(session, entity_id)


def row_count(engine) -> int:
    with Session(engine) as session:
        return session.scalar(sa.select(sa.func.count(AttributeValueRow.id))) or 0


def test_create_all_creates_attribute_value_table(engine) -> None:
    assert "attribute_value" in sa.inspect(engine).get_table_names()


@pytest.mark.parametrize(
    ("attribute", "value", "expected"),
    [
        (INT_ATTR, 42, 42),
        (FLOAT_ATTR, 2.5, 2.5),
        (FLOAT_ATTR, 3, 3.0),
        (ENUM_ATTR, "per_page", "per_page"),
        (BOOL_ATTR, True, True),
        (BOOL_ATTR, False, False),
        (DATE_ATTR, "2014-03-02", "2014-03-02"),
        (DATE_ATTR, date(2014, 3, 2), "2014-03-02"),
    ],
)
def test_each_type_round_trips(engine, attribute, value, expected) -> None:
    with Session(engine) as session, session.begin():
        row_id = record_attribute_value(session, 7, attribute, value)
    assert row_id > 0

    with Session(engine) as session:
        row = session.get(AttributeValueRow, row_id)
        assert row is not None
        assert row.entity_id == 7
        assert row.attribute_id == attribute.id
        assert row.value_json == expected
        assert row.unit == attribute.unit
        assert row.confidence is None
        assert row.run_id is None
        assert current_attribute_values(session, 7) == {attribute.id: expected}


@pytest.mark.parametrize(
    ("attribute", "value"),
    [
        (INT_ATTR, "42"),
        (INT_ATTR, True),
        (INT_ATTR, 4.2),
        (FLOAT_ATTR, "2.5"),
        (FLOAT_ATTR, True),
        (FLOAT_ATTR, 10**400),
        (FLOAT_ATTR, -(10**400)),
        (ENUM_ATTR, "hourly"),
        (ENUM_ATTR, 2),
        (BOOL_ATTR, 1),
        (BOOL_ATTR, "true"),
        (DATE_ATTR, "2014-02-30"),
        (DATE_ATTR, "not-a-date"),
        (DATE_ATTR, 20140302),
        (DATE_ATTR, datetime(2014, 3, 2, 12, 0, tzinfo=UTC)),
    ],
)
def test_invalid_value_raises_and_writes_nothing(engine, attribute, value) -> None:
    with Session(engine) as session:
        with pytest.raises(ValueError):
            record_attribute_value(session, 7, attribute, value)
        assert row_count(engine) == 0
        assert current_attribute_values(session, 7) == {}


def test_latest_value_per_attribute_wins(engine) -> None:
    with Session(engine) as session, session.begin():
        record_attribute_value(session, 7, INT_ATTR, 10)
        record_attribute_value(session, 7, ENUM_ATTR, "per_word")
        record_attribute_value(session, 7, INT_ATTR, 12)

    assert current(engine, 7) == {"headcount": 12, "pricing": "per_word"}


def test_other_entities_values_are_not_returned(engine) -> None:
    with Session(engine) as session, session.begin():
        record_attribute_value(session, 7, INT_ATTR, 10)
        record_attribute_value(session, 8, INT_ATTR, 99)
        record_attribute_value(session, 8, BOOL_ATTR, True)

    assert current(engine, 7) == {"headcount": 10}
    assert current(engine, 8) == {"headcount": 99, "certified": True}


def test_entity_without_values_returns_empty_dict(engine) -> None:
    assert current(engine, 404) == {}


def test_confidence_and_run_id_are_stored(engine) -> None:
    with Session(engine) as session, session.begin():
        run = Run(stage="attributes", status="running", started_at=datetime.now(UTC))
        session.add(run)
        session.flush()
        run_id = run.id
        row_id = record_attribute_value(session, 7, FLOAT_ATTR, 1.5, confidence=0.8, run_id=run_id)

    with Session(engine) as session:
        row = session.get(AttributeValueRow, row_id)
        assert row is not None
        assert row.confidence == 0.8
        assert row.run_id == run_id


def test_example_pack_attribute_stores_its_unit(engine) -> None:
    pack = load_scope_pack(EXAMPLE)
    attributes = {a.id: a for a in pack.attributes.attributes}

    with Session(engine) as session, session.begin():
        record_attribute_value(session, 7, attributes["language_pairs"], 14)
        with pytest.raises(ValueError):
            record_attribute_value(session, 7, attributes["pricing_model"], "hourly")

    with Session(engine) as session:
        assert current_attribute_values(session, 7) == {"language_pairs": 14}
        row = session.scalars(sa.select(AttributeValueRow)).one()
        assert row.unit == "pairs"


def test_current_values_many_matches_per_entity_and_omits_empty(engine) -> None:

    with Session(engine) as session, session.begin():
        record_attribute_value(session, 1, INT_ATTR, 1)
        record_attribute_value(session, 2, INT_ATTR, 5)
        record_attribute_value(session, 1, INT_ATTR, 2)
        record_attribute_value(session, 1, ENUM_ATTR, "per_word")
        record_attribute_value(session, 2, BOOL_ATTR, True)
        record_attribute_value(session, 2, INT_ATTR, 6)
        record_attribute_value(session, 1, ENUM_ATTR, "per_page")
    with Session(engine) as session:
        many = current_attribute_values_many(session, [1, 2, 3])
        assert many == {
            1: {"headcount": 2, "pricing": "per_page"},
            2: {"certified": True, "headcount": 6},
        }
        for entity_id in (1, 2):
            assert many[entity_id] == current_attribute_values(session, entity_id)
        assert current_attribute_values(session, 3) == {}


def test_current_values_many_empty_input_does_not_query(engine) -> None:

    statements: list[str] = []
    sa.event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    with Session(engine) as session:
        assert current_attribute_values_many(session, []) == {}
    assert statements == []


def test_value_with_evidence_stores_rows_returned_in_id_order(engine) -> None:
    from core.assessment_store import EvidenceRow

    with Session(engine) as session, session.begin():
        with_ev = record_attribute_value(
            session,
            1,
            INT_ATTR,
            12,
            evidence=[(7, "twelve staff", True), (3, "about a dozen", False)],
        )
        without_ev = record_attribute_value(session, 2, INT_ATTR, 5)
    with Session(engine) as session:
        rows = session.scalars(sa.select(EvidenceRow).order_by(EvidenceRow.id)).all()
        assert [(r.attribute_value_id, r.assessment_id) for r in rows] == [
            (with_ev, None),
            (with_ev, None),
        ]
        found = attribute_evidence_many(session, [with_ev, without_ev])
    assert list(found) == [with_ev]
    assert [(e.chunk_id, e.quote, e.grounded) for e in found[with_ev]] == [
        (7, "twelve staff", True),
        (3, "about a dozen", False),
    ]


def test_invalid_value_writes_no_value_and_no_evidence(engine) -> None:
    from core.assessment_store import EvidenceRow

    with Session(engine) as session, session.begin():
        with pytest.raises(ValueError):
            record_attribute_value(session, 1, INT_ATTR, "x", evidence=[(1, "q", True)])
    with Session(engine) as session:
        assert session.scalars(sa.select(AttributeValueRow)).all() == []
        assert session.scalars(sa.select(EvidenceRow)).all() == []


def test_attribute_evidence_many_empty_input_does_not_query(engine) -> None:

    statements: list[str] = []
    sa.event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    with Session(engine) as session:
        assert attribute_evidence_many(session, []) == {}
    assert statements == []


def test_current_attribute_value_rows_many_returns_row_unit(engine) -> None:
    with Session(engine) as session, session.begin():
        hc_id = record_attribute_value(session, 1, INT_ATTR, 1)  # no unit
        record_attribute_value(session, 1, FLOAT_ATTR, 2.5)  # superseded, unit points
        rating_id = record_attribute_value(session, 1, FLOAT_ATTR, 3.5)  # current, unit points
    with Session(engine) as session:
        many = current_attribute_value_rows_many(session, [1, 2])
    assert many == {
        1: {"headcount": (hc_id, 1, None, None), "rating": (rating_id, 3.5, "points", None)}
    }


class _UnreachableSession:
    """Sentinel session that fails loudly if a store touches the DB before validating."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"DB session must not be touched (accessed {name!r})")


class _EqValue:
    """Non-str object that compares equal to a target string."""

    def __init__(self, target: str) -> None:
        self._target = target

    def __eq__(self, other: object) -> bool:
        return other == self._target


@pytest.mark.parametrize("bad_id", [0, -1, True, False, "1", 1.5, None])
def test_record_attribute_value_rejects_bad_entity_id_before_db(bad_id: Any) -> None:
    with pytest.raises(ValueError):
        record_attribute_value(_UnreachableSession(), bad_id, INT_ATTR, 1)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_attr", [None, "headcount", {"id": "headcount", "type": "int"}, 123])
def test_record_attribute_value_rejects_non_attribute_before_db(bad_attr: Any) -> None:
    with pytest.raises(ValueError):
        record_attribute_value(_UnreachableSession(), 1, bad_attr, 1)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_confidence",
    [
        True,
        False,
        -0.01,
        1.01,
        10**400,
        -(10**400),
        float("nan"),
        float("inf"),
        float("-inf"),
        "0.5",
        [],
    ],
)
def test_record_attribute_value_rejects_bad_confidence_before_db(bad_confidence: Any) -> None:
    with pytest.raises(ValueError):
        record_attribute_value(
            _UnreachableSession(),  # type: ignore[arg-type]
            1,
            INT_ATTR,
            1,
            confidence=bad_confidence,
        )


@pytest.mark.parametrize(
    ("confidence", "expected"),
    [(0, 0.0), (1, 1.0), (0.0, 0.0), (0.5, 0.5), (1.0, 1.0), (None, None)],
)
def test_record_attribute_value_accepts_valid_confidence_bounds(
    engine, confidence: float | int | None, expected: float | None
) -> None:
    with Session(engine) as session, session.begin():
        row_id = record_attribute_value(session, 1, INT_ATTR, 5, confidence=confidence)
    with Session(engine) as session:
        row = session.get(AttributeValueRow, row_id)
        assert row is not None
        assert row.confidence == expected


@pytest.mark.parametrize("bad_run_id", [0, -1, True, False, "1", 1.5])
def test_record_attribute_value_rejects_bad_run_id_before_db(bad_run_id: Any) -> None:
    with pytest.raises(ValueError):
        record_attribute_value(
            _UnreachableSession(),  # type: ignore[arg-type]
            1,
            INT_ATTR,
            1,
            run_id=bad_run_id,
        )


@pytest.mark.parametrize("bad_basis", [123, True, ["stated"], _EqValue("stated"), "guessed"])
def test_record_attribute_value_rejects_bad_basis_before_db(bad_basis: Any) -> None:
    with pytest.raises(ValueError):
        record_attribute_value(
            _UnreachableSession(),  # type: ignore[arg-type]
            1,
            INT_ATTR,
            1,
            basis=bad_basis,
        )


@pytest.mark.parametrize(
    "bad_tier", [123, True, ["registry"], _EqValue("registry"), "unknown_tier", ""]
)
def test_record_attribute_value_rejects_bad_source_tier_before_db(bad_tier: Any) -> None:
    with pytest.raises(ValueError):
        record_attribute_value(
            _UnreachableSession(),  # type: ignore[arg-type]
            1,
            INT_ATTR,
            1,
            source_tier=bad_tier,
        )


@pytest.mark.parametrize(
    "bad_evidence",
    [
        "abc",
        "",
        b"abc",
        bytearray(b"abc"),
        123,
        None,
        [(1, "q")],
        [(1, "q", True, "extra")],
        [[1, "q", True]],
        ["not-a-tuple"],
        [(0, "q", True)],
        [(-1, "q", True)],
        [(True, "q", True)],
        [(False, "q", True)],
        [("1", "q", True)],
        [(1.5, "q", True)],
        [(None, "q", True)],
        [(1, 123, True)],
        [(1, None, True)],
        [(1, b"q", True)],
        [(1, "q", 1)],
        [(1, "q", 0)],
        [(1, "q", "true")],
        [(1, "q", None)],
        [(1, "ok", True), (0, "bad", True)],
    ],
)
def test_record_attribute_value_rejects_bad_evidence_before_db(bad_evidence: Any) -> None:
    with pytest.raises(ValueError):
        record_attribute_value(
            _UnreachableSession(),  # type: ignore[arg-type]
            1,
            INT_ATTR,
            1,
            evidence=bad_evidence,
        )


@pytest.mark.parametrize(
    "bad_sources",
    [
        [],
        [(1, ("registry", "dedicated"))],
        "abc",
        123,
        {0: ("registry", "dedicated")},
        {-1: ("registry", "dedicated")},
        {True: ("registry", "dedicated")},
        {False: ("registry", "dedicated")},
        {"1": ("registry", "dedicated")},
        {1.5: ("registry", "dedicated")},
        {1: ("registry",)},
        {1: ("registry", "dedicated", "extra")},
        {1: ["registry", "dedicated"]},
        {1: "registry"},
        {1: None},
        {1: (123, "dedicated")},
        {1: (True, "dedicated")},
        {1: ("registry", 123)},
        {1: ("registry", False)},
    ],
)
def test_record_attribute_value_rejects_bad_evidence_sources_before_db(bad_sources: Any) -> None:
    with pytest.raises(ValueError):
        record_attribute_value(
            _UnreachableSession(),  # type: ignore[arg-type]
            1,
            INT_ATTR,
            1,
            evidence_sources=bad_sources,
        )


_DT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


@pytest.mark.parametrize(
    "bad_receipt",
    [
        "src",
        ("src", _DT),
        ("src", _DT, "abc", "extra"),
        ["src", _DT, "abc"],
        123,
        ("", _DT, "abc"),
        ("   ", _DT, "abc"),
        ("a\nb", _DT, "abc"),
        ("a\rb", _DT, "abc"),
        (None, _DT, "abc"),
        (123, _DT, "abc"),
        ("src", date(2026, 1, 2), "abc"),
        ("src", "2026-01-02T03:04:05+00:00", "abc"),
        ("src", 123, "abc"),
        ("src", None, "abc"),
        ("src", _DT, ""),
        ("src", _DT, "   "),
        ("src", _DT, "ab\ncd"),
        ("src", _DT, "ab\rcd"),
        ("src", _DT, None),
        ("src", _DT, 123),
    ],
)
def test_record_attribute_value_rejects_bad_register_receipt_before_db(bad_receipt: Any) -> None:
    with pytest.raises(ValueError):
        record_attribute_value(
            _UnreachableSession(),  # type: ignore[arg-type]
            1,
            INT_ATTR,
            1,
            source_tier="registry",
            register_receipt=bad_receipt,
        )


@pytest.mark.parametrize(
    "fetched_utc",
    [datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC), datetime(2026, 1, 2, 3, 4, 5)],
)
def test_record_attribute_value_accepts_aware_and_naive_receipt_datetime(
    engine, fetched_utc: datetime
) -> None:
    with Session(engine) as session, session.begin():
        row_id = record_attribute_value(
            session,
            1,
            INT_ATTR,
            10,
            source_tier="registry",
            register_receipt=("business_register", fetched_utc, "deadbeef"),
        )
    with Session(engine) as session:
        receipts = attribute_value_receipts_many(session, [row_id])
    assert receipts[row_id]["receipt"]["register_source"] == "business_register"
    assert receipts[row_id]["receipt"]["register_sha256"] == "deadbeef"
    assert receipts[row_id]["receipt"]["register_fetched_utc"] == "2026-01-02T03:04:05+00:00"


def test_record_attribute_value_accepts_evidence_generator(engine) -> None:
    gen = (item for item in [(7, "twelve", True), (9, "about 12", False)])
    with Session(engine) as session, session.begin():
        row_id = record_attribute_value(
            session,
            1,
            INT_ATTR,
            12,
            evidence=gen,  # type: ignore[arg-type]
            evidence_sources={7: ("marketing_page", "dedicated"), 9: (None, None)},
        )
    with Session(engine) as session:
        found = attribute_evidence_many(session, [row_id])
    assert [
        (e.chunk_id, e.quote, e.grounded, e.source_tier, e.page_kind) for e in found[row_id]
    ] == [
        (7, "twelve", True, "marketing_page", "dedicated"),
        (9, "about 12", False, None, None),
    ]


@pytest.mark.parametrize("bad_id", [0, -1, True, False, "1", 1.5, None])
def test_current_attribute_values_rejects_bad_entity_id_before_db(bad_id: Any) -> None:
    with pytest.raises(ValueError):
        current_attribute_values(_UnreachableSession(), bad_id)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "fn",
    [
        attribute_evidence_many,
        current_attribute_value_rows_many,
        attribute_value_receipts_many,
        current_attribute_values_many,
    ],
)
@pytest.mark.parametrize(
    "bad_ids",
    [
        "1",
        "",
        b"1",
        bytearray(b"1"),
        None,
        123,
        [0],
        [-1],
        [True],
        [False],
        ["1"],
        [1, True],
        [1, 0],
        [1, None],
        [1, 1.5],
    ],
)
def test_many_readers_reject_bad_ids_before_db(fn: Any, bad_ids: Any) -> None:
    with pytest.raises(ValueError):
        fn(_UnreachableSession(), bad_ids)


@pytest.mark.parametrize(
    "fn",
    [
        attribute_evidence_many,
        current_attribute_value_rows_many,
        attribute_value_receipts_many,
        current_attribute_values_many,
    ],
)
def test_many_readers_empty_returns_empty_without_db(fn: Any) -> None:
    assert fn(_UnreachableSession(), []) == {}
    assert fn(_UnreachableSession(), ()) == {}
    assert fn(_UnreachableSession(), (x for x in ())) == {}


def test_many_readers_accept_generator_ids(engine) -> None:
    with Session(engine) as session, session.begin():
        row_id = record_attribute_value(
            session,
            1,
            INT_ATTR,
            42,
            evidence=[(5, "forty-two", True)],
            source_tier="registry",
            register_receipt=("reg", _DT, "abc123"),
        )
    with Session(engine) as session:
        assert current_attribute_values_many(session, (i for i in [1])) == {1: {"headcount": 42}}  # type: ignore[arg-type]
        assert current_attribute_value_rows_many(session, (i for i in [1])) == {  # type: ignore[arg-type]
            1: {"headcount": (row_id, 42, None, None)}
        }
        assert list(attribute_evidence_many(session, (i for i in [row_id]))) == [row_id]  # type: ignore[arg-type]
        assert list(attribute_value_receipts_many(session, (i for i in [row_id]))) == [row_id]  # type: ignore[arg-type]
