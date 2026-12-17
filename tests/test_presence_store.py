"""Tests for ``core.presence_store`` (MP-01); SQLite only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from core.entity_store import Entity
from core.presence_store import (
    MarketPresenceRow,
    check_presence,
    layer_ids_for,
    presence_evidence_many,
    presences_many,
    record_presence,
)
from core.runs import create_all
from core.scope_pack import load_scope_pack

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"


@pytest.fixture
def engine(tmp_path) -> Engine:
    engine = create_engine(f"sqlite:///{tmp_path}/p.sqlite")
    create_all(engine)
    with Session(engine) as session, session.begin():
        for i in (1, 2, 3):
            session.add(
                Entity(id=i, scope_id="s", name=f"e{i}", primary_domain=f"e{i}.example",
                       status="unscreened")
            )  # fmt: skip
    try:
        yield engine
    finally:
        engine.dispose()


def count(engine: Engine) -> int:
    with engine.connect() as conn:
        return conn.execute(sa.select(sa.func.count()).select_from(MarketPresenceRow)).scalar_one()


def test_record_and_read_back_idempotent(engine):
    first = record_presence(engine, 1, "XA", "hq")
    assert record_presence(engine, 1, "XA", "hq") == first
    with Session(engine) as session, session.begin():
        record_presence(session, 1, "XB", "sales")
    assert count(engine) == 2
    assert presences_many(engine, [1]) == {1: [("XA", "hq"), ("XB", "sales")]}


@pytest.mark.parametrize(
    ("country", "kind"), [("XA", "office"), ("xa", "hq"), ("XAA", "hq"), ("", "hq")]
)
def test_invalid_values_raise(engine, country, kind):
    with pytest.raises(ValueError):
        record_presence(engine, 1, country, kind)
    assert count(engine) == 0


def test_presences_many_batches_and_omits_missing(engine):
    record_presence(engine, 1, "XA", "hq")
    record_presence(engine, 2, "XC", "remote")
    record_presence(engine, 2, "XB", "site")
    assert presences_many(engine, [1, 2, 3, 99]) == {
        1: [("XA", "hq")],
        2: [("XB", "site"), ("XC", "remote")],
    }
    assert presences_many(engine, []) == {}


def test_presences_many_is_one_query(engine):
    record_presence(engine, 1, "XA", "hq")
    statements: list[str] = []
    sa.event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    presences_many(engine, [1, 2, 3])
    assert len(statements) == 1


@pytest.mark.parametrize(
    ("countries", "expected"),
    [
        (["XA"], ["home", "region", "global"]),
        (["XB"], ["region", "global"]),
        (["ZZ"], ["global"]),
        ([], []),
    ],
)
def test_layer_ids_for_example_layers(countries, expected):
    layers = load_scope_pack(EXAMPLE_SCOPE).scope.layers
    assert layer_ids_for(layers, countries) == expected


def test_record_with_evidence_reads_back(engine):
    row_id = record_presence(engine, 1, "XA", "hq", evidence_id=7)
    assert presence_evidence_many(engine, [1]) == {1: [("XA", "hq", 7)]}
    assert presences_many(engine, [1]) == {1: [("XA", "hq")]}
    assert record_presence(engine, 1, "XA", "hq") == row_id


def test_null_evidence_then_evidence_fills_it(engine):
    row_id = record_presence(engine, 1, "XA", "hq")
    assert record_presence(engine, 1, "XA", "hq", evidence_id=5) == row_id
    assert presence_evidence_many(engine, [1]) == {1: [("XA", "hq", 5)]}


def test_evidence_then_other_evidence_keeps_first(engine):
    row_id = record_presence(engine, 1, "XA", "hq", evidence_id=5)
    assert record_presence(engine, 1, "XA", "hq", evidence_id=9) == row_id
    assert presence_evidence_many(engine, [1]) == {1: [("XA", "hq", 5)]}


def test_presence_evidence_many_multi_entity_and_empty(engine):
    record_presence(engine, 1, "XB", "sales")
    record_presence(engine, 2, "XA", "site", evidence_id=3)
    assert presence_evidence_many(engine, [1, 2, 3]) == {
        1: [("XB", "sales", None)],
        2: [("XA", "site", 3)],
    }
    assert presence_evidence_many(engine, []) == {}


class _UnreachableEngine:
    """Sentinel engine that fails loudly if a store opens a DB session/connection."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"DB engine must not be touched (accessed {name!r})")


class _EqHq:
    """Non-str object that compares equal to 'hq'."""

    def __eq__(self, other: object) -> bool:
        return other == "hq"


@pytest.mark.parametrize("bad_type", [None, 123, True, ["hq"], _EqHq()])
def test_check_presence_rejects_non_str_type(bad_type: Any) -> None:
    with pytest.raises(ValueError):
        check_presence("XA", bad_type)


@pytest.mark.parametrize("bad_id", [0, -1, True, False, "1", 1.5, None])
def test_record_presence_rejects_bad_entity_id_before_db(bad_id: Any) -> None:
    with pytest.raises(ValueError):
        record_presence(_UnreachableEngine(), bad_id, "XA", "hq")  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_ev", [0, -1, True, False, "7", 1.5])
def test_record_presence_rejects_bad_evidence_id_before_db(bad_ev: Any) -> None:
    with pytest.raises(ValueError):
        record_presence(
            _UnreachableEngine(),  # type: ignore[arg-type]
            1,
            "XA",
            "hq",
            evidence_id=bad_ev,
        )


@pytest.mark.parametrize(
    ("country", "presence_type", "basis"),
    [
        (None, "hq", None),
        ("XA", None, None),
        ("XA", _EqHq(), None),
        ("XA", "hq", "guessed"),
    ],
)
def test_record_presence_rejects_bad_fields_before_db(
    country: Any, presence_type: Any, basis: Any
) -> None:
    with pytest.raises(ValueError):
        record_presence(
            _UnreachableEngine(),  # type: ignore[arg-type]
            1,
            country,
            presence_type,
            basis=basis,
        )


@pytest.mark.parametrize("fn", [presences_many, presence_evidence_many])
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
def test_many_readers_reject_bad_entity_ids_before_db(fn: Any, bad_ids: Any) -> None:
    with pytest.raises(ValueError):
        fn(_UnreachableEngine(), bad_ids)


@pytest.mark.parametrize("fn", [presences_many, presence_evidence_many])
def test_many_readers_empty_returns_empty_without_db(fn: Any) -> None:
    assert fn(_UnreachableEngine(), []) == {}
    assert fn(_UnreachableEngine(), ()) == {}


@pytest.mark.parametrize(
    "bad_countries",
    ["XA", "", b"XA", bytearray(b"XA"), None, 123, [123], ["XA", None], [True], [b"XA"]],
)
def test_layer_ids_for_rejects_invalid_countries(bad_countries: Any) -> None:
    layers = load_scope_pack(EXAMPLE_SCOPE).scope.layers
    with pytest.raises(ValueError):
        layer_ids_for(layers, bad_countries)
