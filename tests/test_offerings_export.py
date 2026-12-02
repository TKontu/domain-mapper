"""Tests for FE-09 ``landscape offerings-export``; SQLite under a temp dir, CLI via CliRunner."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.brief_store import BriefInput, OfferingInput, record_entity_brief
from core.chunk_store import ChunkRow
from core.entity_store import Entity
from core.runs import Run, create_all
from core.snapshot_store import SnapshotRow

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")
FETCHED = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)
EARLY = datetime(2026, 2, 1, tzinfo=UTC)
LATE = datetime(2026, 2, 2, tzinfo=UTC)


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


def add_entity(engine: Engine, name: str, scope_id: str = "example") -> int:
    with Session(engine) as session, session.begin():
        entity = Entity(
            scope_id=scope_id, name=name, primary_domain=f"{name}.example", status="in_scope"
        )
        session.add(entity)
        session.flush()
        return entity.id


def add_chunk(engine: Engine, entity_id: int, url: str, *, snapshot: bool = True) -> int:
    with Session(engine) as session, session.begin():
        snapshot_id = 9999
        if snapshot:
            row = SnapshotRow(
                entity_id=entity_id,
                url=url,
                final_url=url,
                content_type="text/html",
                sha256="a" * 64,
                fetched_at=FETCHED,
                source_kind="web",
            )
            session.add(row)
            session.flush()
            snapshot_id = row.id
        chunk = ChunkRow(
            snapshot_id=snapshot_id,
            seq=0,
            text="text",
            heading_path=[],
            char_start=0,
            char_end=4,
        )
        session.add(chunk)
        session.flush()
        return chunk.id


def quote(chunk_id: int, text: str = "we translate") -> dict[str, object]:
    return {
        "chunk_id": chunk_id,
        "quote": text,
        "method": "exact",
        "markers": ["own_resources"],
        "source_tier": "marketing_page",
        "page_kind": "dedicated",
    }


def item(
    offering_id: str = "certified_translation",
    relation: str = "self_delivered",
    quotes: list[dict[str, object]] | None = None,
    verifier_json: str = "[]",
) -> OfferingInput:
    return OfferingInput(
        offering_id=offering_id,
        label=f"label {offering_id}",
        relation=relation,
        confidence="medium",
        markers_json=json.dumps(quotes or []),
        verifier_json=verifier_json,
    )


def add_brief(
    engine: Engine, entity_id: int, items: list[OfferingInput], created_at: datetime = EARLY
) -> int:
    with Session(engine) as session, session.begin():
        run = Run(stage="understand")
        session.add(run)
        session.flush()
        run_id = run.id
    brief = BriefInput(
        entity_id=entity_id,
        digest_sha256="a" * 64,
        summary="s",
        roles_json="[]",
        customers=None,
        site_kind=None,
        coverage_json="{}",
        path="long",
        model="m1",
        prompt_version="p1",
        run_id=run_id,
        created_at=created_at,
    )
    with Session(engine) as session:
        return record_entity_brief(session, brief, items)


def export(out: Path, scope: str = EXAMPLE_SCOPE):
    return CliRunner().invoke(cli.app, ["offerings-export", "--scope", scope, "--out", str(out)])


def lines_of(out: Path) -> list[dict]:
    result = export(out)
    assert result.exit_code == 0, result.output
    return [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]


def test_full_line_and_entity_without_brief(engine, tmp_path) -> None:
    a = add_entity(engine, "alpha")
    b = add_entity(engine, "beta")
    other = add_entity(engine, "other", scope_id="elsewhere")
    chunk = add_chunk(engine, a, "https://alpha.example/s")
    brief_id = add_brief(engine, a, [item(quotes=[quote(chunk)])])
    add_brief(engine, other, [item()])
    out = tmp_path / "o.jsonl"
    result = export(out)
    assert result.exit_code == 0, result.output
    assert result.stdout == f"exported 2 entities to {out} (1 with a brief, 1 without)\n"
    assert [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()] == [
        {
            "entity_id": a,
            "brief_id": brief_id,
            "created_at": EARLY.isoformat(),
            "model": "m1",
            "prompt_version": "p1",
            "offerings": [
                {
                    "offering_id": "certified_translation",
                    "label": "label certified_translation",
                    "relation": "self_delivered",
                    "confidence": "medium",
                    "verified": False,
                    "evidence": [
                        {
                            "chunk_id": chunk,
                            "quote": "we translate",
                            "method": "exact",
                            "source_tier": "marketing_page",
                            "url": "https://alpha.example/s",
                            "fetched_at": FETCHED.isoformat(),
                        }
                    ],
                }
            ],
        },
        {
            "entity_id": b,
            "brief_id": None,
            "created_at": None,
            "model": None,
            "prompt_version": None,
            "offerings": [],
        },
    ]
    assert not Path(f"{out}.tmp").exists()


def test_latest_brief_only_and_stored_order(engine, tmp_path) -> None:
    a = add_entity(engine, "alpha")
    latest = add_brief(engine, a, [item("z", "resold"), item("a", "unclear")], LATE)
    add_brief(engine, a, [item("old")], EARLY)  # higher id, older created_at
    (line,) = lines_of(tmp_path / "o.jsonl")
    assert line["brief_id"] == latest
    assert [o["offering_id"] for o in line["offerings"]] == ["z", "a"]


def test_missing_chunk_and_missing_snapshot_give_null_source(engine, tmp_path) -> None:
    a = add_entity(engine, "alpha")
    orphan = add_chunk(engine, a, "unused", snapshot=False)
    add_brief(engine, a, [item(quotes=[quote(777, "gone"), quote(orphan, "orphan")])])
    (line,) = lines_of(tmp_path / "o.jsonl")
    evidence = line["offerings"][0]["evidence"]
    assert [(e["quote"], e["url"], e["fetched_at"]) for e in evidence] == [
        ("gone", None, None),
        ("orphan", None, None),
    ]


@pytest.mark.parametrize(
    ("verifier_json", "verified"),
    [('[{"verdict": "own"}]', True), ("[]", False), ("{}", False), ('{"a": 1}', False)],
)
def test_verified_only_for_non_empty_list(engine, tmp_path, verifier_json, verified) -> None:
    a = add_entity(engine, "alpha")
    add_brief(engine, a, [item(verifier_json=verifier_json)])
    (line,) = lines_of(tmp_path / "o.jsonl")
    assert line["offerings"][0]["verified"] is verified


def test_batches_use_one_brief_and_one_source_query_each(engine, tmp_path, monkeypatch) -> None:
    ids = [add_entity(engine, f"e{i}") for i in range(5)]
    for entity_id in ids:
        chunk = add_chunk(engine, entity_id, f"https://e.example/{entity_id}")
        add_brief(engine, entity_id, [item(quotes=[quote(chunk)])])
    statements: list[str] = []
    real_open = cli._open_engine

    def open_engine(settings):
        opened = real_open(settings)
        event.listen(
            opened, "before_cursor_execute", lambda c, cur, stmt, *args: statements.append(stmt)
        )
        return opened

    monkeypatch.setattr(cli, "_open_engine", open_engine)
    monkeypatch.setattr(cli, "OFFERINGS_EXPORT_BATCH", 2)
    lines = lines_of(tmp_path / "o.jsonl")
    assert [line["entity_id"] for line in lines] == ids
    assert [line["offerings"][0]["evidence"][0]["url"] for line in lines] == [
        f"https://e.example/{i}" for i in ids
    ]
    assert len([s for s in statements if "row_number()" in s]) == 3
    assert len([s for s in statements if "FROM chunk" in s]) == 3


def test_empty_scope_writes_empty_file(engine, tmp_path) -> None:
    assert lines_of(tmp_path / "o.jsonl") == []


def test_setup_errors_exit_2_and_keep_existing_output(engine, tmp_path) -> None:
    out = tmp_path / "o.jsonl"
    out.write_text("old", encoding="utf-8")
    bad = tmp_path / "bad"
    bad.mkdir()
    for scope in (str(tmp_path / "none"), str(bad)):
        result = export(out, scope)
        assert result.exit_code == 2
        assert result.stderr.startswith("error: ")
    assert out.read_text(encoding="utf-8") == "old"


def test_unwritable_directory_exits_2(engine, tmp_path) -> None:
    out = tmp_path / "missing" / "o.jsonl"
    result = export(out)
    assert result.exit_code == 2
    assert "cannot write" in result.stderr
    assert not out.exists()


def test_database_error_exits_2_and_keeps_existing_output(engine, tmp_path, monkeypatch) -> None:
    add_entity(engine, "alpha")
    out = tmp_path / "o.jsonl"
    out.write_text("old", encoding="utf-8")

    def broken(*args, **kwargs):
        raise OperationalError("select", {}, Exception("boom"))

    monkeypatch.setattr(cli, "current_briefs", broken)
    result = export(out)
    assert result.exit_code == 2
    assert "error: database unavailable" in result.stderr
    assert out.read_text(encoding="utf-8") == "old"
    assert not Path(f"{out}.tmp").exists()
