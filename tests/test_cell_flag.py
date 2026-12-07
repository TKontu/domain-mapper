"""Tests for RD-00 / D-017 ``core.cell_flag`` and ``landscape flag add|list|resolve``."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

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
