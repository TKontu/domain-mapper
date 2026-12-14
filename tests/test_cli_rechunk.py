"""Tests for ``landscape rechunk`` (EQ-06); SQLite + tmp FilesystemBlobStore, offline."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

import core.attribute_store  # noqa: F401 - registers attribute_value for create_all
from adapters.blob_store import FilesystemBlobStore
from adapters.html_parser import HtmlParser
from app import cli
from core.assessment_store import AssessmentRetrievalRow
from core.brief_store import EntityBriefRow, OfferingRow
from core.chunk_store import ChunkRow
from core.entity_store import Entity
from core.parse_chunk import parse_and_chunk
from core.presence_store import MarketPresenceRow
from core.runs import Run, create_all
from core.snapshot_store import SnapshotRow

SCOPE = Path(__file__).resolve().parents[1] / "scopes" / "_example"
HTML = (
    b"<html><body><h1>Widgets</h1><p>"
    + b"We make industrial widgets for every need. " * 40
    + b"</p><h2>Service</h2><p>"
    + b"Field service teams across the region keep machines running. " * 40
    + b"</p></body></html>"
)


@pytest.fixture
def env(tmp_path, monkeypatch) -> dict[str, Any]:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)  # no stray .env
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    raw = tmp_path / "raw"
    monkeypatch.setenv("RAW_STORE_DIR", str(raw))
    engine = create_engine(url)
    create_all(engine)
    try:
        yield {"engine": engine, "store": FilesystemBlobStore(raw)}
    finally:
        engine.dispose()


def add_entity(engine: Engine, entity_id: int) -> None:
    with Session(engine) as session, session.begin():
        session.add(
            Entity(
                id=entity_id,
                scope_id="example",
                name=f"E{entity_id}",
                primary_domain=f"e{entity_id}.test",
                status="unscreened",
            )
        )


def add_snapshot(
    engine: Engine, entity_id: int, body: bytes, store: FilesystemBlobStore | None, path: str
) -> int:
    if store is not None:
        store.put(body)
    url = f"https://e{entity_id}.test{path}"
    row = SnapshotRow(
        entity_id=entity_id,
        url=url,
        final_url=url,
        content_type="text/html",
        sha256=hashlib.sha256(body).hexdigest(),
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        source_kind="web",
    )
    with Session(engine) as session, session.begin():
        session.add(row)
        session.flush()
        sid = row.id
        for seq in range(3):  # an "older chunker": three fake chunks
            session.add(
                ChunkRow(
                    snapshot_id=sid,
                    seq=seq,
                    text=f"old chunk {seq}",
                    lang=None,
                    page=None,
                    heading_path=[],
                    char_start=0,
                    char_end=11,
                )
            )
    return sid


def chunk_texts(engine: Engine, snapshot_id: int) -> list[str]:
    with Session(engine) as session:
        return list(
            session.scalars(
                sa.select(ChunkRow.text)
                .where(ChunkRow.snapshot_id == snapshot_id)
                .order_by(ChunkRow.seq)
            )
        )


def run(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["rechunk", "--scope", str(SCOPE), *args])


def expected(path: str, entity_id: int = 1) -> list[str]:
    url = f"https://e{entity_id}.test{path}"
    chunks = parse_and_chunk(HTML, content_type="text/html", url=url, parser=HtmlParser())
    return [c.text for c in chunks]


def test_rechunk_replaces_old_chunks_and_is_idempotent(env) -> None:
    engine, store = env["engine"], env["store"]
    add_entity(engine, 1)
    sid = add_snapshot(engine, 1, HTML, store, "/")
    want = expected("/")
    assert want and want != chunk_texts(engine, sid)

    first = run("--entity", "1")
    assert first.exit_code == 0, first.output
    assert chunk_texts(engine, sid) == want
    line = f"entity 1 snapshots 1 chunks_before 3 chunks_after {len(want)} stripped 0"
    assert line in first.output
    assert f"total entities 1 snapshots 1 chunks_before 3 chunks_after {len(want)}" in first.output

    second = run("--entity", "1")
    assert second.exit_code == 0, second.output
    assert chunk_texts(engine, sid) == want
    assert (
        f"entity 1 snapshots 1 chunks_before {len(want)} chunks_after {len(want)} stripped 0"
        in second.output
    )


def test_rechunk_all_scope_entities_without_entity_option(env) -> None:
    engine, store = env["engine"], env["store"]
    add_entity(engine, 1)
    add_entity(engine, 2)
    add_snapshot(engine, 1, HTML, store, "/")
    add_snapshot(engine, 2, HTML, store, "/")
    result = run()
    assert result.exit_code == 0, result.output
    assert "entity 1 snapshots 1" in result.output
    assert "entity 2 snapshots 1" in result.output
    assert "total entities 2 snapshots 2 chunks_before 6" in result.output


def test_missing_blob_reported_others_processed(env) -> None:
    engine, store = env["engine"], env["store"]
    add_entity(engine, 1)
    missing = add_snapshot(engine, 1, HTML + b"<!-- gone -->", None, "/gone")
    present = add_snapshot(engine, 1, HTML, store, "/")
    result = run("--entity", "1")
    assert result.exit_code == 1, result.output
    assert f"entity 1 snapshot {missing} missing raw" in result.output
    assert chunk_texts(engine, missing) == ["old chunk 0", "old chunk 1", "old chunk 2"]
    assert chunk_texts(engine, present) == expected("/")


def test_referenced_chunks_refuse_entity(env) -> None:
    engine, store = env["engine"], env["store"]
    add_entity(engine, 1)
    add_entity(engine, 2)
    sid = add_snapshot(engine, 1, HTML, store, "/")
    other = add_snapshot(engine, 2, HTML, store, "/")
    with Session(engine) as session, session.begin():
        chunk_id = session.scalars(
            sa.select(ChunkRow.id).where(ChunkRow.snapshot_id == sid)
        ).first()
        session.add(AssessmentRetrievalRow(assessment_id=1, rank=0, chunk_id=chunk_id))
    result = run()
    assert result.exit_code == 1, result.output
    assert "entity 1 refused: 1 referenced chunks" in result.output
    assert chunk_texts(engine, sid) == ["old chunk 0", "old chunk 1", "old chunk 2"]
    assert chunk_texts(engine, other) == expected("/", 2)


def cite_in(session: Session, place: str, chunk_ids: list[int], owner: int = 1) -> None:
    """Refer to ``chunk_ids`` in one ``place`` only, of entity ``owner``."""
    if place == "market_presence":
        for country, i in zip(("SE", "FI", "NO", "DK"), chunk_ids, strict=True):
            session.add(
                MarketPresenceRow(
                    entity_id=owner, country=country, presence_type="offers_in", evidence_id=i
                )
            )
        return
    text = {place: json.dumps([{"chunk_id": i, "quote": "old"} for i in chunk_ids])}
    session.add(Run(id=1, stage="understand", status="finished"))
    session.flush()
    brief = EntityBriefRow(
        entity_id=owner,
        digest_sha256="d",
        summary="s",
        roles_json=text.get("roles_json", "[]"),
        coverage_json="{}",
        path="long",
        model="m",
        prompt_version="1",
        run_id=1,
    )
    session.add(brief)
    session.flush()
    session.add(
        OfferingRow(
            entity_brief_id=brief.id,
            entity_id=owner,
            offering_id="o",
            label="l",
            relation="unclear",
            confidence="low",
            markers_json=text.get("markers_json", "[]"),
            verifier_json=text.get("verifier_json", "[]"),
        )
    )


PLACES = ["roles_json", "markers_json", "verifier_json", "market_presence"]


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("place", PLACES)
def test_chunks_cited_only_by_profile_or_presence_refuse_entity(
    env, place: str, dry_run: bool
) -> None:
    """REPARSE-723: the same places as the boilerplate removal, each chunk counted once."""
    engine, store = env["engine"], env["store"]
    add_entity(engine, 1)
    sid = add_snapshot(engine, 1, HTML, store, "/")
    with Session(engine) as session, session.begin():
        a, b, _ = session.scalars(sa.select(ChunkRow.id).order_by(ChunkRow.id))
        cite_in(session, place, [a, b, b, 999])  # 999: a chunk that is gone already
    result = run(*(["--dry-run"] if dry_run else []))
    assert result.exit_code == 1, result.output
    assert "entity 1 refused: 2 referenced chunks" in result.output
    assert "--keep-answers" in result.output
    assert chunk_texts(engine, sid) == ["old chunk 0", "old chunk 1", "old chunk 2"]


def test_profile_left_on_a_merged_entity_refuses_the_one_with_its_pages(env) -> None:
    engine, store = env["engine"], env["store"]
    add_entity(engine, 1)
    add_entity(engine, 2)
    sid = add_snapshot(engine, 1, HTML, store, "/")
    with Session(engine) as session, session.begin():
        session.get_one(Entity, 2).merged_into = 1
        cite_in(session, "roles_json", [session.scalars(sa.select(ChunkRow.id)).first()], owner=2)
    result = run("--entity", "1")
    assert "entity 1 refused: 1 referenced chunks" in result.output
    assert chunk_texts(engine, sid) == ["old chunk 0", "old chunk 1", "old chunk 2"]


def test_profile_citing_only_gone_chunks_does_not_refuse(env) -> None:
    engine, store = env["engine"], env["store"]
    add_entity(engine, 1)
    sid = add_snapshot(engine, 1, HTML, store, "/")
    with Session(engine) as session, session.begin():
        cite_in(session, "roles_json", [999])
    result = run()
    assert result.exit_code == 0, result.output
    assert chunk_texts(engine, sid) == expected("/")


def test_dry_run_writes_nothing(env) -> None:
    engine, store = env["engine"], env["store"]
    add_entity(engine, 1)
    sid = add_snapshot(engine, 1, HTML, store, "/")
    result = run("--entity", "1", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "dry-run: no writes" in result.output
    n = len(expected("/"))
    assert f"entity 1 snapshots 1 chunks_before 3 chunks_after {n} stripped 0" in result.output
    assert chunk_texts(engine, sid) == ["old chunk 0", "old chunk 1", "old chunk 2"]


def test_unknown_entity_exits_2(env) -> None:
    result = run("--entity", "42")
    assert result.exit_code == 2


def parsed_chunks(engine: Engine, snapshot_id: int) -> int | None:
    with Session(engine) as session:
        return session.scalars(
            sa.select(SnapshotRow.parsed_chunks).where(SnapshotRow.id == snapshot_id)
        ).one()


def test_rechunk_sets_parsed_chunks_both_ways(env) -> None:
    """CR-346: the count follows the current parse; a dry run and a missing blob leave it."""
    engine, store = env["engine"], env["store"]
    add_entity(engine, 1)
    full = add_snapshot(engine, 1, HTML, store, "/")
    empty = add_snapshot(engine, 1, b"<html><body></body></html>", store, "/empty")
    gone = add_snapshot(engine, 1, HTML + b"<!-- gone -->", None, "/gone")
    with Session(engine) as session, session.begin():
        session.execute(
            sa.update(SnapshotRow).where(SnapshotRow.id == full).values(parsed_chunks=0)
        )
        session.execute(
            sa.update(SnapshotRow).where(SnapshotRow.id == empty).values(parsed_chunks=3)
        )
    run("--entity", "1", "--dry-run")
    assert [parsed_chunks(engine, s) for s in (full, empty, gone)] == [0, 3, None]
    run("--entity", "1")
    want = len(expected("/"))
    assert want > 0
    assert [parsed_chunks(engine, s) for s in (full, empty, gone)] == [want, 0, None]
