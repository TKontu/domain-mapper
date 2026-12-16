"""Tests for ``landscape silent-audit --extractor-model`` (AUDIT-757).

Offline only: temp SQLite, fake HTTP transport, ``scopes/_example`` only.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters import llm as llm_module
from adapters.llm import HttpResponse, LlmError, RunSpend
from app import cli
from core import silent_audit
from core.assessment_store import AssessmentRow
from core.chunk_store import store_chunks
from core.chunking import Chunk
from core.entity_store import Entity
from core.llm_calls import LlmCall
from core.runs import FAILED, FINISHED, Run, create_all
from core.scope_pack import load_scope_pack
from core.snapshot_store import SnapshotRow
from tests.test_understand import FakeLLM

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")
RUBRIC = load_scope_pack(Path(EXAMPLE_SCOPE)).rubric
CRIT = next(c for t in RUBRIC.topics for c in t.criteria if c.id == "public_terms")
TEXT = "Our general terms are published on the terms page of this site."

NAMED_MODEL = "deepseek-v4-flash"
NAMED_SPEC = f"deepseek/{NAMED_MODEL}"
NAMED_URL = "https://ds.example/v1/chat/completions"


@pytest.fixture
def db_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)  # no stray .env
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    return url


@pytest.fixture
def engine(db_url: str):
    eng = sa.create_engine(db_url)
    create_all(eng)
    try:
        yield eng
    finally:
        eng.dispose()


def _named_env(monkeypatch: pytest.MonkeyPatch, **extra: str) -> None:
    env = {
        "DM_DEEPSEEK_BASE_URL": "https://ds.example/v1",
        "DM_DEEPSEEK_API_KEY": "k-ds",
        "DM_EXTRACTOR_MODEL": NAMED_SPEC,
        "DM_MODEL_RATES": f"{NAMED_MODEL}=0.3/1.2",
        "DM_LLM_BUDGET_USD": "5.0",
        "DM_CLOUD_COST_PER_MTOK_IN": "0",
        "DM_CLOUD_COST_PER_MTOK_OUT": "0",
        "DM_CLOUD_TOTAL_BUDGET_USD": "1000",
        "DM_CLOUD_SPEND_LEDGER": str(Path.cwd() / "ledger.jsonl"),
    }
    env.update(extra)
    for key, value in env.items():
        monkeypatch.setenv(key, value)


def _seed_silent_cells(engine: sa.Engine, count: int = 3) -> tuple[int, list[int], dict[int, int]]:
    """Create one assess run and ``count`` silent abstained cells with indexed chunks."""
    with Session(engine) as session, session.begin():
        run = Run(stage="assess", status="finished")
        session.add(run)
        session.flush()
        assess_run_id = run.id
    reasons = ["not_in_inventory", "not_addressed"]
    cell_ids: list[int] = []
    chunk_of: dict[int, int] = {}
    for i in range(count):
        with Session(engine) as session, session.begin():
            entity = Entity(
                scope_id="example",
                name=f"e{i}",
                primary_domain=f"e{i}.example",
                status="in_scope",
            )
            session.add(entity)
            session.flush()
            eid = entity.id
            snap = SnapshotRow(
                entity_id=eid,
                url=f"https://e{i}.example/terms",
                final_url=f"https://e{i}.example/terms",
                content_type="text/html",
                sha256="0" * 64,
                fetched_at=datetime.now(UTC),
                source_kind="web",
            )
            session.add(snap)
            session.flush()
            snap_id = snap.id
        store_chunks(
            engine,
            snap_id,
            [
                Chunk(
                    seq=0,
                    text=TEXT,
                    page=None,
                    heading_path=("Terms",),
                    char_start=0,
                    char_end=len(TEXT),
                )
            ],
        )
        with engine.connect() as conn:
            chunk_id = int(
                conn.execute(
                    sa.text("SELECT id FROM chunk WHERE snapshot_id = :s ORDER BY seq LIMIT 1"),
                    {"s": snap_id},
                ).scalar_one()
            )
        chunk_of[eid] = chunk_id
        with Session(engine) as session, session.begin():
            row = AssessmentRow(
                entity_id=eid,
                criterion_id=CRIT.id,
                status="silent",
                rationale="r",
                rubric_version="v",
                extractor_model="m",
                verifier_model="m",
                route_kind="silent",
                abstain_reason=reasons[i % 2],
                pipeline="staged",
                run_id=assess_run_id,
            )
            session.add(row)
            session.flush()
            cell_ids.append(row.id)
    return assess_run_id, cell_ids, chunk_of


def _ok_response(
    payload: object, *, prompt_tokens: int = 50, completion_tokens: int = 20
) -> HttpResponse:
    content = payload if isinstance(payload, str) else json.dumps(payload)
    reply = {
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }
    return HttpResponse(status=200, body=json.dumps(reply).encode())


def _cli(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["silent-audit", "--scope", EXAMPLE_SCOPE, *args])


def _runs(engine: sa.Engine) -> list[tuple[str, str]]:
    with Session(engine) as session:
        rows = session.execute(sa.select(Run.stage, Run.status).order_by(Run.id)).all()
        return [(stage, status) for stage, status in rows]


def _llm_calls(engine: sa.Engine) -> list[LlmCall]:
    with Session(engine) as session:
        return list(session.scalars(sa.select(LlmCall).order_by(LlmCall.id)))


# --- 1. Default path unchanged ---------------------------------------------------------------


def test_default_path_unchanged_uses_cloud_seam_and_no_preflight(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "5.0")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "3.0")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "15.0")
    run_id, _, _ = _seed_silent_cells(engine, count=2)
    fake = FakeLLM({"found": False, "chunk_id": None, "quote": ""})
    with (
        mock.patch.object(cli, "_make_silent_audit_llm", return_value=fake) as make_cloud,
        mock.patch.object(cli, "_preflight_named") as preflight,
    ):
        result = _cli("--run", str(run_id), "--sample", "2", "--seed", "0")
    assert result.exit_code == 0, result.output
    assert "sampled 2 yes 0 no 2 ungrounded 0 errors 0" in result.output
    assert make_cloud.call_count == 1
    assert not preflight.called
    assert _runs(engine) == [("assess", FINISHED), (silent_audit.STAGE, FINISHED)]


# --- 2. Happy path with --extractor-model ----------------------------------------------------


def test_extractor_model_happy_path_preflight_shared_spend_and_out_json(
    engine: sa.Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    run_id, _, _ = _seed_silent_cells(engine, count=2)
    out = tmp_path / "audit.json"
    seen_urls: list[str] = []

    def fake_post(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        seen_urls.append(url)
        if len(seen_urls) == 1:
            return _ok_response("ok", prompt_tokens=10, completion_tokens=2)
        return _ok_response(
            {"found": False, "chunk_id": None, "quote": ""},
            prompt_tokens=80,
            completion_tokens=25,
        )

    monkeypatch.setattr(llm_module, "urllib_transport", fake_post)
    real_named = cli.build_named_llm
    spends: list[RunSpend | None] = []

    def spy_named(settings: Any, named: Any, **kw: Any) -> Any:
        spends.append(kw.get("spend"))
        return real_named(settings, named, **kw)

    with mock.patch.object(cli, "build_named_llm", side_effect=spy_named):
        result = _cli(
            "--run",
            str(run_id),
            "--sample",
            "2",
            "--seed",
            "5",
            "--out",
            str(out),
            "--extractor-model",
        )

    assert result.exit_code == 0, result.output
    assert f"preflight: DM_EXTRACTOR_MODEL {NAMED_MODEL} on provider deepseek" in result.output
    assert "sampled 2 yes 0 no 2 ungrounded 0 errors 0" in result.output
    assert seen_urls == [NAMED_URL, NAMED_URL, NAMED_URL]
    assert len(spends) == 2
    assert isinstance(spends[0], RunSpend) and spends[0] is spends[1]
    assert _runs(engine) == [
        ("assess", FINISHED),
        ("preflight", FINISHED),
        (silent_audit.STAGE, FINISHED),
    ]
    calls = _llm_calls(engine)
    assert len(calls) == 3
    assert all(c.model == NAMED_MODEL for c in calls)
    assert all((c.cost or 0.0) > 0 for c in calls)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["assess_run_id"] == run_id
    assert data["sample"] == 2 and data["seed"] == 5
    assert data["counts"]["sampled"] == 2 and data["counts"]["no"] == 2
    assert "cap_stop" not in data


# --- 3. Setup & budget refusals --------------------------------------------------------------


def test_extractor_model_refuses_zero_budget_before_db(
    engine: sa.Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch, DM_LLM_BUDGET_USD="0")
    out = tmp_path / "audit.json"
    with mock.patch.object(cli, "_open_engine") as open_db:
        result = _cli("--run", "1", "--sample", "2", "--out", str(out), "--extractor-model")
    assert result.exit_code == 2, result.output
    assert "DM_LLM_BUDGET_USD" in result.output
    assert not open_db.called
    assert not out.exists()


def test_extractor_model_refuses_missing_or_bare_model_before_db(
    engine: sa.Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch, DM_EXTRACTOR_MODEL=NAMED_MODEL)
    out = tmp_path / "audit.json"
    with mock.patch.object(cli, "_open_engine") as open_db:
        result = _cli("--run", "1", "--sample", "2", "--out", str(out), "--extractor-model")
    assert result.exit_code == 2, result.output
    assert "provider" in result.output.lower()
    assert not open_db.called
    assert not out.exists()


def test_extractor_model_refuses_unconfigured_provider_before_db(
    engine: sa.Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    monkeypatch.delenv("DM_DEEPSEEK_BASE_URL")
    out = tmp_path / "audit.json"
    with mock.patch.object(cli, "_open_engine") as open_db:
        result = _cli("--run", "1", "--sample", "2", "--out", str(out), "--extractor-model")
    assert result.exit_code == 2, result.output
    assert "deepseek" in result.output.lower()
    assert not open_db.called
    assert not out.exists()


@pytest.mark.parametrize("rates", ["", f"{NAMED_MODEL}=0/1.2", f"{NAMED_MODEL}=0.3/0"])
def test_extractor_model_refuses_missing_or_zero_rates_before_db(
    engine: sa.Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rates: str,
) -> None:
    _named_env(monkeypatch, DM_MODEL_RATES=rates)
    out = tmp_path / "audit.json"
    with mock.patch.object(cli, "_open_engine") as open_db:
        result = _cli("--run", "1", "--sample", "2", "--out", str(out), "--extractor-model")
    assert result.exit_code == 2, result.output
    assert "DM_MODEL_RATES" in result.output
    assert "DM_EXTRACTOR_MODEL" in result.output or NAMED_MODEL in result.output
    assert not open_db.called
    assert not out.exists()


def test_extractor_model_refuses_projected_cost_over_budget_using_named_rates(
    engine: sa.Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Cloud rates are 0; named rates are high so projected cost exceeds DM_LLM_BUDGET_USD.
    _named_env(
        monkeypatch,
        DM_MODEL_RATES=f"{NAMED_MODEL}=1000/1000",
        DM_LLM_BUDGET_USD="0.0001",
    )
    run_id, _, _ = _seed_silent_cells(engine, count=2)
    out = tmp_path / "audit.json"
    with (
        mock.patch.object(cli, "_preflight_named") as preflight,
        mock.patch.object(llm_module, "urllib_transport") as post,
    ):
        result = _cli(
            "--run",
            str(run_id),
            "--sample",
            "2",
            "--seed",
            "0",
            "--out",
            str(out),
            "--extractor-model",
        )
    assert result.exit_code == 2, result.output
    assert "budget" in result.output.lower()
    assert NAMED_MODEL in result.output
    assert not preflight.called
    assert not post.called
    assert _runs(engine) == [("assess", FINISHED)]
    assert not out.exists()


def test_extractor_model_unbuildable_client_exits_2_before_preflight(
    engine: sa.Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    run_id, _, _ = _seed_silent_cells(engine, count=1)
    out = tmp_path / "audit.json"
    with (
        mock.patch.object(cli, "_make_silent_audit_named_llm", side_effect=LlmError("bad setup")),
        mock.patch.object(cli, "_preflight_named") as preflight,
    ):
        result = _cli(
            "--run",
            str(run_id),
            "--sample",
            "1",
            "--seed",
            "0",
            "--out",
            str(out),
            "--extractor-model",
        )
    assert result.exit_code == 2, result.output
    assert "bad setup" in result.output
    assert not preflight.called
    assert _runs(engine) == [("assess", FINISHED)]
    assert not out.exists()


# --- 4. Preflight failure --------------------------------------------------------------------


def test_extractor_model_preflight_failure_exits_2_no_audit_run_no_out(
    engine: sa.Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    run_id, _, _ = _seed_silent_cells(engine, count=2)
    out = tmp_path / "audit.json"

    def fail_post(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        return HttpResponse(status=500, body=b"upstream down")

    monkeypatch.setattr(llm_module, "urllib_transport", fail_post)
    result = _cli(
        "--run", str(run_id), "--sample", "2", "--seed", "0", "--out", str(out), "--extractor-model"
    )
    assert result.exit_code == 2, result.output
    assert "preflight failed" in result.output
    assert _runs(engine) == [("assess", FINISHED), ("preflight", FAILED)]
    assert not out.exists() and not Path(f"{out}.tmp").exists()


# --- 5. Mid-run LlmBudgetExceeded cap stop ---------------------------------------------------


def test_extractor_model_budget_exceeded_mid_run_cap_stop(
    engine: sa.Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Rates: $10/1M in, $10/1M out. Budget $0.20 easily covers worst-case projected cost for 2
    # short cells (~$0.09 at default 4096 max_tokens -> ~$0.041/cell = ~$0.082 total), while the
    # first audit call reports 25,000 tokens ($0.25) pushing shared spend over $0.20 so cell 2
    # triggers LlmBudgetExceeded.
    _named_env(
        monkeypatch,
        DM_MODEL_RATES=f"{NAMED_MODEL}=10/10",
        DM_LLM_BUDGET_USD="0.20",
    )
    run_id, _, _ = _seed_silent_cells(engine, count=2)
    out = tmp_path / "audit.json"
    responses = iter(
        [
            _ok_response("ok", prompt_tokens=10, completion_tokens=2),
            _ok_response(
                {"found": False, "chunk_id": None, "quote": ""},
                prompt_tokens=20_000,
                completion_tokens=5_000,
            ),
        ]
    )

    def fake_post(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        return next(responses)

    monkeypatch.setattr(llm_module, "urllib_transport", fake_post)
    result = _cli(
        "--run", str(run_id), "--sample", "2", "--seed", "0", "--out", str(out), "--extractor-model"
    )
    assert result.exit_code == 1, result.output
    assert "not_done 1" in result.output
    assert "DM_LLM_BUDGET_USD" in result.output
    assert _runs(engine) == [
        ("assess", FINISHED),
        ("preflight", FINISHED),
        (silent_audit.STAGE, FAILED),
    ]
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["counts"]["no"] == 1
    assert data["cap_stop"]["cap_usd"] == 0.20
    assert data["cap_stop"]["spend_usd"] > 0.20
    assert data["cap_stop"]["cells_not_done"] == 1
    assert len(data["cap_stop"]["assessments_not_done"]) == 1


# --- 6. Help output --------------------------------------------------------------------------


def test_cli_help_documents_extractor_model() -> None:
    result = CliRunner().invoke(cli.app, ["silent-audit", "--help"])
    assert result.exit_code == 0, result.output
    assert "--extractor-model" in result.output
