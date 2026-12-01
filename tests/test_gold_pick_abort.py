"""AB-03: `landscape gold-pick --clean` closes its run row FAILED on any abort; offline, SQLite."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.runs import Run, create_all

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")
LINE = "error: database unavailable (OperationalError)"


@pytest.fixture
def db_url(tmp_path, monkeypatch) -> str:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DM_CLOUD_LLM_API_KEY", "test-key")
    monkeypatch.setenv("DM_CLOUD_LLM_MODEL", "cloud-test")
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "25")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "3")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "15")
    monkeypatch.setenv("DM_CLOUD_SPEND_LEDGER", str(tmp_path / "cloud-spend.jsonl"))
    return f"sqlite:///{tmp_path}/dm.sqlite"


@pytest.fixture
def engine(db_url: str):
    engine = sa.create_engine(db_url)
    create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def pick_raises(monkeypatch, error: BaseException) -> None:
    def boom(*args, **kwargs):
        raise error

    monkeypatch.setattr(cli, "pick_cells", boom)


def invoke(db_url: str, out: Path):
    return CliRunner().invoke(
        cli.app,
        ["gold-pick", "--scope", EXAMPLE_SCOPE, "--db", db_url, "--out", str(out), "--clean"],
    )


def gold_runs(engine) -> list[Run]:
    with Session(engine) as session:
        return list(session.scalars(sa.select(Run).where(Run.stage == "gold-pick")))


def test_runtime_error_closes_run_failed_and_propagates(engine, db_url, tmp_path, monkeypatch):
    error = RuntimeError("boom")
    pick_raises(monkeypatch, error)
    result = invoke(db_url, tmp_path / "out")
    assert result.exception is error
    (run,) = gold_runs(engine)
    assert run.status == "failed"
    assert run.finished_at is not None


def test_keyboard_interrupt_exits_130_and_closes_failed(engine, db_url, tmp_path, monkeypatch):
    pick_raises(monkeypatch, KeyboardInterrupt())
    result = invoke(db_url, tmp_path / "out")
    assert result.exit_code == 130
    (run,) = gold_runs(engine)
    assert run.status == "failed"


def test_close_failure_keeps_original_exception(engine, db_url, tmp_path, monkeypatch):
    error = RuntimeError("boom")
    pick_raises(monkeypatch, error)

    def close_boom(engine, run_id, status):
        raise OperationalError("UPDATE run", {}, Exception("database is locked"))

    monkeypatch.setattr(cli, "_close_run", close_boom)
    result = invoke(db_url, tmp_path / "out")
    assert result.exception is error
    assert result.output.count(LINE) == 1
    assert db_url not in result.output
