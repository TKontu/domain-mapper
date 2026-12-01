"""Tests for ``landscape bakeoff`` (BO-01); temp SQLite variants, neutral ``scopes/_example``."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.assess import Extraction
from core.assessment_store import record_assessment
from core.entity_store import Entity
from core.llm_calls import record_llm_call
from core.runs import Run, create_all
from core.verify import Route

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")


@pytest.fixture(autouse=True)
def clean_env(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DM_DATABASE_URL", f"sqlite:///{tmp_path}/default.sqlite")


def make_db(tmp_path, name: str) -> tuple[str, Engine]:
    url = f"sqlite:///{tmp_path}/{name}.sqlite"
    engine = create_engine(url)
    create_all(engine)
    return url, engine


def entity(engine, domain: str) -> int:
    with Session(engine) as session, session.begin():
        row = Entity(scope_id="example", name=domain, primary_domain=domain, status="in_scope")
        session.add(row)
        session.flush()
        return row.id


def new_run(engine) -> int:
    with Session(engine) as session, session.begin():
        run = Run(stage="assess", status="finished", started_at=datetime.now(UTC))
        session.add(run)
        session.flush()
        return run.id


def assess(engine, entity_id: int, criterion: str, status: str) -> None:
    record_assessment(
        engine,
        entity_id=entity_id,
        criterion_id=criterion,
        extraction=Extraction(
            status=status, quotes=(), rationale="x", checks_passed=True, failures=()
        ),
        route=Route("accept", None, "r"),
        rubric_version="1",
        extractor_model="e",
        verifier_model="v",
        run_id=new_run(engine),
    )


def gold(tmp_path, rows) -> str:
    path = tmp_path / "labels.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return str(path)


def label(domain, criterion, status):
    return {"primary_domain": domain, "criterion_id": criterion, "status": status}


def run(*args):
    return CliRunner().invoke(cli.app, ["bakeoff", "--scope", EXAMPLE_SCOPE, *args])


@pytest.fixture
def variants(tmp_path):
    url_a, a = make_db(tmp_path, "a")
    url_b, b = make_db(tmp_path, "b")
    # Variant "alpha": gets 1 of 2 right; also scores public_terms (only alpha has it).
    x = entity(a, "x.example")
    y = entity(a, "y.example")
    assess(a, x, "iso17100", "strong")
    assess(a, y, "iso17100", "strong")
    assess(a, x, "public_terms", "weak")
    # Variant "beta": different entity ids (insertion order), both right.
    yb = entity(b, "y.example")
    xb = entity(b, "x.example")
    assess(b, xb, "iso17100", "strong")
    assess(b, yb, "iso17100", "weak")
    rid = new_run(a)
    record_llm_call(a, run_id=rid, model="m", purpose="assess", prompt="p", cost=0.25)
    record_llm_call(a, run_id=rid, model="m", purpose="verify", prompt="q", cost=0.5)
    rid = new_run(b)
    record_llm_call(b, run_id=rid, model="m", purpose="assess", prompt="p", cost=0.125)
    a.dispose()
    b.dispose()
    path = gold(
        tmp_path,
        [
            label("x.example", "iso17100", "strong"),
            label("y.example", "iso17100", "weak"),
            label("x.example", "public_terms", "standard"),
        ],
    )
    return path, url_a, url_b


def test_variant_lines_ordered_by_accuracy_with_cost(variants):
    path, url_a, url_b = variants
    result = run("--gold", path, "--variant", f"alpha={url_a}", "--variant", f"beta={url_b}")
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0].startswith("variant beta n 2 unmatched 1 accuracy 1.000")
    assert lines[0].endswith("cost_usd 0.125000 calls 1")
    assert lines[1].startswith("variant alpha n 3 unmatched 0 accuracy 0.333")
    assert lines[1].endswith("cost_usd 0.750000 calls 2")


def test_common_lines_use_pairs_matched_in_all_variants(variants):
    path, url_a, url_b = variants
    result = run("--gold", path, "--variant", f"alpha={url_a}", "--variant", f"beta={url_b}")
    lines = result.output.splitlines()
    assert lines[2] == "common n 2"
    assert lines[3].startswith("common beta accuracy 1.000")
    assert lines[4].startswith("common alpha accuracy 0.500")
    assert len(lines) == 5


@pytest.mark.parametrize(
    "args",
    [
        ["--variant", "a=sqlite:///x.sqlite"],
        ["--variant", "a=sqlite:///x.sqlite", "--variant", "nourl"],
        ["--variant", "a=sqlite:///x.sqlite", "--variant", "=sqlite:///y.sqlite"],
        ["--variant", "a=sqlite:///x.sqlite", "--variant", "a=sqlite:///y.sqlite"],
    ],
)
def test_bad_variants_exit_2_before_database(tmp_path, monkeypatch, args):
    def boom(*_a, **_k):
        raise AssertionError("database opened")

    monkeypatch.setattr(cli, "_open_engine", boom)
    result = run("--gold", gold(tmp_path, []), *args)
    assert result.exit_code == 2
    assert "error:" in result.output
    assert not list(tmp_path.glob("*.sqlite"))


def test_unreachable_database_exits_2(variants, tmp_path):
    path, url_a, _ = variants
    bad = f"sqlite:///{tmp_path}/missing/dir/v.sqlite"
    result = run("--gold", path, "--variant", f"alpha={url_a}", "--variant", f"beta={bad}")
    assert result.exit_code == 2
    assert "error: database unavailable" in result.output
    assert "missing" not in result.output
