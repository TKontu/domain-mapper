"""EQ-03 rank 2: keyword and vector legs read only the latest snapshot per page.

A page is ``snapshot.final_url``; latest is greatest ``fetched_at``, then greatest id,
per (entity_id, final_url). Offline, SQLite.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from core.chunk_store import ChunkRow, store_chunks
from core.chunking import Chunk
from core.keyword_search import search_chunks
from core.runs import create_all
from core.snapshot_store import SnapshotRow
from core.vector_search import search_chunks_by_vector

MODEL = "m"
A = "https://example.test/a"
B = "https://example.test/b"


def make_engine(tmp_path: Path) -> Engine:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'latest.db'}")
    create_all(engine)
    return engine


def add_page(
    engine: Engine,
    *,
    url: str,
    final_url: str,
    day: int,
    texts: list[str],
    entity_id: int | None = 1,
) -> int:
    row = SnapshotRow(
        entity_id=entity_id,
        url=url,
        final_url=final_url,
        content_type="text/html",
        sha256="0" * 64,
        fetched_at=datetime(2026, 1, day, tzinfo=UTC),
        source_kind="web",
    )
    with Session(engine) as session, session.begin():
        session.add(row)
        session.flush()
        snap = row.id
    chunks = [
        Chunk(seq=i, text=t, page=None, heading_path=(), char_start=0, char_end=len(t))
        for i, t in enumerate(texts)
    ]
    store_chunks(engine, snap, chunks)
    with Session(engine) as session, session.begin():
        session.execute(
            sa.update(ChunkRow)
            .where(ChunkRow.snapshot_id == snap)
            .values(embedding=[1.0, 0.0], embedding_model=MODEL)
        )
    return snap


def both_legs(engine: Engine, entity_id: int | None = 1, batch_size: int = 500) -> list[set[int]]:
    kw = search_chunks(engine, "widget", limit=50, entity_id=entity_id, batch_size=batch_size)
    vec = search_chunks_by_vector(
        engine, [1.0, 0.0], model=MODEL, limit=50, entity_id=entity_id, batch_size=batch_size
    )
    return [{h.snapshot_id for h in kw}, {h.snapshot_id for h in vec}]


@pytest.mark.parametrize("batch_size", [1, 500])
def test_twice_crawled_page_returns_only_newer(tmp_path: Path, batch_size: int) -> None:
    engine = make_engine(tmp_path)
    add_page(engine, url=A, final_url=A, day=1, texts=["widget old", "widget old two"])
    new = add_page(engine, url=A, final_url=A, day=2, texts=["widget new"])
    assert both_legs(engine, batch_size=batch_size) == [{new}, {new}]


def test_redirect_to_same_final_url_is_same_page(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    add_page(engine, url=B, final_url=B, day=1, texts=["widget direct"])
    new = add_page(engine, url=A, final_url=B, day=2, texts=["widget redirected"])
    assert both_legs(engine) == [{new}, {new}]


def test_different_final_urls_both_kept(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    a = add_page(engine, url=A, final_url=A, day=1, texts=["widget a"])
    b = add_page(engine, url=B, final_url=B, day=2, texts=["widget b"])
    assert both_legs(engine) == [{a, b}, {a, b}]


def test_equal_fetched_at_higher_id_wins(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    low = add_page(engine, url=A, final_url=A, day=1, texts=["widget low"])
    high = add_page(engine, url=A, final_url=A, day=1, texts=["widget high"])
    assert low < high
    assert both_legs(engine) == [{high}, {high}]


def test_latest_without_chunks_hides_older(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    add_page(engine, url=A, final_url=A, day=1, texts=["widget old"])
    add_page(engine, url=A, final_url=A, day=2, texts=[])
    assert both_legs(engine) == [set(), set()]


def test_entity_filter_and_groups_per_entity(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    own = add_page(engine, url=A, final_url=A, day=1, texts=["widget own"])
    # Same page, newer, but another entity: does not hide entity 1's snapshot.
    other = add_page(engine, url=A, final_url=A, day=2, texts=["widget other"], entity_id=2)
    orphan = add_page(engine, url=A, final_url=A, day=3, texts=["widget none"], entity_id=None)
    assert both_legs(engine, entity_id=1) == [{own}, {own}]
    assert both_legs(engine, entity_id=2) == [{other}, {other}]
    assert both_legs(engine, entity_id=None) == [{own, other, orphan}, {own, other, orphan}]


def test_null_entity_group_keeps_latest(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    add_page(engine, url=A, final_url=A, day=1, texts=["widget old"], entity_id=None)
    new = add_page(engine, url=A, final_url=A, day=2, texts=["widget new"], entity_id=None)
    assert both_legs(engine, entity_id=None) == [{new}, {new}]


def test_bm25_idf_over_filtered_corpus(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    # Old copy would add a second "widget" doc and change N/df; only the new one counts.
    add_page(engine, url=A, final_url=A, day=1, texts=["widget", "other words"])
    add_page(engine, url=A, final_url=A, day=2, texts=["widget", "filler text"])
    only = create_engine(f"sqlite+pysqlite:///{tmp_path / 'only.db'}")
    create_all(only)
    add_page(only, url=A, final_url=A, day=2, texts=["widget", "filler text"])
    got = search_chunks(engine, "widget", entity_id=1)
    want = search_chunks(only, "widget", entity_id=1)
    assert [h.score for h in got] == pytest.approx([h.score for h in want])
