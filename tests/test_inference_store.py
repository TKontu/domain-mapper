"""SO-04 option B step 2: inference record and premises for ``inferred`` values; SQLite only."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from core.assessment_store import EvidenceRow, InferencePremiseRow, InferenceRow, check_basis
from core.attribute_store import AttributeValueRow, record_attribute_value
from core.inference_store import Premise, inference_many, inferred_ceiling, record_inferred
from core.presence_store import record_presence
from core.runs import create_all
from core.scope_pack import Attribute

INT_ATTR = Attribute(id="headcount", label="Headcount", type="int")
REGISTRY = Premise(kind="register_entry", source_tier="registry", source_ref="reg:123@2026-01-01")


@pytest.fixture
def engine(tmp_path) -> Engine:
    engine = create_engine(f"sqlite:///{tmp_path}/dm.sqlite")
    create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def _count(session: Session, row: type) -> int:
    return session.scalar(sa.select(sa.func.count()).select_from(row)) or 0


@pytest.mark.parametrize(
    ("premises", "expected"),
    [
        ([REGISTRY], "medium"),
        ([REGISTRY, Premise("page", "marketing_page", 1, page_kind="about")], "low"),
        ([Premise("page", "marketing_page", 1, page_kind="dedicated")], "low"),
        ([Premise("note", "expert_note", source_ref="note:1")], "medium"),
        ([Premise("page", "third_party", 1)], "low"),
    ],
)
def test_ceiling_one_step_below_lowest_premise(premises, expected) -> None:
    assert inferred_ceiling(premises) == expected


def test_direct_writers_still_refuse_inferred(engine) -> None:
    with pytest.raises(ValueError, match="inference record"):
        check_basis("inferred")
    with Session(engine) as session:
        with pytest.raises(ValueError, match="inference record"):
            record_attribute_value(session, 1, INT_ATTR, 5, basis="inferred")
        with pytest.raises(ValueError, match="inference record"):
            record_presence(session, 1, "XB", "hq", basis="inferred")


def test_inferred_write_stores_mark_record_and_ceiling(engine) -> None:
    with Session(engine) as session, session.begin():
        value_id, inference_id = record_inferred(
            session,
            "attribute_value",
            lambda b: record_attribute_value(session, 7, INT_ATTR, 40, basis=b),
            rule_or_model="sum-of-sites",
            version="1",
            premises=[REGISTRY],
        )
    with Session(engine) as session:
        assert session.get(AttributeValueRow, value_id).basis == "inferred"  # type: ignore[union-attr]
        inf = session.get(InferenceRow, inference_id)
        assert inf is not None
        assert (inf.value_table, inf.value_id, inf.ceiling) == (
            "attribute_value",
            value_id,
            "medium",
        )
        assert inf.run_id is None and inf.check_outcome is None
        # source_ref premise with no evidence row
        assert _count(session, EvidenceRow) == 0
        records = inference_many(session, "attribute_value", [value_id, 999])
    assert list(records) == [value_id]
    (record,) = records[value_id]
    assert record.premises == (REGISTRY,)
    assert record.rule_or_model == "sum-of-sites" and record.version == "1"
    # basis stays inferred-only-with-record outside the helper
    with pytest.raises(ValueError):
        check_basis("inferred")


def test_premise_with_evidence_row(engine) -> None:
    with Session(engine) as session, session.begin():
        stated = record_attribute_value(
            session, 7, INT_ATTR, 10, basis="stated", evidence=[(3, "ten people", True)]
        )
        ev_id = session.scalar(sa.select(EvidenceRow.id))
        value_id, _ = record_inferred(
            session,
            "attribute_value",
            lambda b: record_attribute_value(session, 7, INT_ATTR, 12, basis=b),
            rule_or_model="model-x",
            version="2",
            premises=[
                Premise("evidence", "marketing_page", evidence_id=ev_id, page_kind="dedicated")
            ],
        )
    with Session(engine) as session:
        assert session.get(AttributeValueRow, stated).basis == "stated"  # type: ignore[union-attr]
        (record,) = inference_many(session, "attribute_value", [value_id])[value_id]
    assert record.ceiling == "low"
    assert record.premises[0].evidence_id == ev_id


@pytest.mark.parametrize(
    "premises",
    [[], [Premise("x", "registry")], [Premise("", "registry", source_ref="r")]],
)
def test_refused_without_valid_premises_writes_nothing(engine, premises) -> None:
    called: list[str] = []
    with Session(engine) as session, session.begin():
        with pytest.raises(ValueError):
            record_inferred(
                session,
                "attribute_value",
                lambda b: called.append(b) or 1,  # type: ignore[func-returns-value]
                rule_or_model="r",
                version="1",
                premises=premises,
            )
    assert called == []
    with Session(engine) as session:
        assert _count(session, AttributeValueRow) == 0
        assert _count(session, InferenceRow) == 0
        assert _count(session, InferencePremiseRow) == 0


def test_unknown_premise_tier_refused(engine) -> None:
    with pytest.raises(ValueError, match="unknown source tier"):
        inferred_ceiling([Premise("x", "rumour", source_ref="r")])


def test_inference_many_empty_and_presence_table(engine) -> None:
    with Session(engine) as session, session.begin():
        assert inference_many(session, "market_presence", []) == {}
        pid, _ = record_inferred(
            session,
            "market_presence",
            lambda b: record_presence(session, 7, "XB", "hq", basis=b),
            rule_or_model="r",
            version="1",
            premises=[REGISTRY],
        )
        assert inference_many(session, "attribute_value", [pid]) == {}
        assert list(inference_many(session, "market_presence", [pid])) == [pid]


class _BrokenSession:
    def __getattr__(self, name: str):
        raise AssertionError(f"session.{name} must not be touched")


@pytest.mark.parametrize(
    "bad_premises",
    [
        "",
        "abc",
        b"abc",
        bytearray(b"abc"),
        None,
        123,
        {1: 2},
        [],
        [object()],
        [REGISTRY, "not_a_premise"],
        [Premise("x", 123, source_ref="r")],  # type: ignore[arg-type]
        [Premise("x", [], source_ref="r")],  # type: ignore[arg-type]
        [Premise("x", "marketing_page", source_ref="r", page_kind=123)],  # type: ignore[arg-type]
        [Premise("x", "marketing_page", source_ref="r", page_kind=[])],  # type: ignore[arg-type]
    ],
)
def test_inferred_ceiling_rejects_invalid_inputs(bad_premises) -> None:
    with pytest.raises(ValueError):
        inferred_ceiling(bad_premises)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"value_table": ""},
        {"value_table": "   "},
        {"value_table": "attribute_value\n"},
        {"value_table": "attribute_value\r"},
        {"value_table": 123},
        {"value_table": None},
        {"write_value": None},
        {"write_value": "not_callable"},
        {"write_value": 123},
        {"rule_or_model": ""},
        {"rule_or_model": "   "},
        {"rule_or_model": "r\n1"},
        {"rule_or_model": "r\r1"},
        {"rule_or_model": 123},
        {"rule_or_model": None},
        {"version": ""},
        {"version": "   "},
        {"version": "1\n2"},
        {"version": "1\r2"},
        {"version": 123},
        {"version": None},
        {"run_id": True},
        {"run_id": False},
        {"run_id": 0},
        {"run_id": -1},
        {"run_id": "1"},
        {"run_id": 1.5},
        {"premises": ""},
        {"premises": "abc"},
        {"premises": b"abc"},
        {"premises": bytearray(b"abc")},
        {"premises": None},
        {"premises": 123},
        {"premises": []},
        {"premises": [object()]},
        {"premises": [Premise("", "registry", source_ref="r")]},
        {"premises": [Premise("   ", "registry", source_ref="r")]},
        {"premises": [Premise("k\n1", "registry", source_ref="r")]},
        {"premises": [Premise("k\r1", "registry", source_ref="r")]},
        {"premises": [Premise(123, "registry", source_ref="r")]},  # type: ignore[arg-type]
        {"premises": [Premise("k", "rumour", source_ref="r")]},
        {"premises": [Premise("k", 123, source_ref="r")]},  # type: ignore[arg-type]
        {"premises": [Premise("k", "registry")]},
        {"premises": [Premise("k", "registry", evidence_id=True)]},  # type: ignore[arg-type]
        {"premises": [Premise("k", "registry", evidence_id=False)]},  # type: ignore[arg-type]
        {"premises": [Premise("k", "registry", evidence_id=0)]},
        {"premises": [Premise("k", "registry", evidence_id=-1)]},
        {"premises": [Premise("k", "registry", evidence_id="1")]},  # type: ignore[arg-type]
        {"premises": [Premise("k", "registry", source_ref="")]},
        {"premises": [Premise("k", "registry", source_ref="   ")]},
        {"premises": [Premise("k", "registry", source_ref="ref\n1")]},
        {"premises": [Premise("k", "registry", source_ref="ref\r1")]},
        {"premises": [Premise("k", "registry", evidence_id=1, source_ref="")]},
        {"premises": [Premise("k", "registry", evidence_id=1, source_ref="   ")]},
        {"premises": [Premise("k", "registry", evidence_id=1, source_ref=123)]},  # type: ignore[arg-type]
        {"premises": [Premise("k", "marketing_page", source_ref="r", page_kind="")]},
        {"premises": [Premise("k", "marketing_page", source_ref="r", page_kind="   ")]},
        {"premises": [Premise("k", "marketing_page", source_ref="r", page_kind="dedicated\n")]},
        {"premises": [Premise("k", "marketing_page", source_ref="r", page_kind="dedicated\r")]},
        {"premises": [Premise("k", "marketing_page", source_ref="r", page_kind="bogus")]},
        {"premises": [Premise("k", "marketing_page", source_ref="r", page_kind=123)]},  # type: ignore[arg-type]
    ],
)
def test_record_inferred_rejects_invalid_inputs_before_writer_or_session(kwargs) -> None:
    called: list[str] = []

    def writer(basis: str) -> int:
        called.append(basis)
        return 1

    params: dict[str, object] = {
        "value_table": "attribute_value",
        "write_value": writer,
        "rule_or_model": "r",
        "version": "1",
        "premises": [REGISTRY],
        "run_id": None,
    }
    params.update(kwargs)
    with pytest.raises(ValueError):
        record_inferred(
            _BrokenSession(),  # type: ignore[arg-type]
            params["value_table"],  # type: ignore[arg-type]
            params["write_value"],  # type: ignore[arg-type]
            rule_or_model=params["rule_or_model"],  # type: ignore[arg-type]
            version=params["version"],  # type: ignore[arg-type]
            premises=params["premises"],  # type: ignore[arg-type]
            run_id=params["run_id"],  # type: ignore[arg-type]
        )
    assert called == []


@pytest.mark.parametrize(
    ("value_table", "value_ids"),
    [
        ("", [1]),
        ("   ", [1]),
        ("attribute_value\n", [1]),
        ("attribute_value\r", [1]),
        (123, [1]),
        (None, [1]),
        ("attribute_value", "12"),
        ("attribute_value", b"12"),
        ("attribute_value", bytearray(b"12")),
        ("attribute_value", None),
        ("attribute_value", 123),
        ("attribute_value", {1: 2}),
        ("attribute_value", [True]),
        ("attribute_value", [False]),
        ("attribute_value", [0]),
        ("attribute_value", [-1]),
        ("attribute_value", ["1"]),
        ("attribute_value", [1, True]),
        ("attribute_value", [1, 0]),
    ],
)
def test_inference_many_rejects_invalid_inputs_before_session(value_table, value_ids) -> None:
    with pytest.raises(ValueError):
        inference_many(_BrokenSession(), value_table, value_ids)  # type: ignore[arg-type]


def test_inference_many_empty_ids_does_not_touch_session() -> None:
    assert inference_many(_BrokenSession(), "attribute_value", []) == {}  # type: ignore[arg-type]
