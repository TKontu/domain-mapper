"""Tests for ``landscape gold-pick`` (GS-01); temp SQLite, neutral ``scopes/_example`` pack."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.llm import HttpResponse
from app import cli
from core.assess import Extraction, Quote
from core.assessment_store import record_assessment
from core.chunk_store import ChunkRow
from core.entity_store import Entity
from core.gold_pick import (
    Cell,
    FrozenEvidence,
    GoldPickBudgetExceeded,
    GoldPickError,
    is_readable,
    make_cloud_judge,
    pick_cells,
    prior_cloud_spend,
    trim_to_passage,
)
from core.llm_calls import LlmCall
from core.runs import Run, create_all
from core.snapshot_store import SnapshotRow
from core.verify import Route

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")
CRITERIA = ("iso17100", "public_terms")
READABLE = (
    "The provider publishes its general terms of service on the website. "
    "They cover liability, confidentiality and payment, and are dated."
)
FETCHED = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def engine(tmp_path, monkeypatch) -> Engine:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", "sqlite:///unused-default.sqlite")
    engine = create_engine(url)
    create_all(engine)
    engine.url_text = url  # type: ignore[attr-defined]
    try:
        yield engine
    finally:
        engine.dispose()


def _run(engine) -> int:
    with Session(engine) as session, session.begin():
        row = Run(stage="assess", status="finished", started_at=datetime.now(UTC))
        session.add(row)
        session.flush()
        return row.id


def seed(
    engine,
    domain: str,
    statuses: dict[str, str],
    text: str = READABLE,
    *,
    seq: int = 0,
    neighbours: dict[int, str] | None = None,
    heading: list[str] | None = None,
) -> int:
    with Session(engine) as session, session.begin():
        ent = Entity(scope_id="example", name=domain, primary_domain=domain, status="in_scope")
        session.add(ent)
        session.flush()
        snap = SnapshotRow(
            entity_id=ent.id,
            url=f"https://{domain}/",
            final_url=f"https://{domain}/terms",
            content_type="text/html",
            sha256="0" * 64,
            fetched_at=FETCHED,
            source_kind="homepage",
        )
        session.add(snap)
        session.flush()
        chunk = ChunkRow(
            snapshot_id=snap.id,
            seq=seq,
            text=text,
            lang="en",
            page=None,
            heading_path=heading or [],
            char_start=0,
            char_end=len(text),
        )
        session.add(chunk)
        session.flush()
        for n_seq, n_text in (neighbours or {}).items():
            session.add(
                ChunkRow(
                    snapshot_id=snap.id,
                    seq=n_seq,
                    text=n_text,
                    lang="en",
                    page=None,
                    heading_path=[],
                    char_start=0,
                    char_end=len(n_text),
                )
            )
        session.flush()
        entity_id, chunk_id = ent.id, chunk.id
    run_id = _run(engine)
    for criterion, status in statuses.items():
        record_assessment(
            engine,
            entity_id=entity_id,
            criterion_id=criterion,
            extraction=Extraction(
                status=status,
                quotes=(
                    Quote(
                        chunk_id=chunk_id,
                        text=text[:20],
                        grounded=True,
                        method="exact",
                        span=(0, 20),
                    ),
                ),
                rationale="x",
                checks_passed=True,
                failures=(),
            ),
            route=Route("accept", None, "r"),
            rubric_version="1",
            extractor_model="e",
            verifier_model="v",
            run_id=run_id,
        )
    return entity_id


def pick(engine, out: Path, *extra: str):
    return CliRunner().invoke(
        cli.app,
        [
            "gold-pick",
            "--scope",
            EXAMPLE_SCOPE,
            "--db",
            engine.url_text,
            "--out",
            str(out),
            *extra,
        ],
    )


def lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def standard_db(engine) -> None:
    seed(engine, "a.example", {"iso17100": "strong", "public_terms": "strong"})
    seed(engine, "b.example", {"iso17100": "weak", "public_terms": "strong"})
    seed(engine, "c.example", {"iso17100": "red_flag", "public_terms": "standard"})
    seed(engine, "d.example", {"iso17100": "weak", "public_terms": "standard"})


def test_cells_are_blind_and_key_is_separate(engine, tmp_path):
    standard_db(engine)
    result = pick(engine, tmp_path / "out")
    assert result.exit_code == 0, result.output
    cells = lines(tmp_path / "out" / "cells.jsonl")
    key = lines(tmp_path / "out" / "cells.key.jsonl")
    assert cells and len(cells) == len(key)
    forbidden = {"status", "confidence", "score", "assessment_id", "rationale"}
    for cell in cells:
        assert set(cell) == {
            "cell_id",
            "primary_domain",
            "criterion_id",
            "criterion",
            "evidence",
        }
        assert not forbidden & set(json.dumps(cell).replace('"', " ").split())
    assert {k["cell_id"] for k in key} == {c["cell_id"] for c in cells}
    for k in key:
        assert set(k) == {"cell_id", "status", "confidence", "assessment_id"}


def test_deterministic_for_same_db(engine, tmp_path):
    standard_db(engine)
    assert pick(engine, tmp_path / "o1").exit_code == 0
    assert pick(engine, tmp_path / "o2").exit_code == 0
    for name in ("cells.jsonl", "cells.key.jsonl"):
        assert (tmp_path / "o1" / name).read_bytes() == (tmp_path / "o2" / name).read_bytes()


def test_status_spread(engine, tmp_path):
    standard_db(engine)
    result = pick(engine, tmp_path / "out", "--entities", "4", "--per-entity", "1")
    assert result.exit_code == 0, result.output
    key = lines(tmp_path / "out" / "cells.key.jsonl")
    assert len(key) == 4
    assert {k["status"] for k in key} == {"strong", "standard", "weak", "red_flag"}


def test_evidence_frozen_with_url_and_fetched_at(engine, tmp_path):
    standard_db(engine)
    assert pick(engine, tmp_path / "out").exit_code == 0
    for cell in lines(tmp_path / "out" / "cells.jsonl"):
        assert cell["criterion"].startswith(("Is the provider", "Are general terms"))
        (ev,) = cell["evidence"]
        assert ev == {
            "chunk_text": READABLE,
            "url": f"https://{cell['primary_domain']}/terms",
            "fetched_at": "2026-05-01T12:00:00+00:00",
            "heading_path": [],
            "prev_text": None,
            "next_text": None,
            "passage": None,
        }


def test_unreadable_evidence_is_skipped(engine, tmp_path):
    seed(engine, "junk.example", {"iso17100": "weak"}, text="\x00\x01\x02 %%%% ####" * 5)
    seed(engine, "a.example", {"iso17100": "strong"})
    assert pick(engine, tmp_path / "out").exit_code == 0
    assert [c["primary_domain"] for c in lines(tmp_path / "out" / "cells.jsonl")] == ["a.example"]


def test_readability_and_trim_helpers():
    assert is_readable(READABLE)
    assert not is_readable("short")
    assert not is_readable("�" * 80)
    assert trim_to_passage(READABLE, "They cover liability") == "They cover liability"
    assert trim_to_passage(READABLE, "not in the text") == READABLE
    assert trim_to_passage(READABLE, "") == READABLE


# --- --clean ------------------------------------------------------------------


class FakeTransport:
    """Anthropic-shaped responses; rejects cells whose prompt mentions ``reject_domain``."""

    def __init__(self, reject: str | None = None, passage: str = "") -> None:
        self.reject = reject
        self.passage = passage
        self.calls = 0

    def __call__(self, url, *, headers, body, timeout):
        self.calls += 1
        payload = json.loads(body)
        prompt = payload["messages"][0]["content"]
        assert "temperature" not in payload and "top_p" not in payload
        accept = self.reject is None or self.reject not in prompt
        out = {"accept": accept, "reason": "r", "passages": [self.passage]}
        resp = {
            "content": [{"type": "tool_use", "name": "emit_result", "input": out}],
            "usage": {"input_tokens": 1000, "output_tokens": 100},
        }
        return HttpResponse(200, json.dumps(resp).encode())


@pytest.fixture
def cloud_env(monkeypatch, tmp_path):
    monkeypatch.setenv("DM_CLOUD_LLM_API_KEY", "test-key")
    monkeypatch.setenv("DM_CLOUD_LLM_MODEL", "cloud-test")
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "25")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "3")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "15")
    monkeypatch.setenv("DM_CLOUD_SPEND_LEDGER", str(tmp_path / "cloud-spend.jsonl"))


def use_transport(monkeypatch, transport) -> None:
    monkeypatch.setattr(cli, "_gold_pick_transport", lambda: transport)


def llm_rows(engine) -> list[LlmCall]:
    with Session(engine) as session:
        return list(session.query(LlmCall).order_by(LlmCall.id))


def test_clean_replaces_rejected_and_logs_each_call(engine, tmp_path, cloud_env, monkeypatch):
    standard_db(engine)
    args = ("--entities", "2", "--per-entity", "1")
    assert pick(engine, tmp_path / "plain", *args).exit_code == 0
    first = lines(tmp_path / "plain" / "cells.jsonl")[0]["primary_domain"]
    transport = FakeTransport(reject=first, passage="They cover liability")
    use_transport(monkeypatch, transport)
    result = pick(engine, tmp_path / "out", *args, "--clean")
    assert result.exit_code == 0, result.output
    cells = lines(tmp_path / "out" / "cells.jsonl")
    assert len(cells) == 2
    assert first not in {c["primary_domain"] for c in cells}
    # GS-05: cleaning keeps the whole chunk and stores the verified passage beside it.
    assert all(c["evidence"][0]["chunk_text"] == READABLE for c in cells)
    assert all(c["evidence"][0]["passage"] == "They cover liability" for c in cells)
    rows = llm_rows(engine)
    assert len(rows) == transport.calls >= 3
    assert all(r.model == "cloud-test" and r.purpose == "gold_clean" for r in rows)
    with Session(engine) as session:
        assert session.get(Run, rows[0].run_id).stage == "gold-pick"
    report = CliRunner().invoke(cli.app, ["cost-report"], env={"DM_DATABASE_URL": engine.url_text})
    assert "stage gold-pick purpose gold_clean model cloud-test" in report.output


def test_clean_call_count_is_bounded(engine, tmp_path, cloud_env, monkeypatch):
    for i in range(6):
        seed(engine, f"e{i}.example", {"iso17100": "weak", "public_terms": "strong"})
    transport = FakeTransport(reject=".example")  # rejects everything
    use_transport(monkeypatch, transport)
    result = pick(engine, tmp_path / "out", "--entities", "2", "--per-entity", "1", "--clean")
    assert transport.calls == 4  # 2 x target
    assert result.exit_code == 0, result.output
    assert lines(tmp_path / "out" / "cells.jsonl") == []


def test_prior_run_spend_does_not_block_fresh_run(engine, tmp_path, cloud_env, monkeypatch):
    standard_db(engine)
    with Session(engine) as session, session.begin():
        prior = Run(stage="gold-pick", status="finished", started_at=datetime.now(UTC))
        session.add(prior)
        session.flush()
        prior_id = prior.id
        session.add(
            LlmCall(
                run_id=prior_id,
                model="cloud-test",
                purpose="gold_clean",
                prompt_hash="0" * 64,
                cost=30.0,
            )
        )
    transport = FakeTransport()
    use_transport(monkeypatch, transport)
    result = pick(engine, tmp_path / "out", "--entities", "2", "--per-entity", "1", "--clean")
    assert result.exit_code == 0, result.output
    cells = lines(tmp_path / "out" / "cells.jsonl")
    assert len(cells) == 2
    assert transport.calls == 2
    rows = llm_rows(engine)
    new_rows = [r for r in rows if r.run_id != prior_id]
    assert len(new_rows) == 2
    assert len({r.run_id for r in new_rows}) == 1


def test_per_run_budget_stops_before_exceeding_call(engine, tmp_path, cloud_env, monkeypatch):
    standard_db(engine)
    # 1000 USD/Mtok in & out: FakeTransport logs 1.1 USD per call (1000 in, 100 out),
    # while worst_case_cost is ~2.2 USD -> budget 3.0 allows call 1, stops before call 2.
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "3.0")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "1000")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "1000")
    transport = FakeTransport()
    use_transport(monkeypatch, transport)
    result = pick(engine, tmp_path / "out", "--entities", "2", "--per-entity", "1", "--clean")
    assert result.exit_code == 2
    assert "per-run budget" in result.output
    assert "picked 1/2 cells" in result.output
    assert "1 target left" in result.output
    assert "6 open candidates left" in result.output
    assert "judged 1" in result.output
    assert "DM_LLM_BUDGET_USD" in result.output
    assert "--entities" in result.output
    assert transport.calls == 1
    assert len(llm_rows(engine)) == 1
    assert not (tmp_path / "out" / "cells.jsonl").exists()
    assert not (tmp_path / "out" / "cells.key.jsonl").exists()
    with Session(engine) as session:
        runs = list(session.query(Run).filter(Run.stage == "gold-pick"))
        assert len(runs) == 1
        assert runs[0].status == "failed"


def test_per_run_budget_stops_at_zero_picked_cli(engine, tmp_path, cloud_env, monkeypatch):
    standard_db(engine)
    # worst_case_cost is ~2.2 USD at 1000/1000 -> budget 0.5 refuses before call 1.
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.5")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "1000")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "1000")
    transport = FakeTransport()
    use_transport(monkeypatch, transport)
    result = pick(engine, tmp_path / "out", "--entities", "2", "--per-entity", "1", "--clean")
    assert result.exit_code == 2
    assert "per-run budget" in result.output
    assert "picked 0/2 cells" in result.output
    assert "2 target left" in result.output
    assert "8 open candidates left" in result.output
    assert "judged 0" in result.output
    assert "DM_LLM_BUDGET_USD" in result.output
    assert "--entities" in result.output
    assert transport.calls == 0
    assert len(llm_rows(engine)) == 0
    assert not (tmp_path / "out" / "cells.jsonl").exists()
    assert not (tmp_path / "out" / "cells.key.jsonl").exists()


def test_pick_cells_budget_exceeded_mid_run_and_zero_picked(engine):
    standard_db(engine)
    criteria = {
        "iso17100": "Is ISO 17100 certified?",
        "public_terms": "Are general terms published?",
    }
    with Session(engine) as session, session.begin():
        run = Run(stage="gold-pick", status="running", started_at=datetime.now(UTC))
        session.add(run)
        session.flush()
        run_id = run.id

    def log_call(cost: float):
        def _complete(_prompt: str) -> dict[str, object]:
            with Session(engine) as session, session.begin():
                session.add(
                    LlmCall(
                        run_id=run_id,
                        model="cloud-test",
                        purpose="gold_clean",
                        prompt_hash="a" * 64,
                        cost=cost,
                    )
                )
            return {"accept": True, "reason": "ok", "passages": [""]}

        return _complete

    # Zero-picked case: budget too small for even the first call (worst ~2.2 USD).
    zero_judge = make_cloud_judge(
        log_call(1.1),
        engine,
        model="cloud-test",
        budget_usd=0.5,
        rate_in=1000.0,
        rate_out=1000.0,
        max_tokens=1024,
        run_id=run_id,
    )
    with pytest.raises(GoldPickBudgetExceeded) as zero_info:
        pick_cells(engine, "example", criteria, entities=2, per_entity=1, judge=zero_judge)
    zero_exc = zero_info.value
    assert isinstance(zero_exc, GoldPickError)
    assert "per-run budget" in str(zero_exc)
    assert "picked 0/2 cells" in str(zero_exc)
    assert "2 target left" in str(zero_exc)
    assert "8 open candidates left" in str(zero_exc)
    assert "judged 0" in str(zero_exc)
    assert zero_exc.picked == 0
    assert zero_exc.target == 2
    assert zero_exc.remaining_target == 2
    assert zero_exc.remaining_candidates == 8
    assert zero_exc.judged == 0
    assert zero_exc.spent_usd == pytest.approx(0.0)
    assert zero_exc.budget_usd == pytest.approx(0.5)
    assert zero_exc.worst_usd > 0.5

    # Mid-run case (per-run): budget 3.0 allows 1 call (cost 1.1), refuses call 2 (1.1 + ~2.2 > 3.0).
    mid_judge = make_cloud_judge(
        log_call(1.1),
        engine,
        model="cloud-test",
        budget_usd=3.0,
        rate_in=1000.0,
        rate_out=1000.0,
        max_tokens=1024,
        run_id=run_id,
    )
    with pytest.raises(GoldPickBudgetExceeded) as mid_info:
        pick_cells(engine, "example", criteria, entities=2, per_entity=1, judge=mid_judge)
    mid_exc = mid_info.value
    assert isinstance(mid_exc, GoldPickError)
    assert "per-run budget" in str(mid_exc)
    assert "picked 1/2 cells" in str(mid_exc)
    assert "1 target left" in str(mid_exc)
    assert "6 open candidates left" in str(mid_exc)
    assert "judged 1" in str(mid_exc)
    assert mid_exc.picked == 1
    assert mid_exc.target == 2
    assert mid_exc.remaining_target == 1
    assert mid_exc.remaining_candidates == 6
    assert mid_exc.judged == 1
    assert mid_exc.spent_usd == pytest.approx(1.1)
    assert mid_exc.budget_usd == pytest.approx(3.0)
    assert mid_exc.spent_usd + mid_exc.worst_usd > mid_exc.budget_usd

    # Legacy cumulative mode (run_id=None) keeps "budget" wording and attaches remaining counts.
    legacy_judge = make_cloud_judge(
        log_call(1.1),
        engine,
        model="cloud-test",
        budget_usd=1.5,
        rate_in=1000.0,
        rate_out=1000.0,
        max_tokens=1024,
        run_id=None,
    )
    with pytest.raises(GoldPickBudgetExceeded) as legacy_info:
        pick_cells(engine, "example", criteria, entities=2, per_entity=1, judge=legacy_judge)
    legacy_exc = legacy_info.value
    assert "budget:" in str(legacy_exc)
    assert "per-run budget" not in str(legacy_exc)
    assert legacy_exc.picked == 0
    assert legacy_exc.target == 2
    assert legacy_exc.remaining_target == 2
    assert legacy_exc.remaining_candidates == 8
    assert legacy_exc.judged == 0


def test_prior_cloud_spend_and_make_cloud_judge_run_id_modes(engine):
    with Session(engine) as session, session.begin():
        r1 = Run(stage="gold-pick", status="finished", started_at=datetime.now(UTC))
        r2 = Run(stage="gold-pick", status="running", started_at=datetime.now(UTC))
        session.add_all([r1, r2])
        session.flush()
        r1_id, r2_id = r1.id, r2.id
        session.add_all(
            [
                LlmCall(
                    run_id=r1_id,
                    model="cloud-test",
                    purpose="gold_clean",
                    prompt_hash="1" * 64,
                    cost=9.5,
                ),
                LlmCall(
                    run_id=r2_id,
                    model="cloud-test",
                    purpose="gold_clean",
                    prompt_hash="2" * 64,
                    cost=0.25,
                ),
            ]
        )

    assert prior_cloud_spend(engine, "cloud-test") == pytest.approx(9.75)
    assert prior_cloud_spend(engine, "cloud-test", run_id=r1_id) == pytest.approx(9.5)
    assert prior_cloud_spend(engine, "cloud-test", run_id=r2_id) == pytest.approx(0.25)

    cell = Cell(
        cell_id="c-0000000000000001",
        primary_domain="a.example",
        criterion_id="public_terms",
        criterion="Are general terms published?",
        evidence=(FrozenEvidence(READABLE, "https://a.example/terms", FETCHED.isoformat()),),
        status="strong",
        confidence=0.9,
        assessment_id=1,
    )
    called: list[str] = []

    def fake_complete(prompt: str) -> dict[str, object]:
        called.append(prompt)
        return {"accept": True, "reason": "ok", "passages": [""]}

    # Legacy cumulative mode (run_id=None) sees 9.75 USD and refuses under budget 1.0.
    legacy_judge = make_cloud_judge(
        fake_complete,
        engine,
        model="cloud-test",
        budget_usd=1.0,
        rate_in=3.0,
        rate_out=15.0,
        max_tokens=1024,
    )
    with pytest.raises(GoldPickError, match="budget"):
        legacy_judge(cell)
    assert called == []

    # Per-run mode (int run_id=r2_id) sees only 0.25 USD and allows the call under budget 1.0.
    per_run_judge = make_cloud_judge(
        fake_complete,
        engine,
        model="cloud-test",
        budget_usd=1.0,
        rate_in=3.0,
        rate_out=15.0,
        max_tokens=1024,
        run_id=r2_id,
    )
    assert per_run_judge(cell).accept is True
    assert len(called) == 1

    # Per-run mode with callable run_id refuses with "per-run budget" when over budget.
    tight_judge = make_cloud_judge(
        fake_complete,
        engine,
        model="cloud-test",
        budget_usd=0.26,
        rate_in=3.0,
        rate_out=15.0,
        max_tokens=1024,
        run_id=lambda: r2_id,
    )
    with pytest.raises(GoldPickBudgetExceeded, match="per-run budget") as tight_info:
        tight_judge(cell)
    tight_exc = tight_info.value
    assert isinstance(tight_exc, GoldPickError)
    assert tight_exc.spent_usd == pytest.approx(0.25)
    assert tight_exc.budget_usd == pytest.approx(0.26)
    assert tight_exc.worst_usd > 0.01
    assert tight_exc.picked is None
    assert tight_exc.target is None
    assert tight_exc.remaining_target is None
    assert tight_exc.remaining_candidates is None
    assert tight_exc.judged is None
    assert len(called) == 1


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("DM_LLM_BUDGET_USD", "0"),
        ("DM_CLOUD_COST_PER_MTOK_IN", "0"),
        ("DM_CLOUD_COST_PER_MTOK_OUT", "0"),
    ],
)
def test_clean_refuses_without_live_cap(engine, tmp_path, cloud_env, monkeypatch, var, value):
    standard_db(engine)
    monkeypatch.setenv(var, value)
    transport = FakeTransport()
    use_transport(monkeypatch, transport)
    result = pick(engine, tmp_path / "out", "--clean")
    assert result.exit_code == 2
    assert transport.calls == 0
    assert not (tmp_path / "out" / "cells.jsonl").exists()


def test_clean_requires_cloud_backend(engine, tmp_path, cloud_env):
    result = pick(engine, tmp_path / "out", "--clean", "--backend", "local")
    assert result.exit_code == 2


# --- GS-05: page context and minimum evidence ----------------------------------


def test_neighbours_by_seq_within_snapshot(engine, tmp_path):
    seed(
        engine,
        "a.example",
        {"iso17100": "strong"},
        seq=5,
        neighbours={4: "before text", 6: "after text", 9: "far away"},
        heading=["Terms", "Liability"],
    )
    seed(engine, "b.example", {"iso17100": "weak"}, seq=0, neighbours={1: "b next"})
    # a third snapshot whose seq 4/6 must never leak into a.example
    seed(engine, "c.example", {}, seq=4, neighbours={6: "other snapshot"})
    assert pick(engine, tmp_path / "out").exit_code == 0
    by = {c["primary_domain"]: c["evidence"][0] for c in lines(tmp_path / "out" / "cells.jsonl")}
    a, b = by["a.example"], by["b.example"]
    assert (a["prev_text"], a["next_text"]) == ("before text", "after text")
    assert a["heading_path"] == ["Terms", "Liability"]
    assert a["chunk_text"] == READABLE
    assert (b["prev_text"], b["next_text"]) == (None, "b next")


def test_min_evidence_chars_skips_before_judge(engine, tmp_path, cloud_env, monkeypatch):
    short = ("Short readable evidence text about terms. " * 5)[:200]
    seed(engine, "a.example", {"iso17100": "strong"}, text=short)
    transport = FakeTransport()
    use_transport(monkeypatch, transport)
    result = pick(engine, tmp_path / "out", "--clean", "--min-evidence-chars", "300")
    assert result.exit_code == 0, result.output
    assert transport.calls == 0
    assert lines(tmp_path / "out" / "cells.jsonl") == []
    assert "too_short 1" in result.output
    default = pick(engine, tmp_path / "d")
    assert default.exit_code == 0 and len(lines(tmp_path / "d" / "cells.jsonl")) == 1
    assert "too_short 0" in default.output
