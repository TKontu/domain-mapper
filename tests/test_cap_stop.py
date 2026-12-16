"""CAP-700, CAP-701: a run stopped by its spend cap says so, keeps its results and stops calling."""

from __future__ import annotations

import dataclasses
import json
import threading
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.llm import BudgetedLLM, LlmBudgetExceeded, LlmError, LlmTruncated, RunSpend
from app import cli
from core import assess_staged, silent_audit
from core import support_check as sc
from core.runs import FAILED, FINISHED, Run
from tests import test_assess_batch_all as ab
from tests import test_assess_staged as ast
from tests import test_capability_extend as ex
from tests import test_cli_attributes_extract as ax
from tests import test_named_judges as nj
from tests import test_screen_cli as sn
from tests import test_silent_audit as sa_t
from tests import test_support_check as sc_t
from tests import test_understand as un
from tests import test_understand_mapreduce as mr_t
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


# --- understand (CAP-701) ----------------------------------------------------------------------


def _sites(db: Any, n: int) -> list[int]:
    return [un.seed(db, f"site{i}", {"/": [un.HOME]})[0] for i in range(n)]


def _understood(monkeypatch, llm: Any, cap: float, *args: str) -> Any:
    _cheap_estimate(monkeypatch)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", str(cap))
    return un.invoke(llm, *args)


def test_understand_cap_stop_then_rerun(monkeypatch, engine) -> None:  # noqa: F811
    ids = _sites(engine, 4)
    llm, priced = _capped(FakeLLM(un.response([])), 0.05)
    res = _understood(monkeypatch, llm, 0.05, "--all")
    assert res.exit_code == 1, res.output
    assert priced.calls == 2
    assert [b.entity_id for b in un.briefs(engine)] == ids[:2]  # kept
    assert "understood 2 skipped 0 failed 0 not_done 2" in res.stdout
    (line,) = _stop_lines(res)
    assert "cap 0.0500 USD, spent 0.0600 USD" in line
    assert f"entities not done: 2 ({ids[2]}, {ids[3]})" in line
    assert "the same command" in line
    assert _status(engine, "understand")[-1] == FAILED

    llm, priced = _capped(FakeLLM(un.response([])), 0.05)
    res = _understood(monkeypatch, llm, 0.05, "--all")
    assert res.exit_code == 0, res.output  # the last call reaches the cap, nothing is undone
    assert priced.calls == 2 and _stop_lines(res) == []
    assert "understood 2 skipped 2 failed 0\n" in res.stdout
    assert _status(engine, "understand")[-1] == FINISHED


def test_understand_error_and_done_entities_are_told_apart(monkeypatch, engine) -> None:  # noqa: F811
    ids = _sites(engine, 5)
    done = _understood(
        monkeypatch, _capped(FakeLLM(un.response([])), 1)[0], 1, "--entity", str(ids[4])
    )
    assert done.exit_code == 0, done.output
    llm, priced = _capped(FakeLLM(un.response([])), 0.02, 1)  # the first call fails
    res = _understood(monkeypatch, llm, 0.02, "--all")
    assert res.exit_code == 1 and priced.calls == 2
    assert "understood 1 skipped 1 failed 1 not_done 2" in res.stdout
    (line,) = _stop_lines(res)
    assert f"entities not done: 2 ({ids[2]}, {ids[3]})" in line


def test_understand_map_reduce_cap_stop_keeps_page_notes(monkeypatch, engine) -> None:  # noqa: F811
    eid, _ = un.seed(engine, "acme", {"/": [un.HOME]})
    other, _ = un.seed(engine, "beta", {"/": [un.HOME]})
    fake = mr_t.MRFake(un.response([]))
    llm, priced = _capped(fake, 0.02)  # the reduce call is refused
    res = _understood(monkeypatch, llm, 0.02, "--all", "--path", "map-reduce")
    assert res.exit_code == 1, res.output
    assert priced.calls == 1
    assert "understood 0 skipped 0 failed 0 not_done 2" in res.stdout
    (line,) = _stop_lines(res)
    assert f"entities not done: 2 ({eid}, {other})" in line
    llm, _ = _capped(fake, 1)
    res = _understood(monkeypatch, llm, 1, "--entity", str(eid), "--path", "map-reduce")
    assert res.exit_code == 0, res.output
    assert (len(fake.map_prompts), len(fake.reduce_prompts)) == (1, 1)  # the note is not paid again


def test_understand_other_errors_go_on(monkeypatch, engine) -> None:  # noqa: F811
    _sites(engine, 3)
    fake = un.FakeLLM(un.response([]))
    llm = Priced(fake, (1,))  # an LlmError that is not the typed stop
    res = _understood(monkeypatch, llm, 1, "--all")
    assert res.exit_code == 1 and llm.calls == 3
    assert "understood 2 skipped 0 failed 1\n" in res.stdout and _stop_lines(res) == []


# --- assess --batch and --all (CAP-701) --------------------------------------------------------

BATCH = (*ab.BARE_STAGED, "--batch")


class ByEntity(ast.FakeLLM):
    """Answers a batch call for the criteria and chunk ids its schema allows."""

    def complete(self, prompt: str, **kw: Any) -> Any:
        entry = kw["json_schema"]["properties"]["answers"]["items"]
        props = entry["properties"]["quotes"]["items"]["properties"]
        ids, asked = props["chunk_id"]["enum"], entry["properties"]["criterion_id"]["enum"]
        answers = ab.good([ids[0], ids[-1]])["answers"]
        self.parsed = [{"answers": [a for a in answers if a["criterion_id"] in asked]}]
        return super().complete(prompt, **kw)


def _assess(
    monkeypatch, cap: float, *args: str, fail: tuple[int, ...] = (), llm: Any = None
) -> Any:
    """Extractor and verifier behind one counter, as the command builds them; 0.03 USD a call."""
    monkeypatch.setenv("DM_LLM_BUDGET_USD", str(cap))
    spend = RunSpend()
    ext = Priced(llm or ByEntity({}), fail)
    ver = Priced(ast.FakeLLM(ab.VERDICT))
    res = ast.invoke(
        BudgetedLLM(ext, cap, spend=spend), BudgetedLLM(ver, cap, spend=spend), *BATCH, *args
    )  # type: ignore[arg-type]
    return res, ext.calls + ver.calls


def _cells(db: Any) -> set[tuple[int, str]]:
    return {(r.entity_id, r.criterion_id) for r in ab.assessments(db)}


def test_assess_all_cap_stop_then_rerun(monkeypatch, engine) -> None:  # noqa: F811
    (a, b, c) = (ab.pages(engine, n)[0] for n in ("alpha", "beta", "gamma"))
    # alpha: extractor + 2 verifier calls; beta: extractor + 1 verifier call, then the cap
    res, calls = _assess(monkeypatch, 0.15, "--all")
    assert res.exit_code == 1, res.output
    assert calls == 5
    assert _cells(engine) == {(a, "iso17100"), (a, "public_terms"), (b, "iso17100")}  # all paid
    assert f"entity {b} criteria 2 failed 0 adjudicated 0 not_done 1" in res.stdout
    assert f"entity {c} criteria" not in res.stdout
    assert "entities 2 failed 0 adjudicated 0 not_done 3" in res.stdout
    assert "LlmBudgetExceeded" not in res.output and "failed\n" not in res.stdout
    (line,) = _stop_lines(res)
    assert "cap 0.1500 USD, spent 0.1500 USD" in line
    assert f"criteria not done: 3 (entities {b}, {c})" in line
    assert "the same command" in line
    assert _status(engine, "assess") == [FAILED]

    res, calls = _assess(monkeypatch, 0.15, "--all")
    assert res.exit_code == 0, res.output
    assert calls == 5 and _stop_lines(res) == []  # beta's extractor answer is paid again
    assert "entities 3 failed 0 adjudicated 0\n" in res.stdout
    assert len(_cells(engine)) == 6
    assert _status(engine, "assess") == [FAILED, FINISHED]


def test_assess_all_count_respects_limit_and_done_units(monkeypatch, engine) -> None:  # noqa: F811
    (a, b, c, _) = (ab.pages(engine, n)[0] for n in ("alpha", "beta", "gamma", "delta"))
    assert _assess(monkeypatch, 5, "--entity", str(b))[0].exit_code == 0
    res, calls = _assess(monkeypatch, 0.03, "--all", "--limit", "3")
    assert res.exit_code == 1 and calls == 1
    (line,) = _stop_lines(res)
    assert f"criteria not done: 4 (entities {a}, {c})" in line


def test_assess_batch_cap_stop_then_rerun(monkeypatch, engine) -> None:  # noqa: F811
    eid, _ = ab.pages(engine, "alpha")
    res, calls = _assess(monkeypatch, 0.06, "--entity", str(eid))
    assert res.exit_code == 1 and calls == 2
    assert _cells(engine) == {(eid, "iso17100")}
    assert "skipped 0 not_done 1" in res.stdout and "failed" not in res.stdout
    (line,) = _stop_lines(res)
    assert "criteria not done: 1 (public_terms)" in line
    assert _status(engine, "assess") == [FAILED]
    res, calls = _assess(monkeypatch, 0.06, "--entity", str(eid))
    assert res.exit_code == 0, res.output
    assert calls == 2 and "skipped 1\n" in res.stdout and _stop_lines(res) == []


def test_assess_batch_refused_vote_makes_no_fallback_call(monkeypatch, engine) -> None:  # noqa: F811
    """The batch refusal leaves at once: no single-call fallback is even tried."""
    eid, _ = ab.pages(engine, "alpha")
    seen: list[str] = []

    class Refusing(ast.FakeLLM):
        def complete(self, prompt: str, *, purpose: str, **kw: Any) -> Any:
            seen.append(purpose)
            raise LlmBudgetExceeded("spent")

    res = ast.invoke(Refusing({}), ast.FakeLLM(ab.VERDICT), *BATCH, "--entity", str(eid))
    assert res.exit_code == 1 and seen == [assess_staged.BATCH_PURPOSE]
    assert len(_stop_lines(res)) == 1


def test_assess_other_error_still_falls_back_and_goes_on(monkeypatch, engine) -> None:  # noqa: F811
    (a, b) = (ab.pages(engine, n)[0] for n in ("alpha", "beta"))
    llm = ab.Combo(
        ab.FailingLLM(assess_staged.BATCH_PURPOSE, 2, {}),
        ab.FailingLLM(assess_staged.PURPOSE, 0, {}),
    )
    res, _ = _assess(monkeypatch, 5, "--all", llm=llm)
    assert res.exit_code == 1
    assert "entities 2 failed 4 adjudicated 0\n" in res.stdout and _stop_lines(res) == []


# --- capability-taxonomy --extend (CAP-701) ----------------------------------------------------


@pytest.fixture
def ext(monkeypatch, tmp_path: Path, engine) -> ex._Ext:  # noqa: F811
    monkeypatch.setattr(ex.ce, "BATCH_ITEMS", 1)
    return ex._Ext(monkeypatch, tmp_path, engine)


def test_extend_cap_stop_then_continue(ext) -> None:
    ids = ext.write(ex._rows(4))
    ext.write_base(services={"Testing": []}, sectors={"Energy": []})
    ext.cost = 0.4
    res = ext.run("--max-usd", "1.0")  # three calls, then the cap
    assert res.exit_code == 1, res.output
    assert len(ext.prompts) == 3
    assert ext.doc()["considered"] == ids[:1]
    assert ext.doc()["partly_considered"] == {"services": [ids[1]], "sectors": []}
    assert ex._summary(res)["failed_calls"] == "0" and ex._summary(res)["not_done"] == "5"
    (line,) = res.stderr.splitlines()
    assert STOPPED in line and "cap 1.0000 USD, spent 1.2000 USD" in line
    assert "calls not done: 5 (batch 2 sectors, batch 3 services, batch 3 sectors," in line
    assert "3 items not fully considered" in line
    assert f"--extend {ext.out} and a new --out" in line
    assert ext.run_status() == [(ex.ce.EXTEND_PURPOSE, "failed")]

    ext.cost = 0.01  # as the line says
    res = ext.run(base=ext.out, out=ext.dir / "third.json")
    assert res.exit_code == 0, res.output
    assert len(ext.prompts) == 3 + 5
    assert ext.doc(ext.dir / "third.json")["considered"] == ids


def test_extend_cap_reached_by_last_call_and_other_errors(ext) -> None:
    ext.write(ex._rows(2))
    ext.write_base(services={"Testing": []}, sectors={})
    ext.cost = 0.6
    res = ext.run("--max-usd", "1.0")
    assert res.exit_code == 0 and "not_done" not in res.stdout and _stop_lines(res) == []
    ext.replies = [ex._fail]  # another error: the other call is still made, exit 2 as before
    res = ext.run("--max-usd", "1.0", out=ext.dir / "b.json")
    assert res.exit_code == 2 and "1 of 2 calls failed" in res.stderr
    assert "not_done" not in res.stdout and _stop_lines(res) == []


# --- screen (CAP-701) --------------------------------------------------------------------------


def _screen(monkeypatch, llm: Any, cap: float, *args: str) -> Any:
    monkeypatch.setenv("DM_LLM_BUDGET_USD", str(cap))
    sn.use_llm(monkeypatch, llm)
    return sn.invoke(*args)


def _to_screen(db: Any, n: int) -> list[int]:
    return [sn.seed_entity(db, f"E{i}", [[(0, "page text")]]) for i in range(n)]


def _answers(n: int) -> dict[str, Any]:
    return {f"E{i}": sn.answer() for i in range(n)}


def test_screen_cap_stop_then_rerun(monkeypatch, engine) -> None:  # noqa: F811
    ids = _to_screen(engine, 4)
    no_text = sn.seed_entity(engine, "NoText")
    llm, priced = _capped(sn.FakeLLM(_answers(4)), 0.05)
    res = _screen(monkeypatch, llm, 0.05)
    assert res.exit_code == 1, res.output
    assert priced.calls == 2
    assert "screened 2 skipped 1 errors 0 not_done 2" in res.stdout
    assert "error" not in res.stdout.replace("errors", "")
    (line,) = _stop_lines(res)
    assert "cap 0.0500 USD, spent 0.0600 USD" in line
    assert f"entities not done: 2 ({ids[2]}, {ids[3]})" in line and "unscreened" in line
    assert str(no_text) not in line.split("(")[1]
    assert _status(engine, "screen") == [FAILED]
    res = _screen(monkeypatch, _capped(sn.FakeLLM(_answers(4)), 0.05)[0], 0.05)
    assert res.exit_code == 0, res.output  # the last call reaches the cap
    assert "screened 2 skipped 1 errors 0\n" in res.stdout and _stop_lines(res) == []
    assert _status(engine, "screen") == [FAILED, FINISHED]


def test_screen_cap_stop_respects_limit(monkeypatch, engine) -> None:  # noqa: F811
    ids = _to_screen(engine, 4)
    res = _screen(monkeypatch, _capped(sn.FakeLLM(_answers(4)), 0.02)[0], 0.02, "--limit", "3")
    (line,) = _stop_lines(res)
    assert f"entities not done: 2 ({ids[1]}, {ids[2]})" in line


def test_screen_rescreen_cap_stop_keeps_old_verdicts(monkeypatch, engine) -> None:  # noqa: F811
    ids = _to_screen(engine, 3)
    assert _screen(monkeypatch, sn.FakeLLM(_answers(3)), 1).exit_code == 0
    for eid in ids[1:]:
        sn.add_page(engine, eid, "new", [(0, "other text")])
    llm, priced = _capped(sn.FakeLLM(_answers(3)), 0.02)
    res = _screen(monkeypatch, llm, 0.02, "--rescreen-changed")
    assert res.exit_code == 1 and priced.calls == 1
    assert "unchanged 1\nscreened 1 skipped 0 errors 0 not_done 1" in res.stdout
    (line,) = _stop_lines(res)
    assert f"entities not done: 1 ({ids[2]})" in line and "unscreened" not in line


def test_screen_jobs_keeps_paid_answers_behind_the_refused_entity(monkeypatch, engine) -> None:  # noqa: F811
    """E0's second call is refused while E1, already in flight, gets its answer: E1 is stored."""
    ids = _to_screen(engine, 6)
    e1_started, e0_refused = threading.Event(), threading.Event()
    calls: list[str] = []

    class Racing(sn.FakeLLM):
        def complete(self, prompt: str, **kw: Any) -> Any:
            name = next(n for n in self.answers if n in prompt)
            calls.append(name)
            if name == "E1":
                e1_started.set()
                assert e0_refused.wait(5)
                return super().complete(prompt, **kw)
            if name == "E0":
                assert e1_started.wait(5)
                e0_refused.set()
            raise LlmBudgetExceeded("spent")

    res = _screen(monkeypatch, Racing(_answers(6)), 1, "--jobs", "2")
    assert res.exit_code == 1, res.output
    assert calls.count("E1") == 1 and "E5" not in calls  # nothing is submitted after the stop
    assert [r[0] for r in sn.result_rows(engine)] == [ids[1]]
    assert "screened 1 skipped 0 errors 0 not_done 5" in res.stdout
    (line,) = _stop_lines(res)
    assert f"({ids[0]}, {ids[2]}, {ids[3]}, {ids[4]}, {ids[5]})" in line


# --- endpoint preflight (CAP-746) --------------------------------------------------------------


def test_support_check_preflight_cap_stop_skips_second_judge_and_main_run(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    sc_t._fixture(engine, cells=2)
    nj._named_env(monkeypatch, tmp_path, engine, DM_JUDGE2_MODEL="kimi/kimi-k2")
    seen: list[str] = []

    def make(
        settings: Any, db: Any, named: Any, *, spend: RunSpend | None = None, **kw: Any
    ) -> Any:
        seen.append(named.setting)

        class Refusing:
            model = named.model

            def complete(self, prompt: str, **_: Any) -> Any:
                if spend is not None:
                    spend.add(0.05)
                raise LlmBudgetExceeded("spent")

        return Refusing()

    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=make):
        res = nj._invoke()
    assert res.exit_code == 1, res.output
    assert seen == ["DM_JUDGE_MODEL"]
    assert _status(engine, cli.PREFLIGHT_STAGE) == [FAILED]
    assert _status(engine, sc.STAGE) == []
    assert sc_t._answers(engine) == []
    assert "error: preflight failed" not in res.stderr
    (line,) = _stop_lines(res)
    assert "cap 1.5000 USD, spent 0.0500 USD" in line
    assert "preflight endpoints not done: 2 (DM_JUDGE_MODEL, DM_JUDGE2_MODEL)" in line
    assert "run the same command again" in line


def test_understand_preflight_cap_stop_skips_main_run(monkeypatch, engine) -> None:  # noqa: F811
    eid, _ = un.standard_site(engine)
    un._named_env(monkeypatch, DM_LLM_BUDGET_USD="0.50")
    seen: list[str] = []

    def make(
        settings: Any, db: Any, named: Any, *, spend: RunSpend | None = None, **kw: Any
    ) -> Any:
        seen.append(named.setting)

        class Refusing:
            model = named.model

            def complete(self, prompt: str, **_: Any) -> Any:
                if spend is not None:
                    spend.add(0.50)
                raise LlmBudgetExceeded("spent")

        return Refusing()

    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=make):
        res = un._understand_one(eid, "--extractor-model", "--no-verify")
    assert res.exit_code == 1, res.output
    assert seen == ["DM_EXTRACTOR_MODEL"]
    assert _status(engine, cli.PREFLIGHT_STAGE) == [FAILED]
    assert _status(engine, "understand") == []
    assert un.briefs(engine) == []
    assert "error: preflight failed" not in res.stderr
    (line,) = _stop_lines(res)
    assert "cap 0.5000 USD, spent 0.5000 USD" in line
    assert "preflight endpoints not done: 1 (DM_EXTRACTOR_MODEL)" in line
    assert "run the same command again" in line


def test_preflight_non_budget_error_and_truncated_regression(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    sc_t._fixture(engine, cells=1)
    nj._named_env(monkeypatch, tmp_path, engine)
    err_pre, _ = nj._judge_pair([])
    err_pre.replies = [LlmError("HTTP 500")]
    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=[err_pre]):
        res = nj._invoke()
    assert res.exit_code == 2
    assert "error: preflight failed for DM_JUDGE_MODEL" in res.stderr
    assert _stop_lines(res) == []
    assert _status(engine, cli.PREFLIGHT_STAGE) == [FAILED]

    cut_pre, judge = nj._judge_pair([sc_t.YES])
    cut_pre.replies = [LlmTruncated("cut")]
    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=[cut_pre, judge]):
        res = nj._invoke()
    assert res.exit_code == 0, res.output
    assert "preflight ok: DM_JUDGE_MODEL" in res.stdout
    assert _stop_lines(res) == []
    assert _status(engine, cli.PREFLIGHT_STAGE) == [FAILED, FINISHED]


# --- shared line -------------------------------------------------------------------------------


def test_long_id_list_is_a_count_only() -> None:
    assert cli._not_done("pairs", 2, ["1:a", "1:b"]) == "pairs not done: 2 (1:a, 1:b)"
    assert cli._not_done("quotes", 3, [7, 7, 9], "assessments") == (
        "quotes not done: 3 (assessments 7, 9)"
    )
    assert cli._not_done("pairs", 21, range(21)) == "pairs not done: 21"
