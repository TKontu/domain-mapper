"""AB-02: `landscape recall` closes its run row FAILED on any abort; offline, SQLite, fake LLM."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.llm import LlmResult
from app import cli
from core.runs import Run, create_all

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")
LINE = "error: database unavailable (OperationalError)"


class FakeLLM:
    model = "fake-recall"

    def __init__(self, *, error: BaseException | None = None) -> None:
        self.error = error

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult:
        if self.error is not None:
            raise self.error
        parsed: Any = {"candidates": [{"name": "Acme", "url": "https://acme.example/"}]}
        return LlmResult(
            text="{}", parsed=parsed, tokens_in=1, tokens_out=1, cost=0.0, cache_hit=False
        )


@pytest.fixture
def db_url(tmp_path, monkeypatch) -> str:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    return url


@pytest.fixture
def engine(db_url: str):
    engine = sa.create_engine(db_url)
    create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def use_llm(monkeypatch, llm: FakeLLM) -> None:
    monkeypatch.setattr(cli, "_make_recall_llm", lambda settings, db, cloud=False: llm)


def invoke(*extra: str):
    return CliRunner().invoke(
        cli.app,
        ["recall", "--scope", EXAMPLE_SCOPE, "--segment", "agency", "--country", "XA", *extra],
    )


def recall_runs(engine) -> list[Run]:
    with Session(engine) as session:
        return list(session.scalars(sa.select(Run).where(Run.stage == "recall")))


def close_fails(monkeypatch) -> None:
    def boom(engine, run_id, status):
        raise OperationalError("UPDATE run", {}, Exception("database is locked"))

    monkeypatch.setattr(cli, "_close_run", boom)


def test_runtime_error_closes_run_failed_and_propagates(engine, monkeypatch) -> None:
    error = RuntimeError("boom")
    use_llm(monkeypatch, FakeLLM(error=error))
    result = invoke()
    assert result.exception is error
    (run,) = recall_runs(engine)
    assert run.status == "failed"
    assert run.finished_at is not None


def test_keyboard_interrupt_exits_130_and_closes_failed(engine, monkeypatch) -> None:
    use_llm(monkeypatch, FakeLLM(error=KeyboardInterrupt()))
    result = invoke()
    assert result.exit_code == 130
    (run,) = recall_runs(engine)
    assert run.status == "failed"


def test_close_failure_keeps_original_exception(engine, db_url, monkeypatch) -> None:
    error = RuntimeError("boom")
    use_llm(monkeypatch, FakeLLM(error=error))
    close_fails(monkeypatch)
    result = invoke()
    assert result.exception is error
    assert result.output.count(LINE) == 1
    assert db_url not in result.output


def test_record_failure_exits_2_one_line_run_failed(engine, db_url, monkeypatch) -> None:
    use_llm(monkeypatch, FakeLLM())

    def boom(engine, rows):
        raise OperationalError("INSERT candidate", {}, Exception("database is locked"))

    monkeypatch.setattr(cli, "record_candidates", boom)
    result = invoke("--save")
    assert result.exit_code == 2
    assert result.output.count("error: database unavailable") == 1
    assert db_url not in result.output
    (run,) = recall_runs(engine)
    assert run.status == "failed"
