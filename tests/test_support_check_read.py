"""SUPPORT-778: no read is open on the database while ``support-check`` calls the judge.

File database and the real ``llm_call`` logging path (the HTTP client on a fake transport), so every
call is written through a second connection, as in production.
"""

from __future__ import annotations

import json
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.llm import HttpResponse, OpenAICompatibleLLM
from app import cli
from core import support_check as sc
from core.assessment_store import AssessmentRow, EvidenceRow
from core.entity_store import Entity
from tests.test_support_check import CRIT, RUBRIC, TEXT, YES, _cli_env, _run
from tests.test_understand import EXAMPLE_SCOPE, engine, seed  # noqa: F401


def _seed_cells(engine, count: int) -> list[int]:  # noqa: F811
    """``count`` entities with one grounded quote each; returns the evidence ids in order."""
    _, chunks = seed(engine, "source", {"/terms": [TEXT]})
    run_id = _run(engine)
    ids = []
    with Session(engine) as session, session.begin():
        for i in range(count):
            name = f"e{i:03}"
            entity = Entity(
                scope_id="example", name=name, primary_domain=f"{name}.example", status="in_scope"
            )
            session.add(entity)
            session.flush()
            cell = AssessmentRow(
                entity_id=entity.id, criterion_id=CRIT.id, status="strong", rationale="r",
                rubric_version="v", extractor_model="m", verifier_model="m", route_kind="accept",
                run_id=run_id,
            )  # fmt: skip
            session.add(cell)
            session.flush()
            quote = EvidenceRow(
                assessment_id=cell.id, chunk_id=chunks["/terms"][0], quote=TEXT, grounded=True
            )
            session.add(quote)
            session.flush()
            ids.append(quote.id)
    return ids


class Transport:
    """Answers yes to both questions and keeps the prompts."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def __call__(self, url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        self.prompts.append(json.loads(body)["messages"][-1]["content"])
        payload = {
            "choices": [{"message": {"role": "assistant", "content": json.dumps(YES)}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        return HttpResponse(status=200, body=json.dumps(payload).encode())


def _judge(engine) -> tuple[OpenAICompatibleLLM, Transport]:  # noqa: F811
    transport = Transport()
    llm = OpenAICompatibleLLM(
        db=engine, base_url="http://judge.invalid/v1", model="judge-model", transport=transport
    )
    return llm, transport


def _judged(engine) -> list[int]:  # noqa: F811
    """Evidence id of every stored ``supports_value`` answer, in the order written."""
    with Session(engine) as session:
        stmt = (
            sa.select(sc.SupportCheckRow.evidence_id)
            .where(sc.SupportCheckRow.question == sc.SUPPORTS)
            .order_by(sc.SupportCheckRow.id)
        )
        return [int(i or 0) for i in session.scalars(stmt)]


def _calls(engine) -> int:  # noqa: F811
    with engine.connect() as conn:
        return int(
            conn.scalar(sa.text("SELECT COUNT(*) FROM llm_call WHERE purpose = 'support_check'"))
        )


@pytest.mark.parametrize("limit", [None, 3])
def test_check_writes_while_more_cells_wait_than_one_read_holds(engine, limit) -> None:  # noqa: F811
    total = sc.BATCH + 5
    quotes = _seed_cells(engine, total)
    run_id = _run(engine, sc.STAGE)
    listed = list(sc.pending_prompts(engine, RUBRIC, "judge-model", limit=limit))
    llm, sent = _judge(engine)
    counts = sc.check(engine, llm, RUBRIC, run_id=run_id, limit=limit)
    first = limit or total
    assert (counts.quotes, counts.errors, counts.skipped) == (first, 0, 0)
    assert sent.prompts == listed and len(listed) == first
    assert _judged(engine) == quotes[:first] and _calls(engine) == first

    llm, sent = _judge(engine)  # a rerun judges the rest, each quote once
    counts = sc.check(engine, llm, RUBRIC, run_id=run_id)
    assert (counts.quotes, counts.skipped) == (total - first, first)
    assert len(sent.prompts) == total - first
    assert _judged(engine) == quotes and _calls(engine) == total


@pytest.mark.parametrize("limit", [None, 3])
def test_cli_judges_more_cells_than_one_read_holds(monkeypatch, tmp_path, engine, limit) -> None:  # noqa: F811
    total = sc.BATCH + 5
    quotes = _seed_cells(engine, total)
    _cli_env(monkeypatch, tmp_path, engine)
    llm, sent = _judge(engine)
    args = ["support-check", "--scope", str(EXAMPLE_SCOPE)]
    args += [] if limit is None else ["--limit", str(limit)]
    with mock.patch.object(cli, "_make_support_check_llm", return_value=llm):
        res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    expected = limit or total
    assert len(sent.prompts) == _calls(engine) == expected
    assert _judged(engine) == quotes[:expected]


def test_items_are_read_by_the_batch_and_leave_no_read_open(monkeypatch, engine) -> None:  # noqa: F811
    quotes = _seed_cells(engine, 7)
    read: list[int] = []
    real = sc.iter_current_assessments

    def spy(*args: Any, **kw: Any) -> Any:
        for cell in real(*args, **kw):
            read.append(cell.id)
            yield cell

    monkeypatch.setattr(sc, "iter_current_assessments", spy)
    items = sc.iter_items(engine, batch_size=2)
    seen = [next(items).evidence_id]
    assert len(read) == 2  # one batch, not the whole view
    other = sa.create_engine(engine.url, connect_args={"timeout": 0})
    try:
        with other.begin() as conn:  # fails at once when the suspended read holds a lock
            conn.execute(sa.text("UPDATE run SET status = status"))
    finally:
        other.dispose()
    assert seen + [i.evidence_id for i in items] == quotes
