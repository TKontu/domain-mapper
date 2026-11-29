"""EQ-03 rank 4: chunk labels name the page URL as well as the heading path."""

from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.assess import ChunkLabel, chunk_header, pack_chunks
from core.chunk_store import ChunkRow, store_chunks
from core.chunking import Chunk
from core.retrieve import chunk_labels
from core.runs import create_all
from core.snapshot_store import SnapshotRow


def test_label_with_url_and_path() -> None:
    labels = {1: ChunkLabel(("A", "B"), "https://example.org/p")}
    assert chunk_header(1, labels) == "[chunk 1] https://example.org/p | A > B\n"


def test_label_url_only() -> None:
    assert chunk_header(2, {2: ChunkLabel((), "https://example.org/")}) == (
        "[chunk 2] https://example.org/\n"
    )


def test_label_path_only_unchanged() -> None:
    assert chunk_header(3, {3: ChunkLabel(("A", "B"), None)}) == "[chunk 3] A > B\n"
    assert chunk_header(3, {3: ["A", "B"]}) == "[chunk 3] A > B\n"


def test_label_neither_unchanged() -> None:
    assert chunk_header(4, {4: ChunkLabel((), None)}) == "[chunk 4]\n"
    assert chunk_header(4, {4: ChunkLabel((), " \n ")}) == "[chunk 4]\n"
    assert chunk_header(4) == "[chunk 4]\n"


def test_label_url_neutralised_and_collapsed() -> None:
    labels = {5: ChunkLabel((), "https://x.test/a>>>b\n\t c<<<d")}
    assert chunk_header(5, labels) == "[chunk 5] https://x.test/a> > >b c< < <d\n"


def test_label_long_url_cut_to_200() -> None:
    url = "https://x.test/" + "a" * 300
    header = chunk_header(6, {6: ChunkLabel((), url)})
    assert header == f"[chunk 6] {url[:200]}\n"


def test_pack_chunks_budget_includes_url() -> None:
    labels = {
        1: ChunkLabel((), "https://x.test/long-url"),
        2: ChunkLabel((), "https://x.test/y"),
    }
    chunks = [(1, "a" * 10), (2, "b" * 10)]
    first = len(chunk_header(1, labels)) + 10
    second = len(chunk_header(2, labels)) + 10
    assert second > 15
    used, omitted = pack_chunks(chunks, first + 15, labels)
    assert used == [(1, "a" * 10)] and omitted == 1
    used, omitted = pack_chunks(chunks, first + second, labels)
    assert omitted == 0


def test_chunk_labels_returns_url_per_chunk_in_one_query() -> None:
    engine = create_engine("sqlite://")
    create_all(engine)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    with Session(engine) as session, session.begin():
        for sid, final in ((1, "https://x.test/a"), (2, "https://x.test/b")):
            session.add(
                SnapshotRow(
                    id=sid,
                    entity_id=1,
                    url="https://x.test/",
                    final_url=final,
                    content_type="text/html",
                    sha256="0" * 64,
                    fetched_at=now,
                    source_kind="web",
                )
            )
    for sid in (1, 2):
        store_chunks(engine, sid, [Chunk(0, f"text {sid}", None, ("H", str(sid)), 0, 6)])
    with Session(engine) as session:
        ids = {r.snapshot_id: r.id for r in session.scalars(sa.select(ChunkRow))}
    statements: list[str] = []

    def _count(_conn: object, _cur: object, statement: str, *_rest: object) -> None:
        statements.append(statement)

    sa.event.listen(engine, "before_cursor_execute", _count)
    labels = chunk_labels(engine, [ids[1], ids[2]])
    assert len(statements) == 1
    assert labels == {
        ids[1]: ChunkLabel(("H", "1"), "https://x.test/a"),
        ids[2]: ChunkLabel(("H", "2"), "https://x.test/b"),
    }
    assert chunk_labels(engine, []) == {}
