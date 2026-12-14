"""RD-00 stage 2 review sheet of refuted cells (``landscape support-review``)."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core import support_check as sc
from core.assessment_store import AssessmentRow
from tests.test_support_check import SeqLLM, _fixture, _run, RUBRIC
from tests.test_understand import EXAMPLE_SCOPE, engine  # noqa: F401

YES = {sc.SUPPORTS: "yes", sc.ABOUT: "yes"}
NO = {sc.SUPPORTS: "no", sc.ABOUT: "yes"}


def _judged(engine, replies, extractor: str = "m") -> list[int]:  # noqa: F811
    ids = _fixture(engine, cells=len(replies))
    with Session(engine) as s, s.begin():
        s.execute(sa.update(AssessmentRow).values(extractor_model=extractor))
    sc.check(engine, SeqLLM(list(replies)), RUBRIC, run_id=_run(engine, sc.STAGE))
    return ids


def _invoke(monkeypatch, tmp_path: Path, engine, *args: str):  # noqa: F811
    monkeypatch.setattr(cli, "_open_engine", lambda settings: engine)
    monkeypatch.setattr(engine, "dispose", lambda: None)
    out = tmp_path / "review.md"
    res = CliRunner().invoke(
        cli.app, ["support-review", "--scope", str(EXAMPLE_SCOPE), "--out", str(out), *args]
    )
    assert res.exit_code == 0, res.output
    return res, out.read_text()


def test_only_requested_verdict_listed(monkeypatch, tmp_path, engine) -> None:  # noqa: F811
    ids = _judged(engine, [YES, NO, NO])
    res, text = _invoke(monkeypatch, tmp_path, engine)
    assert f"Assessment {ids[1]}:" in text and f"Assessment {ids[2]}:" in text
    assert f"Assessment {ids[0]}:" not in text
    assert text.count("reviewer ruling: [ ] supports [ ] does not") == 2
    assert "cells 2 verdict refuted" in res.output
    _, conf = _invoke(monkeypatch, tmp_path, engine, "--verdict", "confirmed")
    assert f"Assessment {ids[0]}:" in conf and f"Assessment {ids[1]}:" not in conf


def test_quotes_context_and_both_answers(monkeypatch, tmp_path, engine) -> None:  # noqa: F811
    _judged(engine, [NO])
    _, text = _invoke(monkeypatch, tmp_path, engine)
    assert "> Our general terms are published" in text
    assert "Chunk context:" in text
    assert f"- {sc.SUPPORTS}: no" in text and f"- {sc.ABOUT}: yes" in text
    assert "- entity: e0" in text and "- status: strong" in text


@pytest.mark.parametrize(
    ("judge", "extractors", "flag"),
    [
        ("judge-model", ["Judge:7b"], sc.SAME_FAMILY),
        ("prov/judge-model", ["other-model"], sc.DIFFERENT),
        ("judge-model", [""], sc.UNKNOWN),
        ("judge-model", ["other", ""], sc.UNKNOWN),
        ("judge-model", ["", "JUDGE-x"], sc.SAME_FAMILY),
    ],
)
def test_independence(judge, extractors, flag) -> None:
    assert sc.independence([judge], extractors) == flag


@pytest.mark.parametrize(
    ("extractor", "flag"),
    [("judge-other", "SAME_FAMILY"), ("qwen-7b", "different"), ("", "UNKNOWN")],
)
def test_header_flag(monkeypatch, tmp_path, engine, extractor, flag) -> None:  # noqa: F811
    _judged(engine, [NO], extractor=extractor)
    res, text = _invoke(monkeypatch, tmp_path, engine)
    assert "## Verifier independence" in text
    assert "- judge model(s): judge-model" in text
    assert f"- flag: {flag}" in text
    assert f"independence {flag}" in res.output


def test_read_only(monkeypatch, tmp_path, engine) -> None:  # noqa: F811
    _judged(engine, [NO, YES])
    seen: list[str] = []

    def spy(conn, cursor, statement, *a) -> None:
        seen.append(statement.lstrip().split(None, 1)[0].upper())

    sa.event.listen(engine, "before_cursor_execute", spy)
    commits: list[int] = []
    sa.event.listen(engine, "commit", lambda conn: commits.append(1))
    try:
        _invoke(monkeypatch, tmp_path, engine)
    finally:
        sa.event.remove(engine, "before_cursor_execute", spy)
    assert seen and set(seen) <= {"SELECT", "PRAGMA", "WITH"}, seen
    assert not commits


def test_independence_and_publish_gate_share_family_rule() -> None:
    judge = f"{sc.CLOUD_INTERIM}:prov/alpha-9"
    assert sc.independence([judge], ["Alpha:7b"]) == sc.SAME_FAMILY
    assert sc.publish_decision("moderate", None, True, "confirmed", (judge,), "Alpha:7b") == (
        sc.UNVERIFIED, sc.INTERIM_JUDGE)  # fmt: skip
    assert sc.independence(["beta.v2-1"], ["alpha-1"]) == sc.DIFFERENT
    assert sc.publish_decision("moderate", None, True, "confirmed", ("beta-1",), "") == (
        sc.UNVERIFIED, sc.JUDGE_UNKNOWN)  # fmt: skip


def test_old_verdicts_of_a_defined_cell_are_not_listed(monkeypatch, tmp_path, engine) -> None:  # noqa: F811
    """ASSESS-725: verdicts given without the definition are not the cell's verdict any more."""
    ids = _judged(engine, [NO, NO])
    defined = next(c.id for t in RUBRIC.topics for c in t.criteria if c.requires)
    with Session(engine) as s, s.begin():
        s.execute(
            sa.update(AssessmentRow)
            .where(AssessmentRow.id == ids[0])
            .values(criterion_id=defined)
        )
    res, text = _invoke(monkeypatch, tmp_path, engine)
    assert "cells 1 verdict refuted" in res.output
    assert f"Assessment {ids[0]}:" not in text and f"Assessment {ids[1]}:" in text
