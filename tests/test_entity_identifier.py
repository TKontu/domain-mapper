"""SO-10: entity_identifier store and ``identifiers-load``; neutral _example fixtures, SQLite."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.entity_identifier_store import (
    EntityIdentifierRow,
    Identifier,
    check_identifier,
    checkable,
    identifiers_many,
    normalise_confidence,
    record_identifier,
)
from core.entity_store import Entity
from core.runs import create_all
from core.scope_pack import load_scope_pack

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
HEADER = "entity_id,domain,business_id,country,legal_name,confidence,method,source,checked_utc"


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


def add_entity(engine: Engine, name: str = "Acme") -> int:
    scope_id = load_scope_pack(EXAMPLE_SCOPE).scope.id
    with Session(engine) as session, session.begin():
        entity = Entity(
            scope_id=scope_id,
            name=name,
            primary_domain=f"{name.lower()}.example",
            status="in_scope",
        )
        session.add(entity)
        session.flush()
        return entity.id


def ident(entity_id: int, confidence: str = "high", value: str = "0000000-0") -> Identifier:
    return Identifier(
        entity_id=entity_id,
        country="XX",
        scheme="business_id",
        value=value,
        confidence=confidence,
        method="register_lookup",
        source="https://register.example/x",
        checked_utc=datetime(2026, 12, 1, 12, 0),
        legal_name="Acme Oy",
    )


def count(engine: Engine) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(EntityIdentifierRow)) or 0


def test_checkable_only_high_and_medium() -> None:
    assert checkable("high") and checkable("medium")
    assert not checkable("low") and not checkable("name_matched_unconfirmed")
    assert not checkable("bogus")


def test_record_is_idempotent_and_updates(engine: Engine) -> None:
    e = add_entity(engine)
    first, created = record_identifier(engine, ident(e))
    assert created
    second, created2 = record_identifier(engine, ident(e, confidence="low", value="1111111-1"))
    assert second == first and not created2
    rows = identifiers_many(engine, [e, 999])
    assert rows[999] == []
    (row,) = rows[e]
    assert (row.value, row.confidence, row.receipt_sha256) == ("1111111-1", "low", None)


@pytest.mark.parametrize(
    "bad", [{"confidence": "sure"}, {"country": "xx"}, {"value": ""}, {"receipt_sha256": "ab"}]
)
def test_record_validates_first(engine: Engine, bad: dict[str, str]) -> None:
    e = add_entity(engine)
    with pytest.raises(ValueError):
        record_identifier(engine, Identifier(**{**ident(e).__dict__, **bad}))  # type: ignore[arg-type]
    assert count(engine) == 0


def write_csv(tmp_path: Path, rows: list[str]) -> Path:
    path = tmp_path / "ids.csv"
    path.write_text("\n".join([HEADER, *rows]) + "\n", encoding="utf-8")
    return path


def row(entity_id: int, confidence: str = "high", value: str = "0000000-0") -> str:
    return (
        f"{entity_id},acme.example,{value},XX,Acme Oy,{confidence},register_lookup,"
        "https://register.example/x,2026-12-01T12:00:00Z"
    )


def load(path: Path):
    return CliRunner().invoke(
        cli.app, ["identifiers-load", "--scope", str(EXAMPLE_SCOPE), "--csv", str(path)]
    )


def test_cli_loads_then_updates_neutral_counts(engine: Engine, tmp_path: Path) -> None:
    a, b = add_entity(engine, "Acme"), add_entity(engine, "Beta")
    path = write_csv(tmp_path, [row(a), row(b, "name_matched_unconfirmed", "")])
    result = load(path)
    assert result.exit_code == 0, result.output
    assert "loaded 2 updated 0" in result.output
    assert "high 1" in result.output and "name_matched_unconfirmed 1" in result.output
    assert "Acme" not in result.output
    result = load(write_csv(tmp_path, [row(a, "medium")]))
    assert result.exit_code == 0 and "loaded 0 updated 1" in result.output
    assert identifiers_many(engine, [a])[a][0].confidence == "medium"
    assert count(engine) == 2


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("high", "high"),
        (" Medium ", "medium"),
        ("LOW", "low"),
        ("not found", "name_matched_unconfirmed"),
        ("Name-Only", "name_matched_unconfirmed"),
        ("ambiguous", "ambiguous"),
    ],
)
def test_normalise_confidence(given: str, stored: str) -> None:
    assert normalise_confidence(given) == stored


def test_normalise_confidence_refuses_unknown_without_echo() -> None:
    with pytest.raises(ValueError) as err:
        normalise_confidence("certain")
    assert "certain" not in str(err.value)


def test_cli_loads_the_csv_vocabulary(engine: Engine, tmp_path: Path) -> None:
    a, b, c = add_entity(engine, "Acme"), add_entity(engine, "Beta"), add_entity(engine, "Gamma")
    path = write_csv(tmp_path, [row(a, "High"), row(b, "not found", ""), row(c, "ambiguous", "")])
    result = load(path)
    assert result.exit_code == 0, result.output
    assert "high 1" in result.output and "name_matched_unconfirmed 1" in result.output
    assert "ambiguous 1" in result.output and "Acme" not in result.output
    assert not checkable(identifiers_many(engine, [c])[c][0].confidence)


@pytest.mark.parametrize("kind", ["unknown_entity", "bad_confidence", "bad_header"])
def test_cli_refuses_whole_file(engine: Engine, tmp_path: Path, kind: str) -> None:
    a = add_entity(engine)
    rows = [row(a)]
    if kind == "unknown_entity":
        rows.append(row(9999))
    elif kind == "bad_confidence":
        rows.append(row(a, "certain"))
    path = write_csv(tmp_path, rows)
    if kind == "bad_header":
        path.write_text("a,b\n1,2\n", encoding="utf-8")
    result = load(path)
    assert result.exit_code == 2
    assert count(engine) == 0


def test_cli_refuses_duplicate_key_naming_lines_only(engine: Engine, tmp_path: Path) -> None:
    a, b = add_entity(engine, "Acme"), add_entity(engine, "Beta")
    path = write_csv(tmp_path, [row(a), row(b), row(a, "medium", "1111111-1")])
    result = load(path)
    assert result.exit_code == 2
    assert "duplicate identifier key on lines 2,4" in result.output
    assert "Acme" not in result.output and "1111111-1" not in result.output
    assert count(engine) == 0


def test_cli_rows_differing_only_in_key_load(engine: Engine, tmp_path: Path) -> None:
    a, b = add_entity(engine, "Acme"), add_entity(engine, "Beta")
    other_country = row(a).replace(",XX,", ",YY,")
    result = load(write_csv(tmp_path, [row(a), row(b), other_country]))
    assert result.exit_code == 0, result.output
    assert "loaded 3 updated 0" in result.output
    assert count(engine) == 3


class _UnreachableEngine:
    """Sentinel engine that fails loudly if a store opens a DB session/connection."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"DB engine must not be touched (accessed {name!r})")


@pytest.mark.parametrize("bad", [None, 123, True, ["high"], b"high"])
def test_normalise_confidence_rejects_non_str(bad: Any) -> None:
    with pytest.raises(ValueError):
        normalise_confidence(bad)


@pytest.mark.parametrize("bad_ident", [None, {}, "ident", 123])
def test_check_and_record_reject_non_identifier_before_db(bad_ident: Any) -> None:
    with pytest.raises(ValueError):
        check_identifier(bad_ident)
    with pytest.raises(ValueError):
        record_identifier(_UnreachableEngine(), bad_ident)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "overrides",
    [
        {"entity_id": 0},
        {"entity_id": -5},
        {"entity_id": True},
        {"entity_id": False},
        {"entity_id": "1"},
        {"entity_id": 1.5},
        {"entity_id": None},
        {"country": None},
        {"country": 123},
        {"confidence": None},
        {"confidence": 123},
        {"scheme": None},
        {"scheme": 123},
        {"scheme": True},
        {"scheme": "   "},
        {"scheme": "bad\nscheme"},
        {"scheme": "bad\rscheme"},
        {"method": None},
        {"method": 42},
        {"method": ""},
        {"method": "bad\nmethod"},
        {"method": "bad\rmethod"},
        {"source": None},
        {"source": ["https://example.com"]},
        {"source": "   "},
        {"source": "https://example.com/\nx"},
        {"source": "https://example.com/\rx"},
        {"value": None},
        {"value": 123},
        {"value": True},
        {"value": "000\n0"},
        {"value": "000\r0"},
        {"confidence": "name_matched_unconfirmed", "value": "bad\nval"},
        {"confidence": "ambiguous", "value": "bad\rval"},
        {"confidence": "name_matched_unconfirmed", "value": None},
        {"legal_name": 123},
        {"legal_name": True},
        {"legal_name": "Acme\nOy"},
        {"legal_name": "Acme\rOy"},
        {"checked_utc": None},
        {"checked_utc": "2026-12-01T12:00:00Z"},
        {"checked_utc": 12345},
        {"checked_utc": date(2026, 12, 1)},
        {"receipt_sha256": 123},
        {"receipt_sha256": True},
        {"receipt_sha256": b"a" * 64},
        {"receipt_sha256": "a" * 64 + "\n"},
    ],
)
def test_check_and_record_identifier_reject_invalid_fields_before_db(
    overrides: dict[str, Any],
) -> None:
    bad = Identifier(**{**ident(1).__dict__, **overrides})
    with pytest.raises(ValueError):
        check_identifier(bad)
    with pytest.raises(ValueError):
        record_identifier(_UnreachableEngine(), bad)  # type: ignore[arg-type]


def test_check_identifier_accepts_naive_and_aware_datetime_and_empty_unconfirmed() -> None:
    check_identifier(ident(1))
    check_identifier(
        Identifier(
            **{
                **ident(1, confidence="name_matched_unconfirmed", value="").__dict__,
                "checked_utc": datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
                "legal_name": None,
                "receipt_sha256": "a" * 64,
            }
        )
    )
    check_identifier(ident(1, confidence="ambiguous", value=""))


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
def test_identifiers_many_rejects_bad_entity_ids_before_db(bad_ids: Any) -> None:
    with pytest.raises(ValueError):
        identifiers_many(_UnreachableEngine(), bad_ids)  # type: ignore[arg-type]


def test_identifiers_many_empty_returns_empty_without_db() -> None:
    assert identifiers_many(_UnreachableEngine(), []) == {}
    assert identifiers_many(_UnreachableEngine(), ()) == {}
    assert identifiers_many(_UnreachableEngine(), (x for x in ())) == {}
