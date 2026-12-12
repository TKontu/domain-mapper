"""CAP-700: a run stopped by its spend cap says so (support-check, silent-audit, attributes)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.llm import BudgetedLLM, LlmBudgetExceeded, LlmError
from app import cli
from core import silent_audit
from core import support_check as sc
from core.runs import FAILED, FINISHED, Run
from tests import test_cli_attributes_extract as ax
from tests import test_silent_audit as sa_t
from tests import test_support_check as sc_t
from tests.test_understand import EXAMPLE_SCOPE, FakeLLM, engine  # noqa: F401

PRICE = 0.03
NOT_FOUND = {"found": False, "chunk_id": None, "quote": ""}
STOPPED = "stopped by the spend cap"


class Priced:
    """Adds ``PRICE`` to every answer of ``inner`` and raises its ``fail`` calls (1-based)."""

    def __init__(self, inner: Any, fail: tuple[int, ...] = ()) -> None:
        self.inner, self.fail, self.calls = inner, fail, 0
        self.model = inner.model

    def complete(self, prompt: str, **kw: Any) -> Any:
        self.calls += 1
        if self.calls in self.fail:
            raise LlmError("boom")
        return dataclasses.replace(self.inner.complete(prompt, **kw), cost=PRICE)


def _capped(inner: Any, cap: float, *fail: int) -> tuple[BudgetedLLM, Priced]:
    priced = Priced(inner, fail)
    return BudgetedLLM(priced, cap), priced


def _status(engine, stage: str) -> list[str]:  # noqa: F811
    with Session(engine) as session:
        stmt = sa.select(Run.status).where(Run.stage == stage).order_by(Run.id)
        return list(session.scalars(stmt))


def _stop_lines(result: Any) -> list[str]:
    return [line for line in result.stderr.splitlines() if STOPPED in line]


def _cheap_estimate(monkeypatch) -> None:
    """Rates that let a small cap pass the pre-flight estimate; the fake's answers cost more."""
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "0.000001")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "0.000001")


# --- support-check -----------------------------------------------------------------------------


def _judge() -> FakeLLM:
    fake = FakeLLM(sc_t.YES)
    fake.model = "cloud-model"
    return fake


def _support(llm: Any, out: Path, max_usd: float = 1.5) -> Any:
    with mock.patch.object(cli, "_make_support_check_cloud_llm", return_value=llm):
        return CliRunner().invoke(
            cli.app,
            ["support-check", "--scope", str(EXAMPLE_SCOPE), "--judge", "cloud",
             "--max-usd", str(max_usd), "--out", str(out)],
        )  # fmt: skip


def test_support_check_cap_stop_then_rerun(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    ids = sc_t._fixture(engine, cells=4)
    sc_t._cloud_env(monkeypatch, tmp_path, engine)
    _cheap_estimate(monkeypatch)
    out = tmp_path / "o.json"
    llm, priced = _capped(_judge(), 0.05)  # the second call reaches the cap
    res = _support(llm, out, 0.05)
    assert res.exit_code == 1, res.output
    assert priced.calls == 2
    assert _status(engine, sc.STAGE) == [FAILED]
    assert {a[1] for a in sc_t._answers(engine)} == set(ids[:2])  # kept
    assert "quotes 2 skipped 0 errors 0 " in res.stdout and "not_done 2" in res.stdout
    (line,) = _stop_lines(res)
    assert "cap 0.0500 USD, spent 0.0600 USD" in line
    assert f"quotes not done: 2 (assessments {ids[2]}, {ids[3]})" in line
    assert "the same command" in line
    record = json.loads(out.read_text())
    assert record["errors"] == 0 and record["quotes"] == 2
    assert record["cap_stop"] == {
        "cap_usd": 0.05, "spend_usd": 0.06,
        "quotes_not_done": 2, "assessments_not_done": ids[2:],
    }  # fmt: skip

    llm, priced = _capped(_judge(), 0.05)  # as the line says: the same command does the rest
    res = _support(llm, out, 0.05)
    assert res.exit_code == 0, res.output
    assert priced.calls == 2 and _stop_lines(res) == []
    assert _status(engine, sc.STAGE) == [FAILED, FINISHED]
    assert "cap_stop" not in json.loads(out.read_text()) and "not_done" not in res.stdout


def test_support_check_cap_reached_by_last_call(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    sc_t._fixture(engine, cells=2)
    sc_t._cloud_env(monkeypatch, tmp_path, engine)
    llm, _ = _capped(_judge(), 0.05)
    res = _support(llm, tmp_path / "o.json")
    assert res.exit_code == 0, res.output
    assert _status(engine, sc.STAGE) == [FINISHED] and _stop_lines(res) == []


def test_support_check_other_error_keeps_exit_0(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    sc_t._fixture(engine, cells=4)
    sc_t._cloud_env(monkeypatch, tmp_path, engine)
    out = tmp_path / "o.json"
    res = _support(_capped(_judge(), 5.0, 1)[0], out)  # only another error: as before
    assert res.exit_code == 0 and _status(engine, sc.STAGE) == [FINISHED]
    assert json.loads(out.read_text())["errors"] == 1



def test_support_check_error_then_stop_are_told_apart(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    ids = sc_t._fixture(engine, cells=4)
    sc_t._cloud_env(monkeypatch, tmp_path, engine)
    out = tmp_path / "o.json"
    res = _support(_capped(_judge(), 0.02, 1)[0], out)
    assert res.exit_code == 1
    record = json.loads(out.read_text())
    assert (record["quotes"], record["errors"]) == (2, 1)
    assert record["cap_stop"]["assessments_not_done"] == ids[2:]


def test_support_check_stop_respects_limit_and_batches(engine) -> None:  # noqa: F811
    """Not done counts what this run would have judged: across batches, up to ``limit``."""
    ids = sc_t._fixture(engine, cells=6)
    llm, priced = _capped(_judge(), 0.01)
    seen: list[int] = []
    counts = sc.check(
        engine, llm, sc_t.RUBRIC, run_id=sc_t._run(engine, sc.STAGE), limit=5, batch_size=2,
        catch=(LlmError,), stop=(LlmBudgetExceeded,), exclude_family="none",
        on_item=lambda item: seen.append(item.assessment_id),
    )  # fmt: skip
    assert priced.calls == 1 and counts.quotes == 1 and counts.errors == 0
    assert counts.not_done == ids[1:5]
    assert counts.extractor_unknown == 0


def test_support_check_stop_is_typed_not_by_text(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    sc_t._fixture(engine, cells=2)
    sc_t._cloud_env(monkeypatch, tmp_path, engine)
    fake = sc_t.SeqLLM([LlmError("run spent 1.0 USD of budget 1.0 USD"), sc_t.YES])
    fake.model = "cloud-model"
    res = _support(fake, tmp_path / "o.json")
    assert res.exit_code == 0 and len(fake.prompts) == 2 and _stop_lines(res) == []


# --- silent-audit ------------------------------------------------------------------------------


def test_silent_audit_cap_stop(monkeypatch, engine, tmp_path: Path) -> None:  # noqa: F811
    _cheap_estimate(monkeypatch)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.05")
    run_id, _, _ = sa_t._fixture(engine, cells=4)
    order = [c.assessment_id for c in silent_audit.sample_cells(engine, run_id, 4, 5)]
    out = tmp_path / "audit.json"
    llm, priced = _capped(FakeLLM(NOT_FOUND), 0.05)
    args = ("--run", str(run_id), "--sample", "4", "--seed", "5", "--out", str(out))
    res = sa_t.invoke(llm, *args)
    assert res.exit_code == 1, res.output
    assert priced.calls == 2
    assert _status(engine, silent_audit.STAGE) == [FAILED]
    assert "sampled 2 yes 0 no 2 ungrounded 0 errors 0 no_evidence 0 not_done 2" in res.stdout
    (line,) = _stop_lines(res)
    assert "cap 0.0500 USD, spent 0.0600 USD" in line
    assert f"cells not done: 2 (assessments {order[2]}, {order[3]})" in line
    assert "no resume" in line and "--sample" in line
    record = json.loads(out.read_text())
    assert record["counts"]["no"] == 2 and record["counts"]["errors"] == 0
    assert record["cap_stop"] == {
        "cap_usd": 0.05, "spend_usd": 0.06, "cells_not_done": 2, "assessments_not_done": order[2:],
    }  # fmt: skip


def test_silent_audit_cap_reached_by_last_call(engine, tmp_path: Path) -> None:  # noqa: F811
    run_id, _, _ = sa_t._fixture(engine, cells=2)
    out = tmp_path / "audit.json"
    llm, _ = _capped(FakeLLM(NOT_FOUND), 0.05)
    res = sa_t.invoke(llm, "--run", str(run_id), "--sample", "2", "--out", str(out))
    assert res.exit_code == 0, res.output
    assert _status(engine, silent_audit.STAGE) == [FINISHED] and _stop_lines(res) == []
    assert "cap_stop" not in json.loads(out.read_text()) and "not_done" not in res.stdout


def test_silent_audit_cells_without_a_call_are_settled_after_the_stop(engine) -> None:  # noqa: F811
    run_id, _, _ = sa_t._fixture(engine, cells=4)
    items = silent_audit.prepare(
        engine, sa_t.RUBRIC, silent_audit.sample_cells(engine, run_id, 4, 5)
    )
    items[2] = (items[2][0], items[2][1], [])  # nothing retrieved: needs no model call
    llm, priced = _capped(FakeLLM(NOT_FOUND), 0.01)
    counts = silent_audit.audit(
        llm, items, run_id=run_id, catch=(LlmError,), stop=(LlmBudgetExceeded,)
    )
    assert priced.calls == 1
    assert (counts.no, counts.no_evidence, counts.errors) == (1, 1, 0)
    assert counts.not_done == [items[1][0].assessment_id, items[3][0].assessment_id]


def test_silent_audit_other_errors_keep_exit_0(engine) -> None:  # noqa: F811
    run_id, _, _ = sa_t._fixture(engine, cells=3)
    llm, priced = _capped(FakeLLM(NOT_FOUND), 5.0, 1, 2)
    res = sa_t.invoke(llm, "--run", str(run_id), "--sample", "3")
    assert res.exit_code == 0 and priced.calls == 3
    assert "errors 2" in res.stdout
    assert _status(engine, silent_audit.STAGE) == [FINISHED]


# --- attributes-extract --all ------------------------------------------------------------------


@pytest.fixture
def batch(engine, tmp_path: Path) -> tuple[Path, list[int]]:  # noqa: F811
    scope = ax.batch_scope(tmp_path, ax.TWO_ATTRS)
    names = ("acme", "beta", "gamma")
    return scope, [ax.seed_status(engine, n, [ax.BATCH_TEXT], "in_scope") for n in names]


STAGE = "attributes_extract"


def test_attributes_cap_stop_then_rerun(monkeypatch, engine, batch) -> None:  # noqa: F811
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.08")
    scope, (a, b, c) = batch
    llm, priced = _capped(ax.GroundingFake(), 0.08)  # the third call reaches the cap
    res, _ = ax.invoke_batch(llm, scope, "--all")
    assert res.exit_code == 1, res.output
    assert priced.calls == 3
    assert _status(engine, STAGE) == [FAILED]
    assert len(ax.values(engine)) == 3  # kept
    assert "pairs 6 stored 3 null 0 failed 0 errors 0 skipped 0 not_done 3" in res.stdout
    assert " error " not in res.stdout
    (line,) = _stop_lines(res)
    assert "cap 0.0800 USD, spent 0.0900 USD" in line
    assert f"pairs not done: 3 ({b}:attr_b, {c}:attr_a, {c}:attr_b)" in line
    assert "the same command" in line
    # only the refused pair has a unit, and it is not done; the later ones were never claimed
    assert [u[:2] for u in ax._extract_units(engine)][3:] == [(f"{b}:attr_b", "failed")]

    llm, priced = _capped(ax.GroundingFake(), 0.08)
    res, _ = ax.invoke_batch(llm, scope, "--all")
    assert res.exit_code == 0, res.output
    assert priced.calls == 3 and _stop_lines(res) == []
    assert "pairs 6 stored 3 null 0 failed 0 errors 0 skipped 3\n" in res.stdout
    assert _status(engine, STAGE) == [FAILED, FINISHED]


def test_attributes_done_pairs_after_the_stop_are_skipped(engine, batch) -> None:  # noqa: F811
    scope, (a, b, c) = batch
    ax.invoke_batch(ax.GroundingFake(), scope, "--all", "--attribute", "attr_b")
    with Session(engine) as session, session.begin():  # a's unit is owed again, b's and c's done
        session.execute(
            sa.text("UPDATE work_unit SET status='pending' WHERE unit_key=:k"), {"k": f"{a}:attr_b"}
        )
    llm, priced = _capped(ax.GroundingFake(), 0.01)
    res, _ = ax.invoke_batch(llm, scope, "--all")
    assert res.exit_code == 1 and priced.calls == 1
    assert "pairs 6 stored 1 null 0 failed 0 errors 0 skipped 2 not_done 3" in res.stdout
    (line,) = _stop_lines(res)
    assert f"({a}:attr_b, {b}:attr_a, {c}:attr_a)" in line


def test_attributes_skip_existing_after_the_stop(engine, batch) -> None:  # noqa: F811
    scope, (a, b, c) = batch
    ax.invoke_batch(ax.GroundingFake(), scope, "--all", "--attribute", "attr_b")
    llm, _ = _capped(ax.GroundingFake(), 0.01)
    res, _ = ax.invoke_batch(llm, scope, "--all", "--skip-existing")
    assert "pairs 6 stored 1 null 0 failed 0 errors 0 skipped 3 not_done 2" in res.stdout


def test_attributes_cap_reached_by_last_call(engine, batch) -> None:  # noqa: F811
    scope, _ = batch
    llm, _ = _capped(ax.GroundingFake(), 0.16)
    res, _ = ax.invoke_batch(llm, scope, "--all")
    assert res.exit_code == 0, res.output
    assert _status(engine, STAGE) == [FINISHED] and _stop_lines(res) == []


def test_attributes_other_errors_keep_exit_1_and_finished(engine, batch) -> None:  # noqa: F811
    scope, _ = batch
    llm, priced = _capped(ax.GroundingFake(), 5.0, 1)
    res, _ = ax.invoke_batch(llm, scope, "--all")
    assert res.exit_code == 1 and priced.calls == 6
    assert "errors 1 skipped 0\n" in res.stdout and _stop_lines(res) == []
    assert _status(engine, STAGE) == [FINISHED]


# --- shared line -------------------------------------------------------------------------------


def test_long_id_list_is_a_count_only() -> None:
    assert cli._not_done("pairs", 2, ["1:a", "1:b"]) == "pairs not done: 2 (1:a, 1:b)"
    assert cli._not_done("quotes", 3, [7, 7, 9], "assessments") == (
        "quotes not done: 3 (assessments 7, 9)"
    )
    assert cli._not_done("pairs", 21, range(21)) == "pairs not done: 21"
