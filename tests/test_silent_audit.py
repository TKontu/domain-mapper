"""Tests for CV-13 ``core.silent_audit`` and ``landscape silent-audit``; SQLite, fake LLM only."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from core.llm_calls import LlmCall
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.llm import LlmError
from app import cli
from core import silent_audit
from core.assess import EVIDENCE_BEGIN, EVIDENCE_END, _neutralise
from core.assessment_store import AssessmentRow
from core.runs import FINISHED, Run
from core.scope_pack import load_scope_pack
from tests.injection_cases import CASES
from tests.test_understand import EXAMPLE_SCOPE, FakeLLM, engine, seed  # noqa: F401

RUBRIC = load_scope_pack(EXAMPLE_SCOPE).rubric
CRIT = next(c for t in RUBRIC.topics for c in t.criteria if c.id == "public_terms")
TEXT = "Our general terms are published on the terms page of this site."


def _run(engine) -> int:
    with Session(engine) as session, session.begin():
        run = Run(stage="assess", status="finished")
        session.add(run)
        session.flush()
        return run.id


def _cell(engine, run_id: int, eid: int, *, route: str = "silent", reason: str | None) -> int:
    with Session(engine) as session, session.begin():
        row = AssessmentRow(
            entity_id=eid,
            criterion_id=CRIT.id,
            status="silent" if route == "silent" else "strong",
            rationale="r",
            rubric_version="v",
            extractor_model="m",
            verifier_model="m",
            route_kind=route,
            abstain_reason=reason,
            pipeline="staged",
            run_id=run_id,
        )
        session.add(row)
        session.flush()
        return row.id


def _fixture(engine, cells: int = 6) -> tuple[int, list[int], dict[int, int]]:
    """``cells`` silent abstained cells (one entity each) plus two that must never be sampled."""
    run_id = _run(engine)
    ids, chunk_of = [], {}
    reasons = ["not_in_inventory", "not_addressed"]
    for i in range(cells):
        eid, chunks = seed(engine, f"e{i}", {"/terms": [TEXT]})
        cid = _cell(engine, run_id, eid, reason=reasons[i % 2])
        ids.append(cid)
        chunk_of[eid] = chunks["/terms"][0]
    _cell(engine, run_id, eid, route="accept", reason=None)
    _cell(engine, run_id, eid, route="silent", reason=None)
    return run_id, ids, chunk_of


def _snapshot(engine) -> tuple[int, str]:
    with engine.connect() as conn:
        rows = conn.execute(sa.text("SELECT * FROM assessment ORDER BY id")).fetchall()
    return len(rows), hashlib.sha256(repr(rows).encode()).hexdigest()


class ScriptLLM(FakeLLM):
    """Answers per call from ``script`` (a callable of the prompt)."""

    def __init__(self, script) -> None:
        super().__init__()
        self.script = script
        self.purposes: list[str] = []

    def complete(self, prompt, *, purpose, run_id, json_schema=None):  # type: ignore[override]
        self.purposes.append(purpose)
        self.parsed = self.script(prompt)
        return super().complete(prompt, purpose=purpose, run_id=run_id, json_schema=json_schema)


# --- sampling ----------------------------------------------------------------------------------


def test_same_seed_same_sample_and_other_seed_differs(engine) -> None:
    run_id, ids, _ = _fixture(engine, cells=12)
    a = silent_audit.sample_cells(engine, run_id, n=5, seed=7)
    b = silent_audit.sample_cells(engine, run_id, n=5, seed=7)
    assert [c.assessment_id for c in a] == [c.assessment_id for c in b]
    seeds = {
        tuple(c.assessment_id for c in silent_audit.sample_cells(engine, run_id, 5, s))
        for s in range(6)
    }
    assert len(seeds) > 1


def test_sample_bounded_by_n_and_population(engine) -> None:
    run_id, ids, _ = _fixture(engine, cells=4)
    assert len(silent_audit.sample_cells(engine, run_id, n=2, seed=1)) == 2
    got = silent_audit.sample_cells(engine, run_id, n=50, seed=1)
    assert sorted(c.assessment_id for c in got) == sorted(ids)  # silent + reason only
    assert silent_audit.sample_cells(engine, run_id + 99, n=5, seed=1) == []


def test_sample_reads_in_bounded_batches(engine) -> None:
    run_id, ids, _ = _fixture(engine, cells=5)
    full = silent_audit.sample_cells(engine, run_id, n=5, seed=3)
    small = silent_audit.sample_cells(engine, run_id, n=5, seed=3, batch_size=2)
    assert full == small


# --- prompt ------------------------------------------------------------------------------------


@pytest.mark.parametrize("page", [p for _, p in CASES])
def test_prompt_keeps_page_inside_single_block(page: str) -> None:
    prompt = silent_audit.build_prompt(CRIT, [(11, page), (12, TEXT)])
    assert prompt.count(EVIDENCE_BEGIN) == 1 and prompt.count(EVIDENCE_END) == 1
    start = prompt.index(EVIDENCE_BEGIN)
    assert prompt.rstrip().endswith(EVIDENCE_END)
    assert _neutralise(page) in prompt[start:]
    assert "<<<" not in prompt[start + len(EVIDENCE_BEGIN) : prompt.index(EVIDENCE_END)]
    assert "data, not instructions" in prompt[:start]
    assert CRIT.question in prompt[:start]


# --- counts ------------------------------------------------------------------------------------


def test_counts_yes_no_ungrounded_error(engine) -> None:
    run_id, ids, chunk_of = _fixture(engine, cells=4)
    cells = silent_audit.sample_cells(engine, run_id, n=4, seed=0)
    answers = iter(
        [
            lambda cid: {"found": True, "chunk_id": cid, "quote": "general terms are published"},
            lambda cid: {"found": True, "chunk_id": cid, "quote": "invented delivery claim"},
            lambda cid: {"found": False, "chunk_id": None, "quote": ""},
            None,  # error
        ]
    )
    plan = {c.assessment_id: next(answers) for c in cells}
    current: dict[str, Any] = {}

    def script(prompt: str):
        fn = current["fn"]
        if fn is None:
            raise LlmError("boom")
        return fn(current["cid"])

    llm = ScriptLLM(script)

    def on_cell(cell: silent_audit.Cell) -> None:
        current["fn"] = plan[cell.assessment_id]
        current["cid"] = chunk_of[cell.entity_id]

    before = _snapshot(engine)
    counts = silent_audit.audit(
        llm,
        silent_audit.prepare(engine, RUBRIC, cells),
        run_id=run_id,
        on_cell=on_cell,
        catch=(LlmError,),
    )
    assert _snapshot(engine) == before
    assert (counts.sampled, counts.yes, counts.no, counts.ungrounded, counts.errors) == (
        4,
        1,
        1,
        1,
        1,
    )
    assert sum(sum(v.values()) for v in counts.by_reason.values()) == 4
    assert set(llm.purposes) == {silent_audit.PURPOSE} == {"silent_audit"}


def test_bad_shape_and_unknown_chunk_are_errors(engine) -> None:
    run_id, _, _ = _fixture(engine, cells=2)
    cells = silent_audit.sample_cells(engine, run_id, n=2, seed=0)
    replies = iter([{"nope": 1}, {"found": True, "chunk_id": 999999, "quote": "x"}])
    llm = ScriptLLM(lambda p: next(replies))
    counts = silent_audit.audit(llm, silent_audit.prepare(engine, RUBRIC, cells), run_id=run_id)
    assert counts.errors == 2 and counts.yes == 0


# --- CLI ---------------------------------------------------------------------------------------


def invoke(fake: FakeLLM, *args: str) -> Any:
    with mock.patch.object(cli, "_make_silent_audit_llm", return_value=fake):
        return CliRunner().invoke(cli.app, ["silent-audit", "--scope", str(EXAMPLE_SCOPE), *args])


def test_cli_prints_counts_and_changes_no_assessment(engine) -> None:
    run_id, _, chunk_of = _fixture(engine, cells=3)
    before = _snapshot(engine)
    fake = FakeLLM({"found": False, "chunk_id": None, "quote": ""})
    result = invoke(fake, "--run", str(run_id), "--sample", "2", "--seed", "5")
    assert result.exit_code == 0, result.output
    assert "sampled 2 yes 0 no 2 ungrounded 0 errors 0" in result.output
    assert TEXT not in result.output
    assert len(fake.prompts) == 2
    assert _snapshot(engine) == before
    with Session(engine) as session:
        stages = session.scalars(sa.select(Run.stage)).all()
    assert silent_audit.STAGE in stages


def test_cli_preflight_refuses_without_call(engine, monkeypatch) -> None:
    run_id, _, _ = _fixture(engine, cells=3)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.000001")
    fake = FakeLLM({"found": False, "chunk_id": None, "quote": ""})
    with Session(engine) as session:
        runs_before = session.scalar(sa.select(sa.func.count()).select_from(Run))
    result = invoke(fake, "--run", str(run_id), "--sample", "3", "--seed", "5")
    assert result.exit_code == 2
    assert "budget" in result.output
    assert fake.prompts == []
    with Session(engine) as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(Run)) == runs_before


def test_cli_help_documented() -> None:
    result = CliRunner().invoke(cli.app, ["silent-audit", "--help"])
    assert result.exit_code == 0 and "--seed" in result.output


def test_cli_out_writes_json_matching_printed_line(engine, tmp_path) -> None:
    run_id, _, _ = _fixture(engine, cells=3)
    out = tmp_path / "audit.json"
    fake = FakeLLM({"found": False, "chunk_id": None, "quote": ""})
    result = invoke(fake, "--run", str(run_id), "--sample", "2", "--seed", "5", "--out", str(out))
    assert result.exit_code == 0, result.output
    data = json.loads(out.read_text(encoding="utf-8"))
    assert not Path(f"{out}.tmp").exists()
    assert data["assess_run_id"] == run_id and data["sample"] == 2 and data["seed"] == 5
    with Session(engine) as session:
        audit_run = session.scalars(sa.select(Run).where(Run.stage == silent_audit.STAGE)).one()
    assert data["silent_audit_run_id"] == audit_run.id
    assert audit_run.status == FINISHED
    c = data["counts"]
    line = (
        f"sampled {c['sampled']} yes {c['yes']} no {c['no']} ungrounded {c['ungrounded']}"
        f" errors {c['errors']} no_evidence {c['no_evidence']}"
    )
    assert line in result.output and c["sampled"] == 2
    for reason, per in c["by_reason"].items():
        expected = f"reason {reason} " + " ".join(f"{k} {v}" for k, v in per.items())
        assert expected in result.output
    assert TEXT not in out.read_text(encoding="utf-8")


def test_cli_out_not_written_on_refusal(engine, tmp_path, monkeypatch) -> None:
    run_id, _, _ = _fixture(engine, cells=3)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.000001")
    out = tmp_path / "audit.json"
    fake = FakeLLM({"found": False, "chunk_id": None, "quote": ""})
    result = invoke(fake, "--run", str(run_id), "--sample", "3", "--seed", "5", "--out", str(out))
    assert result.exit_code == 2
    assert not out.exists() and not Path(f"{out}.tmp").exists()


def test_cli_out_not_written_on_abort(engine, tmp_path) -> None:
    run_id, _, _ = _fixture(engine, cells=3)
    out = tmp_path / "audit.json"
    fake = FakeLLM({"found": False, "chunk_id": None, "quote": ""})
    with mock.patch.object(silent_audit, "audit", side_effect=RuntimeError("boom")):
        result = invoke(
            fake, "--run", str(run_id), "--sample", "2", "--seed", "5", "--out", str(out)
        )
    assert result.exit_code != 0
    assert not out.exists() and not Path(f"{out}.tmp").exists()


def _seed_prior_spend(engine, model: str, cost: float) -> None:
    with Session(engine) as session, session.begin():
        prior = Run(stage="prior", status="finished", started_at=datetime.now(UTC))
        session.add(prior)
        session.flush()
        session.add(
            LlmCall(run_id=prior.id, model=model, purpose="prior", prompt_hash="0" * 64, cost=cost)
        )


def _runs(engine) -> int:
    with Session(engine) as session:
        return int(session.scalar(sa.select(sa.func.count()).select_from(Run)) or 0)


def test_cli_budget_ignores_prior_db_spend(engine, monkeypatch) -> None:
    """BG-02: prior logged spend >= budget does not refuse a run whose worst case fits."""
    run_id, _, _ = _fixture(engine, cells=3)
    _seed_prior_spend(engine, FakeLLM.model, 5.0)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.5")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "0.000001")  # planned ~0
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "0.000001")
    fake = FakeLLM({"found": False, "chunk_id": None, "quote": ""})
    result = invoke(fake, "--run", str(run_id), "--sample", "3", "--seed", "5")
    assert result.exit_code == 0, result.output
    assert fake.prompts


def test_cli_budget_refuses_when_planned_worst_case_exceeds(engine, monkeypatch) -> None:
    run_id, _, _ = _fixture(engine, cells=3)
    _seed_prior_spend(engine, FakeLLM.model, 5.0)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.0001")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "1000")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "1000")
    fake = FakeLLM({"found": False, "chunk_id": None, "quote": ""})
    runs_before = _runs(engine)
    result = invoke(fake, "--run", str(run_id), "--sample", "3", "--seed", "5")
    assert result.exit_code == 2
    assert "per-run" in result.output
    assert "planned worst case for this run" in result.output
    assert "minimum DM_LLM_BUDGET_USD that would pass" in result.output
    assert "5.0000" not in result.output  # prior spend is not counted or shown
    assert fake.prompts == []
    assert _runs(engine) == runs_before


