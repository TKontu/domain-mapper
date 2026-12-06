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
