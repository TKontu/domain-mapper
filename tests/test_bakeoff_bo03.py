"""Tests for BO-03: per-variant bakeoff cost (``--since``) and fresh variant DBs.

Offline: temp SQLite, fake runner, neutral ``scopes/_example`` (D-003).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from test_bakeoff_bo01 import assess, clean_env, entity, gold, label, make_db, new_run, run
from test_bakeoff_variants_bo02 import FakeRunner, argv, bv, setup

from app import cli
from core.assessment_store import AssessmentRetrievalRow, EvidenceRow
from core.llm_calls import record_llm_call

__all__ = ["clean_env", "setup"]  # pytest fixtures re-exported


def _since_db(tmp_path, name: str, entity_domain: str) -> str:
    url, engine = make_db(tmp_path, name)
    eid = entity(engine, entity_domain)
    assess(engine, eid, "iso17100", "strong")
    rid = new_run(engine)
    record_llm_call(engine, run_id=rid, model="m", purpose="assess", prompt="old", cost=1.0)
    with engine.begin() as conn:
        conn.execute(text("UPDATE llm_call SET created_at = '2020-01-01 00:00:00'"))
    record_llm_call(engine, run_id=rid, model="m", purpose="assess", prompt="new", cost=0.25)
    engine.dispose()
    return url


def test_since_counts_only_newer_llm_calls(tmp_path):
    url_a = _since_db(tmp_path, "a", "x.example")
    url_b = _since_db(tmp_path, "b", "x.example")
    path = gold(tmp_path, [label("x.example", "iso17100", "strong")])
    base = ["--gold", path, "--variant", f"alpha={url_a}", "--variant", f"beta={url_b}"]
    full = run(*base)
    assert full.exit_code == 0, full.output
    assert "cost_usd 1.250000 calls 2" in full.output.splitlines()[0]
    since = run(*base, "--since", "2024-06-01T00:00:00Z")
    assert since.exit_code == 0, since.output
    for full_line, since_line in zip(
        full.output.splitlines()[:2], since.output.splitlines()[:2], strict=True
    ):
        assert since_line.endswith("cost_usd 0.250000 calls 1")
        assert since_line.split(" cost_usd")[0] == full_line.split(" cost_usd")[0]
    assert full.output.splitlines()[2:] == since.output.splitlines()[2:]


def test_bad_since_exits_2_before_database(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("database opened")

    monkeypatch.setattr(cli, "_open_engine", boom)
    result = run(
        "--gold", gold(tmp_path, []), "--variant", "a=sqlite:///x.sqlite",
        "--variant", "b=sqlite:///y.sqlite", "--since", "yesterday",
    )  # fmt: skip
    assert result.exit_code == 2
    assert "error:" in result.output


def test_go_score_command_has_since(setup, capsys):
    before = datetime.now().astimezone()
    assert bv.main(argv(setup, "--go"), FakeRunner()) == 0
    score = next(ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("score: "))
    parts = score.split()
    value = parts[parts.index("--since") + 1]
    stamp = datetime.fromisoformat(value)
    assert stamp.utcoffset() is not None and stamp.utcoffset().total_seconds() == 0
    assert abs((stamp - before).total_seconds()) < 60


def _seed_assessments(base, ids):
    """Gold pair (a, certified_translation) and a non-gold pair (a, iso17100) with dependents."""
    engine = create_engine(f"sqlite:///{base}")
    assess(engine, ids["a.example"], "certified_translation", "strong")
    assess(engine, ids["a.example"], "iso17100", "weak")
    with Session(engine) as session, session.begin():
        for aid in (1, 2):
            session.add(EvidenceRow(assessment_id=aid, chunk_id=1, quote="q", grounded=True))
            session.add(AssessmentRetrievalRow(assessment_id=aid, rank=0, chunk_id=1))
    engine.dispose()


def _rows(path, sql):
    con = sqlite3.connect(path)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_fresh_deletes_gold_pair_assessments_in_copy_only(setup, capsys):
    _seed_assessments(setup["base"], setup["ids"])
    base_before = setup["base"].read_bytes()
    seen: list[list[tuple]] = []

    def runner(cmd, env):
        db = env["DM_DATABASE_URL"].removeprefix("sqlite:///")
        seen.append(_rows(db, "SELECT criterion_id FROM assessment ORDER BY id"))
        return 0

    assert bv.main(argv(setup, "--go", "--fresh"), runner) == 0
    assert seen and all(rows == [("iso17100",)] for rows in seen)
    assert setup["base"].read_bytes() == base_before
    for name in ("n6", "n8_rr"):
        db = setup["out"] / f"{name}.db"
        assert _rows(db, "SELECT id, criterion_id FROM assessment") == [(2, "iso17100")]
        assert _rows(db, "SELECT assessment_id FROM evidence") == [(2,)]
        assert _rows(db, "SELECT assessment_id FROM assessment_retrieval") == [(2,)]
    assert "fresh" in capsys.readouterr().out


def test_dry_run_with_fresh_writes_nothing(setup, capsys):
    _seed_assessments(setup["base"], setup["ids"])
    base_before = setup["base"].read_bytes()
    runner = FakeRunner()
    assert bv.main(argv(setup, "--fresh"), runner) == 0
    out = capsys.readouterr().out
    assert all(" fresh" in ln for ln in out.splitlines() if ln.startswith("variant "))
    assert not setup["out"].exists()
    assert runner.calls == []
    assert setup["base"].read_bytes() == base_before


def test_without_fresh_plan_line_unchanged(setup, capsys):
    assert bv.main(argv(setup), FakeRunner()) == 0
    assert "fresh" not in capsys.readouterr().out
