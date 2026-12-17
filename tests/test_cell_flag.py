"""Tests for RD-00 / D-017 ``core.cell_flag`` and ``landscape flag add|list|resolve``."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from typer.testing import CliRunner

from app import cli
from core import cell_flag as cf
from core.migrate import migrate_additive
from tests.test_support_check import CRIT, TEXT, _cell, _run
from tests.test_understand import EXAMPLE_SCOPE, engine, seed  # noqa: F401


def _cells(engine) -> str:  # noqa: F811
    with engine.connect() as conn:
        rows = [
            conn.execute(sa.text(f"SELECT * FROM {t} ORDER BY id")).fetchall()
            for t in ("assessment", "evidence", "support_check")
        ]
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def _env(monkeypatch, engine) -> None:  # noqa: F811
    monkeypatch.setattr(cli, "_open_engine", lambda settings: engine)
    monkeypatch.setattr(engine, "dispose", lambda: None)


def _invoke(*args: str):
    return CliRunner().invoke(cli.app, ["flag", *args, "--scope", str(EXAMPLE_SCOPE)])


def _fixture(engine) -> int:  # noqa: F811
    eid, chunks = seed(engine, "acme", {"/terms": [TEXT]})
    _cell(engine, _run(engine), eid, chunks["/terms"][0])
    return eid


@pytest.mark.parametrize("ref", ["\u00b2", "\u0661", "99999999999999999999", ""])
def test_find_entity_odd_refs_refused(engine, ref: str) -> None:  # noqa: F811
    _fixture(engine)
    with pytest.raises(cf.FlagError):
        cf.find_entity(engine, "example", ref)


def test_tables_created_additively(engine) -> None:  # noqa: F811
    with engine.begin() as conn:
        conn.execute(sa.text("DROP TABLE cell_flag_resolution"))
        conn.execute(sa.text("DROP TABLE cell_flag"))
    migrate_additive(engine)
    names = set(sa.inspect(engine).get_table_names())
    assert {"cell_flag", "cell_flag_resolution"} <= names


def test_add_list_resolve_round_trip(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    eid = _fixture(engine)
    _env(monkeypatch, engine)
    before = _cells(engine)
    args = ["--entity", "acme", "--criterion", CRIT.id]
    res = _invoke("add", *args, "--reason", "quote is about a parent", "--source", "reader")
    assert res.exit_code == 0, res.output
    assert "flag 1 " in res.output
    res = _invoke("add", "--entity", str(eid), "--criterion", CRIT.id, "--reason", "second")
    assert res.exit_code == 0, res.output
    out = tmp_path / "q.json"
    res = _invoke("list", "--out", str(out))
    assert res.exit_code == 0, res.output
    assert f"entity {eid} acme criterion {CRIT.id} status strong" in res.output
    rows = json.loads(out.read_text())["flags"]
    assert [r["id"] for r in rows] == [1, 2]
    assert rows[0]["source"] == "reader" and rows[1]["source"] == cf.DEFAULT_SOURCE
    assert rows[0]["cell_flags"] == 2 and rows[0]["status"] == "strong"
    assert rows[0]["age_days"] == 0 and rows[0]["resolved"] is False
    res = _invoke("resolve", "1", "--note", "value correct; quote fine")
    assert res.exit_code == 0, res.output
    rows = json.loads((_invoke("list", "--out", str(out)), out.read_text())[1])["flags"]
    assert rows[0]["resolved"] is True and rows[0]["resolution"] == "value correct; quote fine"
    assert _cells(engine) == before


def test_list_open_filters(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine)
    _env(monkeypatch, engine)
    for r in ("a", "b"):
        _invoke("add", "--entity", "acme", "--criterion", CRIT.id, "--reason", r)
    _invoke("resolve", "1", "--note", "done")
    out = tmp_path / "q.json"
    res = _invoke("list", "--open", "--out", str(out))
    assert res.exit_code == 0, res.output
    assert [r["id"] for r in json.loads(out.read_text())["flags"]] == [2]


def test_unknown_entity_or_criterion_refused(monkeypatch, engine) -> None:  # noqa: F811
    _fixture(engine)
    _env(monkeypatch, engine)
    res = _invoke("add", "--entity", "nobody", "--criterion", CRIT.id, "--reason", "x")
    assert res.exit_code == 2 and "unknown entity" in res.output
    res = _invoke("add", "--entity", "acme", "--criterion", "no_such", "--reason", "x")
    assert res.exit_code == 2 and "unknown criterion" in res.output
    res = _invoke("add", "--entity", "acme", "--criterion", CRIT.id, "--reason", " ")
    assert res.exit_code == 2
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT COUNT(*) FROM cell_flag")).scalar() == 0


def test_resolve_twice_or_unknown_refused(monkeypatch, engine) -> None:  # noqa: F811
    _fixture(engine)
    _env(monkeypatch, engine)
    _invoke("add", "--entity", "acme", "--criterion", CRIT.id, "--reason", "x")
    assert _invoke("resolve", "1", "--note", "ok").exit_code == 0
    res = _invoke("resolve", "1", "--note", "again")
    assert res.exit_code == 2 and "already resolved" in res.output
    res = _invoke("resolve", "9", "--note", "x")
    assert res.exit_code == 2 and "unknown flag" in res.output


def test_resolve_other_scope_flag_refused(monkeypatch, engine) -> None:  # noqa: F811
    _fixture(engine)
    _env(monkeypatch, engine)
    _invoke("add", "--entity", "acme", "--criterion", CRIT.id, "--reason", "x")
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE cell_flag SET scope_id = 'other-scope' WHERE id = 1"))
    res = _invoke("resolve", "1", "--note", "x")
    assert res.exit_code == 2 and "unknown flag" in res.output
    with pytest.raises(cf.FlagError, match="unknown flag"):
        cf.resolve_flag(engine, 1, "x", scope_id="not-this-one")
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT COUNT(*) FROM cell_flag_resolution")).scalar() == 0


def test_concurrent_resolve_refused_not_integrity_error(monkeypatch, engine) -> None:  # noqa: F811
    _fixture(engine)
    _env(monkeypatch, engine)
    _invoke("add", "--entity", "acme", "--criterion", CRIT.id, "--reason", "x")
    with engine.connect() as conn:
        scope_id = conn.execute(sa.text("SELECT scope_id FROM cell_flag WHERE id = 1")).scalar()
    real_scalar = cf.Session.scalar

    def racing_scalar(self, stmt, *a, **k):
        # The "already resolved" check sees nothing, then a rival resolution lands.
        if "cell_flag_resolution" in str(stmt):
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "INSERT INTO cell_flag_resolution (flag_id, note, source, created_at)"
                        " VALUES (1, 'rival', 'other', CURRENT_TIMESTAMP)"
                    )
                )
            return None
        return real_scalar(self, stmt, *a, **k)

    monkeypatch.setattr(cf.Session, "scalar", racing_scalar)
    with pytest.raises(cf.FlagError, match="flag 1 already resolved"):
        cf.resolve_flag(engine, 1, "mine", scope_id=scope_id)
    with engine.connect() as conn:
        notes = conn.execute(sa.text("SELECT note FROM cell_flag_resolution")).scalars().all()
    assert notes == ["rival"]


class _BrokenEngine:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"engine.{name} must not be touched")


_BAD_IDENTIFIERS: list[Any] = [None, 123, True, b"x", "", "   ", "a\nb", "a\rb"]
_BAD_TEXTS: list[Any] = [None, 123, True, b"x", ["x"], "", "   ", "\t\n"]


@pytest.mark.parametrize("bad", _BAD_TEXTS)
def test_text_rejects_invalid_values(bad: Any) -> None:
    with pytest.raises(cf.FlagError):
        cf._text(bad, "reason")


def test_text_strips_and_allows_multiline() -> None:
    assert cf._text("  line1\nline2  ", "reason") == "line1\nline2"


@pytest.mark.parametrize("bad_scope", _BAD_IDENTIFIERS)
def test_find_entity_rejects_invalid_scope_before_db(bad_scope: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.find_entity(broken, bad_scope, "acme")


@pytest.mark.parametrize("bad_ref", _BAD_IDENTIFIERS)
def test_find_entity_rejects_invalid_ref_before_db(bad_ref: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.find_entity(broken, "example", bad_ref)


@pytest.mark.parametrize("bad_scope", _BAD_IDENTIFIERS)
def test_add_flag_rejects_invalid_scope_before_db(bad_scope: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.add_flag(broken, bad_scope, "acme", CRIT.id, {CRIT.id}, "reason")


@pytest.mark.parametrize("bad_ref", _BAD_IDENTIFIERS)
def test_add_flag_rejects_invalid_entity_ref_before_db(bad_ref: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.add_flag(broken, "example", bad_ref, CRIT.id, {CRIT.id}, "reason")


@pytest.mark.parametrize("bad_crit", _BAD_IDENTIFIERS)
def test_add_flag_rejects_invalid_criterion_id_before_db(bad_crit: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.add_flag(broken, "example", "acme", bad_crit, {CRIT.id}, "reason")


@pytest.mark.parametrize(
    "bad_criteria",
    [
        None,
        123,
        True,
        CRIT.id,
        CRIT.id.encode(),
        bytearray(CRIT.id.encode()),
        [123],
        {CRIT.id, None},
    ],
)
def test_add_flag_rejects_invalid_criteria_before_db(bad_criteria: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.add_flag(broken, "example", "acme", CRIT.id, bad_criteria, "reason")


@pytest.mark.parametrize("bad_reason", _BAD_TEXTS)
def test_add_flag_rejects_invalid_reason_before_db(bad_reason: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.add_flag(broken, "example", "acme", CRIT.id, {CRIT.id}, bad_reason)


@pytest.mark.parametrize("bad_source", _BAD_TEXTS)
def test_add_flag_rejects_invalid_source_before_db(bad_source: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.add_flag(broken, "example", "acme", CRIT.id, {CRIT.id}, "reason", bad_source)


def test_add_flag_accepts_non_set_iterable_criteria(engine) -> None:  # noqa: F811
    _fixture(engine)
    flag_id = cf.add_flag(engine, "example", "acme", CRIT.id, (c for c in [CRIT.id]), "reason")
    assert flag_id == 1


@pytest.mark.parametrize("bad_scope", _BAD_IDENTIFIERS)
def test_resolve_flag_rejects_invalid_scope_before_db(bad_scope: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.resolve_flag(broken, 1, "note", scope_id=bad_scope)


@pytest.mark.parametrize("bad_id", [True, False, 0, -1, -99, "1", 1.5, None])
def test_resolve_flag_rejects_invalid_flag_id_before_db(bad_id: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.resolve_flag(broken, bad_id, "note", scope_id="example")


@pytest.mark.parametrize("bad_note", _BAD_TEXTS)
def test_resolve_flag_rejects_invalid_note_before_db(bad_note: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.resolve_flag(broken, 1, bad_note, scope_id="example")


@pytest.mark.parametrize("bad_source", _BAD_TEXTS)
def test_resolve_flag_rejects_invalid_source_before_db(bad_source: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.resolve_flag(broken, 1, "note", bad_source, scope_id="example")


@pytest.mark.parametrize("bad_created", [None, "2026-01-01", date(2026, 1, 1), 123, True])
def test_age_days_rejects_non_datetime_created(bad_created: Any) -> None:
    with pytest.raises(cf.FlagError):
        cf.age_days(bad_created, datetime(2026, 1, 2, tzinfo=UTC))


@pytest.mark.parametrize(
    "bad_now",
    [None, "2026-01-02", date(2026, 1, 2), 123, True, datetime(2026, 1, 2, 0, 0, 0)],
)
def test_age_days_rejects_invalid_or_naive_now(bad_now: Any) -> None:
    with pytest.raises(cf.FlagError):
        cf.age_days(datetime(2026, 1, 1, tzinfo=UTC), bad_now)


def test_age_days_accepts_naive_or_aware_created_with_aware_now() -> None:
    now = datetime(2026, 1, 4, tzinfo=UTC)
    assert cf.age_days(datetime(2026, 1, 1), now) == 3
    assert cf.age_days(datetime(2026, 1, 1, tzinfo=UTC), now) == 3
    assert cf.age_days(datetime(2026, 1, 10, tzinfo=UTC), now) == 0


@pytest.mark.parametrize("bad_scope", _BAD_IDENTIFIERS)
def test_queue_rejects_invalid_scope_before_db(bad_scope: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.queue(broken, bad_scope)


@pytest.mark.parametrize("bad_open", [0, 1, "true", None, []])
def test_queue_rejects_non_bool_open_only_before_db(bad_open: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.queue(broken, "example", open_only=bad_open)


@pytest.mark.parametrize(
    "bad_now",
    [datetime(2026, 1, 2, 0, 0, 0), date(2026, 1, 2), "2026-01-02", 0, False, ""],
)
def test_queue_rejects_invalid_now_before_db(bad_now: Any) -> None:
    broken: Any = _BrokenEngine()
    with pytest.raises(cf.FlagError):
        cf.queue(broken, "example", now=bad_now)


def test_queue_accepts_explicit_aware_now(engine) -> None:  # noqa: F811
    _fixture(engine)
    cf.add_flag(engine, "example", "acme", CRIT.id, {CRIT.id}, "check")
    items = cf.queue(engine, "example", now=datetime(2099, 1, 1, tzinfo=UTC))
    assert len(items) == 1
    assert items[0].age_days > 0
