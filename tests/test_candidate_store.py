"""Tests for ``core.candidate_store`` (DS-02); SQLite in-memory only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone, tzinfo
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.candidate_store import Candidate, NewCandidate, record_candidates
from core.runs import create_all

T0 = datetime(2026, 11, 25, 12, 0, tzinfo=timezone(timedelta(hours=2)))


@pytest.fixture
def engine() -> sa.Engine:
    eng = sa.create_engine("sqlite://")
    create_all(eng)
    return eng


def _row(i: int, **kw: object) -> NewCandidate:
    base: dict[str, object] = {
        "name": f"Title {i}",
        "url": f"https://example.org/{i}",
        "channel": "search",
        "query": "web crawler",
        "found_at": T0,
    }
    base.update(kw)
    return NewCandidate(**base)  # type: ignore[arg-type]


def _all(engine: sa.Engine) -> list[Candidate]:
    with Session(engine) as s:
        return list(s.scalars(sa.select(Candidate).order_by(Candidate.id)))


def test_writes_rows_in_order_with_nulls(engine: sa.Engine) -> None:
    assert record_candidates(engine, [_row(1), _row(2)]) == 2
    rows = _all(engine)
    assert [r.url for r in rows] == ["https://example.org/1", "https://example.org/2"]
    r = rows[0]
    assert (r.name, r.channel, r.query) == ("Title 1", "search", "web crawler")
    assert r.found_at == T0 and r.found_at.tzinfo == UTC
    assert r.country_hint is None and r.segment_hint is None
    assert r.source_id is None and r.resolved_entity_id is None


def test_duplicates_are_kept(engine: sa.Engine) -> None:
    record_candidates(engine, [_row(1)])
    record_candidates(engine, [_row(1)])
    assert len(_all(engine)) == 2


def test_empty_input_writes_nothing(engine: sa.Engine) -> None:
    with mock.patch("core.candidate_store.Session", side_effect=AssertionError("no session")):
        assert record_candidates(engine, []) == 0
    assert _all(engine) == []


@pytest.mark.parametrize("field", ["url", "channel"])
@pytest.mark.parametrize("value", ["", "  "])
def test_blank_url_or_channel_rejected_before_session(
    engine: sa.Engine, field: str, value: str
) -> None:
    rows = [_row(1), _row(2, **{field: value})]
    with mock.patch("core.candidate_store.Session", side_effect=AssertionError("no session")):
        with pytest.raises(ValueError, match=field):
            record_candidates(engine, rows)
    assert _all(engine) == []


def test_naive_found_at_rejected_nothing_written(engine: sa.Engine) -> None:
    with mock.patch("core.candidate_store.Session", side_effect=AssertionError("no session")):
        with pytest.raises(ValueError, match="found_at"):
            record_candidates(engine, [_row(1), _row(2, found_at=datetime(2026, 1, 1))])
    assert _all(engine) == []


class _NullOffsetTz(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return "NULL"


@pytest.mark.parametrize(
    "bad_rows",
    [
        "",
        b"",
        bytearray(),
        "not-a-sequence-of-candidates",
        None,
        123,
        {"a": 1},
        (_row(1) for _ in range(1)),
    ],
)
def test_non_sequence_rows_rejected_before_session(engine: sa.Engine, bad_rows: object) -> None:
    with mock.patch("core.candidate_store.Session", side_effect=AssertionError("no session")):
        with pytest.raises(ValueError, match="rows"):
            record_candidates(engine, bad_rows)  # type: ignore[arg-type]
    assert _all(engine) == []


def test_non_new_candidate_element_rejected_before_session(engine: sa.Engine) -> None:
    with mock.patch("core.candidate_store.Session", side_effect=AssertionError("no session")):
        with pytest.raises(ValueError, match="NewCandidate"):
            record_candidates(engine, [_row(1), {"url": "https://example.org"}])  # type: ignore[list-item]
    assert _all(engine) == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", None),
        ("name", 123),
        ("url", None),
        ("url", 123),
        ("url", "https://example.org/a\nb"),
        ("url", "https://example.org/a\rb"),
        ("channel", None),
        ("channel", 123),
        ("channel", "search\ninjected"),
        ("channel", "search\rinjected"),
        ("found_at", "2026-11-25T12:00:00Z"),
        ("found_at", None),
        ("found_at", datetime(2026, 11, 25, 12, 0, tzinfo=_NullOffsetTz())),
        ("query", 123),
        ("query", ["q"]),
        ("country_hint", ""),
        ("country_hint", "   "),
        ("country_hint", 123),
        ("country_hint", "XX\nYY"),
        ("country_hint", "XX\rYY"),
        ("segment_hint", ""),
        ("segment_hint", "   "),
        ("segment_hint", 123),
        ("segment_hint", "seg\nment"),
        ("segment_hint", "seg\rment"),
        ("source_id", True),
        ("source_id", False),
        ("source_id", 0),
        ("source_id", -3),
        ("source_id", "1"),
        ("source_id", 1.5),
        ("search_meta", "not-a-dict"),
        ("search_meta", ["a"]),
        ("search_meta", 42),
    ],
)
def test_invalid_candidate_fields_rejected_before_session(
    engine: sa.Engine, field: str, value: object
) -> None:
    rows = [_row(1), _row(2, **{field: value})]
    with mock.patch("core.candidate_store.Session", side_effect=AssertionError("no session")):
        with pytest.raises(ValueError, match=field):
            record_candidates(engine, rows)
    assert _all(engine) == []


def test_valid_optional_fields_accepted(engine: sa.Engine) -> None:
    row = _row(
        1,
        name="",
        query=None,
        country_hint="XX",
        segment_hint="segment-a",
        source_id=7,
        search_meta={"returned": 10, "kept": 5},
    )
    assert record_candidates(engine, [row]) == 1
    saved = _all(engine)
    assert len(saved) == 1
    assert saved[0].country_hint == "XX"
    assert saved[0].segment_hint == "segment-a"
    assert saved[0].source_id == 7
    assert saved[0].search_meta == {"returned": 10, "kept": 5}


def test_resolved_entity_id_indexed(engine: sa.Engine) -> None:
    idx = {tuple(i["column_names"]) for i in sa.inspect(engine).get_indexes("candidate")}
    assert ("resolved_entity_id",) in idx
