"""Tests for ``core.evidence_audit`` and ``landscape evidence-audit`` (EQ-01); temp SQLite."""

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
from core.assess import Extraction, Quote
from core.assessment_store import record_assessment
from core.chunk_store import ChunkRow
from core.entity_store import Entity
from core.evidence_audit import (
    build_report,
    length_bucket,
    load_sample,
    page_type,
    sample_current_ids,
)
from core.runs import Run, create_all
from core.snapshot_store import SnapshotRow
from core.verify import Route

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")
VERSION = "0.0.1"


@pytest.fixture
def engine(tmp_path, monkeypatch) -> Engine:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    engine = create_engine(url)
    create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def add_run(engine: Engine) -> int:
    with Session(engine) as session, session.begin():
        run = Run(stage="assess", status="finished", started_at=datetime.now(UTC))
        session.add(run)
        session.flush()
        return run.id


def add_entity(engine: Engine, name: str) -> int:
    with Session(engine) as session, session.begin():
        entity = Entity(
            scope_id="example", name=name, primary_domain=f"{name}.example", status="in_scope"
        )
        session.add(entity)
        session.flush()
        return entity.id


def add_chunk(engine: Engine, url: str, length: int, source_kind: str = "crawl") -> int:
    with Session(engine) as session, session.begin():
        snap = SnapshotRow(
            entity_id=None,
            url=url,
            final_url=url,
            content_type="text/html",
            sha256="0" * 64,
            fetched_at=datetime.now(UTC),
            source_kind=source_kind,
        )
        session.add(snap)
        session.flush()
        chunk = ChunkRow(
            snapshot_id=snap.id,
            seq=0,
            text="x" * length,
            lang=None,
            page=None,
            heading_path=[],
            char_start=0,
            char_end=length,
        )
        session.add(chunk)
        session.flush()
        return chunk.id


def add(engine, run_id, entity_id, criterion, status, chunk_ids) -> int:
    quotes = tuple(Quote(c, "q", True, "exact", (0, 1)) for c in chunk_ids)
    kind = "silent" if status == "silent" else "accept"
    return record_assessment(
        engine,
        entity_id=entity_id,
        criterion_id=criterion,
        extraction=Extraction(
            status=status, quotes=quotes, rationale="x", checks_passed=True, failures=()
        ),
        route=Route(kind, None, "r"),
        rubric_version=VERSION,
        extractor_model="e",
        verifier_model="v",
        run_id=run_id,
    )


def audit(out: Path, *extra: str):
    return CliRunner().invoke(
        cli.app,
        ["evidence-audit", "--scope", EXAMPLE_SCOPE, "--out", str(out), *extra],
    )


def test_page_type_classification() -> None:
    assert page_type("https://a.example") == "homepage"
    assert page_type("https://a.example/") == "homepage"
    assert page_type("https://a.example/docs/report.PDF") == "pdf"
    assert page_type("https://a.example/about/team") == "other"
    assert page_type(None) == "unknown"


def test_length_buckets() -> None:
    assert [length_bucket(v) for v in (0, 99, 100, 299, 300, 999, 1000, None)] == [
        "<100",
        "<100",
        "100-300",
        "100-300",
        "300-1000",
        "300-1000",
        ">=1000",
        "missing",
    ]


def test_same_seed_same_sample(engine) -> None:
    rid = add_run(engine)
    ent = add_entity(engine, "alpha")
    for i in range(30):
        add(engine, rid, ent, f"c{i}", "silent", ())
    first = sample_current_ids(engine, 5, 7)
    assert first == sample_current_ids(engine, 5, 7)
    assert len(first) == 5
    assert any(sample_current_ids(engine, 5, s) != first for s in range(1, 6))
    assert len(sample_current_ids(engine, 100, 7)) == 30


def test_only_current_assessments_sampled(engine) -> None:
    rid = add_run(engine)
    ent = add_entity(engine, "alpha")
    add(engine, rid, ent, "c", "silent", ())
    latest = add(engine, rid, ent, "c", "silent", ())
    assert sample_current_ids(engine, 10, 1) == [latest]


def test_bucket_counts_on_fixture(engine) -> None:
    rid = add_run(engine)
    ent = add_entity(engine, "alpha")
    home = add_chunk(engine, "https://alpha.example/", 50)
    pdf = add_chunk(engine, "https://alpha.example/a.pdf", 500)
    deep = add_chunk(engine, "https://alpha.example/x/y", 1500)
    mid = add_chunk(engine, "https://alpha.example/z", 200)
    add(engine, rid, ent, "c1", "present", (home,))
    add(engine, rid, ent, "c2", "present", (pdf, deep))
    add(engine, rid, ent, "c3", "present", (mid,))
    add(engine, rid, ent, "c4", "silent", ())
    report = build_report(load_sample(engine, sample_current_ids(engine, 10, 0)), n=10, seed=0)
    assert report["sampled"] == 4
    assert report["silent"] == 1
    assert report["non_silent"] == 3
    assert report["chunk_length_buckets"] == {
        "<100": 1,
        "100-300": 1,
        "300-1000": 1,
        ">=1000": 1,
        "missing": 0,
    }
    assert report["page_types"] == {"homepage": 1, "pdf": 1, "other": 2, "unknown": 0}
    assert report["only_one_short_chunk"] == 2
    assert report["only_one_short_chunk_share"] == 0.5


def test_cli_report_without_text_unless_frames(engine, tmp_path) -> None:
    rid = add_run(engine)
    ent = add_entity(engine, "alpha")
    chunk = add_chunk(engine, "https://alpha.example/about", 120)
    add(engine, rid, ent, "c1", "present", (chunk,))
    out = tmp_path / "report.json"
    result = audit(out, "--sample", "5", "--seed", "3")
    assert result.exit_code == 0, result.output
    text = out.read_text()
    assert "x" * 120 not in text
    assert "alpha.example" not in text
    report = json.loads(text)
    assert report["assessments"][0]["evidence"][0]["chunk_length"] == 120
    assert not (tmp_path / "frames.jsonl").exists()

    frames_path = tmp_path / "frames.jsonl"
    result = audit(out, "--sample", "5", "--seed", "3", "--frames", str(frames_path))
    assert result.exit_code == 0, result.output
    lines = [json.loads(line) for line in frames_path.read_text().splitlines()]
    assert lines == [
        {
            "assessment_id": report["assessments"][0]["assessment_id"],
            "criterion_id": "c1",
            "chunk_text": "x" * 120,
            "url": "https://alpha.example/about",
        }
    ]


def test_cli_empty_db_zero_report(engine, tmp_path) -> None:
    out = tmp_path / "report.json"
    result = audit(out, "--sample", "10", "--seed", "1")
    assert result.exit_code == 0, result.output
    report = json.loads(out.read_text())
    assert report["sampled"] == 0
    assert report["evidence_total"] == 0
    assert report["only_one_short_chunk_share"] == 0.0
    assert report["assessments"] == []


EXISTING_KEYS = {
    "sample_requested",
    "seed",
    "sampled",
    "silent",
    "non_silent",
    "evidence_total",
    "chunk_length_buckets",
    "page_types",
    "only_one_short_chunk",
    "only_one_short_chunk_share",
    "assessments",
}


def test_retrieved_counts_added_existing_unchanged(engine) -> None:
    """EQ-03: retrieved counts per silent/non-silent; existing keys unchanged on the fixture."""
    from core.assessment_store import AssessmentRetrievalRow

    rid = add_run(engine)
    ent = add_entity(engine, "alpha")
    home = add_chunk(engine, "https://alpha.example/", 50)
    pdf = add_chunk(engine, "https://alpha.example/a.pdf", 500)
    deep = add_chunk(engine, "https://alpha.example/x/y", 1500)
    quoted = add(engine, rid, ent, "c1", "present", (home,))
    silent = add(engine, rid, ent, "c2", "silent", ())
    before = build_report(load_sample(engine, sample_current_ids(engine, 10, 0)), n=10, seed=0)
    assert before["retrieved"]["total"] == 0
    with Session(engine) as session, session.begin():
        for aid, chunk_ids in ((quoted, (home, deep)), (silent, (pdf, deep, 999999))):
            for rank, cid in enumerate(chunk_ids):
                session.add(AssessmentRetrievalRow(assessment_id=aid, chunk_id=cid, rank=rank))
    after = build_report(load_sample(engine, sample_current_ids(engine, 10, 0)), n=10, seed=0)
    assert {k: after[k] for k in EXISTING_KEYS} == {k: before[k] for k in EXISTING_KEYS}
    assert after["retrieved"] == {
        "total": 5,
        "assessments_with_retrieval": 2,
        "silent": {
            "total": 3,
            "chunk_length_buckets": {
                "<100": 0,
                "100-300": 0,
                "300-1000": 1,
                ">=1000": 1,
                "missing": 1,
            },
            "page_types": {"homepage": 0, "pdf": 1, "other": 1, "unknown": 1},
        },
        "non_silent": {
            "total": 2,
            "chunk_length_buckets": {
                "<100": 1,
                "100-300": 0,
                "300-1000": 0,
                ">=1000": 1,
                "missing": 0,
            },
            "page_types": {"homepage": 1, "pdf": 0, "other": 1, "unknown": 0},
        },
    }


def test_report_counts_evidence_per_source_tier(engine) -> None:
    rid = add_run(engine)
    ent = add_entity(engine, "alpha")
    own = add_chunk(engine, "https://alpha.example/services/x", 50, "web")
    other = add_chunk(engine, "https://alpha.example/y", 50)
    record_assessment(
        engine,
        entity_id=ent,
        criterion_id="c1",
        extraction=Extraction(
            status="present",
            quotes=(
                Quote(own, "q", True, "exact", (0, 1)),
                Quote(other, "q", True, "exact", (0, 1)),
            ),
            rationale="x",
            checks_passed=True,
            failures=(),
        ),
        route=Route("accept", None, "r"),
        rubric_version=VERSION,
        extractor_model="e",
        verifier_model="v",
        run_id=rid,
        evidence_sources={own: ("marketing_page", "dedicated")},
    )
    report = build_report(load_sample(engine, sample_current_ids(engine, 10, 0)), n=10, seed=0)
    assert report["source_tiers"] == {
        "registry": 0,
        "formal_document": 0,
        "marketing_page": 1,
        "third_party": 0,
        "expert_note": 0,
        "unset": 1,
    }
    assert report["page_kinds"] == {
        "dedicated": 1,
        "about": 0,
        "homepage": 0,
        "navigation": 0,
        "news": 0,
        "unset": 1,
    }
