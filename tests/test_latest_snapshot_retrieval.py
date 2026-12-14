"""EQ-03 rank 2: keyword and vector legs read only the latest snapshot per page.

A page is ``snapshot.final_url``; latest is greatest ``fetched_at``, then greatest id,
per (entity_id, final_url). CR-346: a snapshot that parsed to no chunks is passed over when
another snapshot of the page has text. Offline, SQLite.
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
from core.snapshot_store import SnapshotRow, latest_snapshot_ids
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


def test_empty_refetch_does_not_hide_older_text(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    old = add_page(engine, url=A, final_url=A, day=1, texts=["widget old"])
    add_page(engine, url=A, final_url=A, day=2, texts=[])
    assert both_legs(engine) == [{old}, {old}]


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


# CR-346: which snapshot is current when some parsed to no chunks.

TEXT = "text"  # parsed to a chunk that is still stored
EMPTY = "empty"  # parsed to no chunks
STRIPPED = "stripped"  # parsed to a chunk that was deleted afterwards
NULL_TEXT = "null-text"  # count unknown, chunk stored
NULL_EMPTY = "null-empty"  # count unknown, no chunk stored
# REPARSE-723: an old chunk kept for a citation (``seq >= parsed_chunks``), not seen by readers.
KEPT = "kept"  # parsed to a chunk that was deleted afterwards, a kept chunk behind it
KEPT_EMPTY = "kept-empty"  # parsed to no chunks, a kept chunk stored
KEPT_TEXT = "kept-text"  # a present and a kept chunk


def add_kind(
    engine: Engine, kind: str, day: int, *, url: str = A, entity_id: int | None = 1
) -> int:
    texts = [] if kind in (EMPTY, NULL_EMPTY, KEPT_EMPTY) else [f"widget day {day}"]
    snap = add_page(engine, url=url, final_url=url, day=day, texts=texts, entity_id=entity_id)
    with engine.begin() as conn:
        if kind in (KEPT, KEPT_EMPTY, KEPT_TEXT):
            conn.execute(
                sa.insert(ChunkRow).values(
                    snapshot_id=snap,
                    seq=0 if kind == KEPT_EMPTY else 1,
                    text="widget kept",
                    heading_path=[],
                    char_start=0,
                    char_end=11,
                )
            )
        if kind == KEPT:
            conn.execute(
                sa.delete(ChunkRow).where(ChunkRow.snapshot_id == snap, ChunkRow.seq == 0)
            )
        if kind == STRIPPED:
            conn.execute(sa.delete(ChunkRow).where(ChunkRow.snapshot_id == snap))
        if kind in (NULL_TEXT, NULL_EMPTY):
            conn.execute(
                sa.update(SnapshotRow).where(SnapshotRow.id == snap).values(parsed_chunks=None)
            )
    return snap


def latest(engine: Engine, entity_id: int | None = None) -> list[int]:
    with engine.connect() as conn:
        return sorted(conn.scalars(latest_snapshot_ids(entity_id)))


@pytest.mark.parametrize("entity_id", [1, None])
@pytest.mark.parametrize(
    ("kinds", "current"),
    [
        ((TEXT, EMPTY), 0),
        ((TEXT, EMPTY, EMPTY), 0),
        ((TEXT, TEXT, EMPTY), 1),
        ((EMPTY, TEXT), 1),
        ((TEXT, EMPTY, TEXT), 2),
        ((EMPTY, EMPTY), 1),
        ((EMPTY,), 0),
        # Observed, then emptied by the strip: stays current, old chunks stay hidden.
        ((TEXT, STRIPPED), 1),
        ((TEXT, STRIPPED, EMPTY), 1),
        # No snapshot of the page has text: the newest, as before.
        ((STRIPPED, EMPTY), 1),
        ((NULL_EMPTY, EMPTY), 1),
        # Unknown count: as before, newest wins.
        ((NULL_TEXT, NULL_EMPTY), 1),
        ((TEXT, NULL_EMPTY), 1),
        ((NULL_TEXT, NULL_TEXT), 1),
        ((NULL_TEXT, EMPTY), 0),
        # Only a present chunk is text: a kept one changes nothing against the same page without it.
        ((KEPT, EMPTY), 1),
        ((KEPT, KEPT_EMPTY), 1),
        ((KEPT_EMPTY, EMPTY), 1),
        ((KEPT_TEXT, EMPTY), 0),
        ((TEXT, KEPT_EMPTY), 0),
        ((TEXT, KEPT), 1),
        ((TEXT, KEPT, EMPTY), 1),
    ],
)
def test_current_snapshot_of_page(
    tmp_path: Path, kinds: tuple[str, ...], current: int, entity_id: int | None
) -> None:
    engine = make_engine(tmp_path)
    ids = [add_kind(engine, k, day, entity_id=entity_id) for day, k in enumerate(kinds, start=1)]
    assert latest(engine) == [ids[current]]
    if entity_id is not None:
        assert latest(engine, entity_id) == [ids[current]]


@pytest.mark.parametrize("kinds", [(TEXT, EMPTY), (EMPTY, TEXT)])
def test_tie_on_fetched_at_prefers_text(tmp_path: Path, kinds: tuple[str, str]) -> None:
    engine = make_engine(tmp_path)
    ids = [add_kind(engine, k, 1) for k in kinds]
    assert latest(engine) == [ids[kinds.index(TEXT)]]


def test_tie_on_fetched_at_all_empty_higher_id(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    ids = [add_kind(engine, EMPTY, 1) for _ in range(2)]
    assert latest(engine) == [ids[1]]


def test_text_of_another_entity_or_page_does_not_count(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    one_old = add_kind(engine, TEXT, 1, entity_id=1)
    add_kind(engine, EMPTY, 2, entity_id=1)
    add_kind(engine, EMPTY, 1, entity_id=2)
    two_new = add_kind(engine, EMPTY, 2, entity_id=2)
    orphan = add_kind(engine, EMPTY, 3, entity_id=None)
    other_page = add_kind(engine, EMPTY, 3, url=B, entity_id=1)
    assert latest(engine) == sorted([one_old, two_new, orphan, other_page])
    assert latest(engine, 1) == sorted([one_old, other_page])
    assert latest(engine, 2) == [two_new]


def test_query_plan_probes_per_page_by_index(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    for entity_id in (None, 1):
        sql = str(
            latest_snapshot_ids(entity_id).compile(engine, compile_kwargs={"literal_binds": True})
        )
        with engine.connect() as conn:
            plan = [r[3] for r in conn.exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}")]
        probes = [d for d in plan if d.startswith(("SEARCH", "SCAN"))]
        outer, inner = probes[0], probes[1:]
        assert outer.startswith("SCAN snapshot") if entity_id is None else "SEARCH" in outer, plan
        assert inner and all(d.startswith("SEARCH") for d in inner), plan
        by_page = [d for d in inner if "ix_snapshot_page_latest" in d]
        assert all("entity_id=? AND final_url=?" in d for d in by_page), plan
        # Every inner probe is the page index, the chunk table's snapshot_id index or, for whether
        # a chunk is present, its snapshot by primary key.
        rest = [d for d in inner if d not in by_page]
        by_key = [d for d in rest if "INTEGER PRIMARY KEY (rowid=?)" in d]
        by_chunk = [d for d in rest if d not in by_key]
        assert by_page and by_chunk and all("(snapshot_id=?" in d for d in by_chunk), plan
