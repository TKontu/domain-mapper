"""RT-03 residual: a real locked SQLite file during a CLI owned-run abort (assignment 354/A1).

No patched close: ``presence-extract`` streams entities through StageRunner; after the first unit
the entity iterator takes an EXCLUSIVE lock from a second sqlite3 connection and raises. Closing the
run ``failed`` then hits ``database is locked``; the original error must propagate, one warning
names only the close error type, and the run row stays ``running``.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator

import sqlalchemy as sa
from sqlalchemy import create_engine

from app import cli
from core.runs import Run, WorkUnit
from tests.test_presence_extract import SCOPE, engine, invoke  # noqa: F401


class IteratorBoom(RuntimeError):
    pass


def test_real_lock_abort_keeps_original_exception(engine, tmp_path, monkeypatch, caplog):  # noqa: F811
    db = tmp_path / "dm.sqlite"
    # Short busy timeout so the locked close fails fast instead of waiting 5 s.
    monkeypatch.setenv("DM_DATABASE_URL", f"sqlite:///{db}?timeout=0.2")
    locker = sqlite3.connect(db, timeout=0.2, isolation_level=None)
    boom = IteratorBoom("iterator stopped")

    def fake_iter_entities(_engine, _scope_id) -> Iterator[object]:
        yield type("E", (), {"id": 1})()
        locker.execute("BEGIN EXCLUSIVE")
        raise boom

    monkeypatch.setattr(cli, "iter_entities", fake_iter_entities)
    try:
        with caplog.at_level(logging.WARNING, logger="core.runs"):
            result = invoke("presence-extract", "--scope", str(SCOPE), "--type", "site")
    finally:
        locker.rollback()
        locker.close()

    assert result.exception is boom, result.output
    warnings = [r for r in caplog.records if r.name == "core.runs"]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert message.endswith(": OperationalError")
    assert "sqlite" not in message and str(db) not in message

    check = create_engine(f"sqlite:///{db}")
    try:
        with check.connect() as conn:
            assert list(conn.execute(sa.select(Run.stage, Run.status))) == [
                ("presence-extract", "running")
            ]
            assert list(conn.execute(sa.select(WorkUnit.unit_key, WorkUnit.status))) == [
                ("1:site", "done")
            ]
    finally:
        check.dispose()
