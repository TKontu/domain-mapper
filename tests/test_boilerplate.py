"""Tests for the per-entity cross-page boilerplate strip (EQ-02 rank 5). Offline, in-memory SQLite."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import core.attribute_store  # noqa: F401 - registers attribute_value for create_all
from core.assessment_store import AssessmentRetrievalRow, EvidenceRow
from core.boilerplate import strip_entity_boilerplate
from core.chunk_store import ChunkRow
from core.runs import create_all
from core.snapshot_store import SnapshotRow

FOOTER = "Home  About\nContact"


@pytest.fixture
def engine() -> Engine:
    eng = create_engine(
        "sqlite+pysqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    create_all(eng)
    return eng


def add_page(
    engine: Engine,
    entity_id: int,
    url: str,
    texts: list[str],
    headings: list[list[str]] | None = None,
) -> list[int]:
    """Store one snapshot of ``url`` with one chunk per text; return the chunk ids."""
    with Session(engine) as session, session.begin():
        snap = SnapshotRow(
            entity_id=entity_id,
            url=url,
            final_url=url,
            content_type="text/html",
            sha256="0" * 64,
            fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
            source_kind="web",
        )
        session.add(snap)
        session.flush()
        rows = [
            ChunkRow(
                snapshot_id=snap.id,
                seq=i,
                text=t,
                heading_path=headings[i] if headings else [],
                char_start=0,
                char_end=len(t),
            )
            for i, t in enumerate(texts)
        ]
        session.add_all(rows)
        session.flush()
        return [r.id for r in rows]


def texts(engine: Engine) -> list[tuple[int, str]]:
    with Session(engine) as session:
        return [(r.id, r.text) for r in session.scalars(sa.select(ChunkRow).order_by(ChunkRow.id))]


def pages(engine: Engine, entity_id: int, n: int, footer: str = FOOTER) -> list[list[int]]:
    return [
        add_page(engine, entity_id, f"https://e{entity_id}.test/p{i}", [f"body {i}", footer])
        for i in range(n)
    ]


def test_shared_footer_kept_once_distinct_untouched(engine: Engine) -> None:
    ids = pages(engine, 1, 3)
    ids.append(add_page(engine, 1, "https://e1.test/p3", ["body 3", "home about  CONTACT"]))
    assert strip_entity_boilerplate(engine, 1) == 3
    left = texts(engine)
    assert [t for _, t in left if t.startswith("body")] == [f"body {i}" for i in range(4)]
    assert [i for i, t in left if not t.startswith("body")] == [ids[0][1]]


def test_chunk_on_one_of_four_pages_stays(engine: Engine) -> None:
    for i in range(4):
        add_page(engine, 1, f"https://e1.test/p{i}", [f"body {i}"] + (["rare"] if i == 0 else []))
    assert strip_entity_boilerplate(engine, 1) == 0
    assert len(texts(engine)) == 5


def test_two_pages_strip_nothing(engine: Engine) -> None:
    pages(engine, 1, 2)
    assert strip_entity_boilerplate(engine, 1) == 0
    assert len(texts(engine)) == 4


def test_other_entity_unaffected(engine: Engine) -> None:
    pages(engine, 1, 4)
    other = add_page(engine, 2, "https://e2.test/", [FOOTER])
    assert strip_entity_boilerplate(engine, 1) == 3
    assert other[0] in {i for i, _ in texts(engine)}


def test_referenced_duplicates_are_kept(engine: Engine) -> None:
    ids = pages(engine, 1, 4)
    with Session(engine) as session, session.begin():
        session.add(EvidenceRow(chunk_id=ids[1][1], quote="q", grounded=True))
        session.add(AssessmentRetrievalRow(assessment_id=1, rank=0, chunk_id=ids[2][1]))
    assert strip_entity_boilerplate(engine, 1) == 1
    left = {i for i, _ in texts(engine)}
    assert {ids[0][1], ids[1][1], ids[2][1]} <= left
    assert ids[3][1] not in left


def test_only_latest_snapshot_per_url_counts(engine: Engine) -> None:
    for _ in range(3):
        add_page(engine, 1, "https://e1.test/same", ["x", FOOTER])
    assert strip_entity_boilerplate(engine, 1) == 0


def add_bare_page(engine: Engine, entity_id: int, url: str, content_type: str) -> None:
    """Store one snapshot of ``url`` with no chunks."""
    with Session(engine) as session, session.begin():
        session.add(
            SnapshotRow(
                entity_id=entity_id,
                url=url,
                final_url=url,
                content_type=content_type,
                sha256="0" * 64,
                fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
                source_kind="web",
            )
        )


def test_fully_stripped_page_still_counts_on_later_pass(engine: Engine) -> None:
    # Four pages; page 3 is only the footer, so the first pass empties it.
    pages(engine, 1, 3)
    add_page(engine, 1, "https://e1.test/p3", [FOOTER])
    # Footer on 4 of 5 pages meets min_share 0.8; "banner" (1 of 5) stays.
    add_page(engine, 1, "https://e1.test/p4", ["banner"])
    assert strip_entity_boilerplate(engine, 1, min_share=0.8) == 3
    assert [t for _, t in texts(engine)].count(FOOTER) == 1
    # Page 3 now has no chunks; it must still count, so the total stays 5.
    add_page(engine, 1, "https://e1.test/p5", ["body 5", "banner"])
    add_page(engine, 1, "https://e1.test/p6", ["body 6", "banner"])
    # banner on p4, p5, p6 = 3 of 7 pages (< 0.5); with p3 dropped it would be 3 of 6 (>= 0.5).
    assert strip_entity_boilerplate(engine, 1) == 0


def test_non_html_snapshots_without_chunks_not_counted(engine: Engine) -> None:
    pages(engine, 1, 3)
    for i in range(4):
        add_bare_page(engine, 1, f"https://e1.test/doc{i}.bin", "application/octet-stream")
    # Denominator stays 3 pages, so the footer (3 of 3) is still stripped.
    assert strip_entity_boilerplate(engine, 1) == 2


def test_same_text_under_different_heading_paths_not_stripped(engine: Engine) -> None:
    for i in range(4):
        add_page(
            engine, 1, f"https://e1.test/p{i}", [f"body {i}", "Read more"], [[], [f"Product {i}"]]
        )
    assert strip_entity_boilerplate(engine, 1) == 0
    assert len(texts(engine)) == 8


def test_long_text_is_stripped_under_the_title_of_each_page(engine: Engine) -> None:
    """A menu or notice below the page's own heading is still the same text (TEXT-721)."""
    notice = " ".join(f"word{n}" for n in range(20))
    for i in range(4):
        path = [f"Product {i}"]
        add_page(engine, 1, f"https://e1.test/p{i}", [f"body {i}", notice], [path, path])
    assert strip_entity_boilerplate(engine, 1) == 3
    assert sum(text == notice for _, text in texts(engine)) == 1


def test_same_text_under_normalised_same_heading_path_stripped(engine: Engine) -> None:
    paths = [["Footer"], ["  footer ", ""], ["FOOTER"], ["", "Footer"]]
    for i, path in enumerate(paths):
        add_page(engine, 1, f"https://e1.test/p{i}", [f"body {i}", FOOTER], [[], path])
    assert strip_entity_boilerplate(engine, 1) == 3


def test_heading_and_text_parts_do_not_collide(engine: Engine) -> None:
    add_page(engine, 1, "https://e1.test/p0", ["a b"], [["x"]])
    add_page(engine, 1, "https://e1.test/p1", ["b"], [["x a"]])
    add_page(engine, 1, "https://e1.test/p2", ["x a b"], [[]])
    assert strip_entity_boilerplate(engine, 1, min_share=0.6) == 0


# --- EQ-04: path-prefix section fingerprints -------------------------------------------------


def test_path_prefix() -> None:
    from core.boilerplate import path_prefix

    assert path_prefix("https://x.test/news/2026/a") == "/news"
    assert path_prefix("https://x.test/news/2026/a", depth=2) == "/news/2026"
    assert path_prefix("https://x.test/") == "/"
    assert path_prefix("https://x.test") == "/"


def test_section_repeat_stripped_within_group_only(engine: Engine) -> None:
    # 10 pages: 4 under /news share a sidebar (40% < 50% entity-wide), 6 elsewhere.
    news = [
        add_page(engine, 1, f"https://e1.test/news/{i}", [f"story {i}", "Section sidebar"])
        for i in range(4)
    ]
    other = [add_page(engine, 1, f"https://e1.test/p{i}", [f"page {i}"]) for i in range(6)]
    removed = strip_entity_boilerplate(engine, 1)
    assert removed == 3
    remaining = dict(texts(engine))
    assert news[0][1] in remaining  # first copy in the group kept
    assert all(ids[1] not in remaining for ids in news[1:])
    assert all(ids[0] in remaining for ids in news)  # unique sections stay
    assert all(ids[0] in remaining for ids in other)


def test_section_below_min_pages_untouched(engine: Engine) -> None:
    for i in range(2):
        add_page(engine, 1, f"https://e1.test/news/{i}", [f"story {i}", "Section sidebar"])
    for i in range(6):
        add_page(engine, 1, f"https://e1.test/p{i}", [f"page {i}"])
    assert strip_entity_boilerplate(engine, 1) == 0


def test_section_repeat_below_floor_untouched(engine: Engine) -> None:
    # In a group of 4, a block on 2 pages meets 50% but not the absolute floor of 3.
    for i in range(4):
        extra = ["Pair block"] if i < 2 else []
        add_page(engine, 1, f"https://e1.test/news/{i}", [f"story {i}", *extra])
    for i in range(6):
        add_page(engine, 1, f"https://e1.test/p{i}", [f"page {i}"])
    assert strip_entity_boilerplate(engine, 1) == 0


def test_section_repeat_not_applied_across_groups(engine: Engine) -> None:
    # The same text, repeated in /news, appears once under /docs and must stay there.
    for i in range(4):
        add_page(engine, 1, f"https://e1.test/news/{i}", [f"story {i}", "Shared text"])
    docs = add_page(engine, 1, "https://e1.test/docs/a", ["doc", "Shared text"])
    for i in range(6):  # 5 of 11 pages: below the entity-wide 50%
        add_page(engine, 1, f"https://e1.test/p{i}", [f"page {i}"])
    assert strip_entity_boilerplate(engine, 1) == 3
    assert docs[1] in dict(texts(engine))


def add_chunk(engine: Engine, snapshot_id: int, text: str) -> int:
    """Append one chunk to an existing snapshot; return its id."""
    with Session(engine) as session, session.begin():
        seq = session.scalar(sa.select(sa.func.count()).where(ChunkRow.snapshot_id == snapshot_id))
        row = ChunkRow(
            snapshot_id=snapshot_id,
            seq=int(seq or 0),
            text=text,
            heading_path=[],
            char_start=0,
            char_end=1,
        )
        session.add(row)
        session.flush()
        return row.id


def snapshot_of(engine: Engine, chunk_id: int) -> int:
    with Session(engine) as session:
        return session.get_one(ChunkRow, chunk_id).snapshot_id


def test_repeat_on_one_page_counts_once_and_lowest_id_kept_across_snapshots(
    engine: Engine,
) -> None:
    # Five pages; the footer's lowest chunk id lives on the highest snapshot id.
    snaps = [
        snapshot_of(engine, add_page(engine, 1, f"https://e1.test/p{i}", [f"b{i}"])[0])
        for i in range(5)
    ]
    low = add_chunk(engine, snaps[4], FOOTER)
    for s in snaps[:3]:
        add_chunk(engine, s, FOOTER)
    # "menu" repeats three times on one page only: one page of five, below the 0.5 share.
    menu = [add_chunk(engine, snaps[0], "menu") for _ in range(3)]
    assert strip_entity_boilerplate(engine, 1) == 3
    left = {i for i, t in texts(engine)}
    assert low in left
    assert set(menu) <= left
    assert sum(1 for _, t in texts(engine) if t == FOOTER) == 1


def test_doomed_chunks_deleted_in_streamed_batches(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EQ-04 round 407/A1: pass 2 flushes every DELETE_BATCH_SIZE ids while it streams."""
    import core.boilerplate as bp

    ids = pages(engine, 1, 7)
    with Session(engine) as session, session.begin():
        session.add(EvidenceRow(chunk_id=ids[3][1], quote="q", grounded=True))
    monkeypatch.setattr(bp, "DELETE_BATCH_SIZE", 2)
    monkeypatch.setattr(bp, "STREAM_BATCH_SIZE", 1)
    streamed = [0]
    calls: list[tuple[list[int], int]] = []
    real_stream, real_delete = bp._stream, bp._delete

    def counting_stream(session: Session, page_ids: list[int]) -> Iterator[tuple[int, int, bytes]]:
        for row in real_stream(session, page_ids):
            streamed[0] += 1
            yield row

    def recording_delete(session: Session, entity_id: int, batch: list[int]) -> int:
        calls.append((list(batch), streamed[0]))
        return real_delete(session, entity_id, batch)

    monkeypatch.setattr(bp, "_stream", counting_stream)
    monkeypatch.setattr(bp, "_delete", recording_delete)
    assert strip_entity_boilerplate(engine, 1) == 5
    candidates = [p[1] for p in ids[1:]]
    assert [i for batch, _ in calls for i in batch] == candidates
    assert all(len(batch) <= 2 for batch, _ in calls)
    assert calls[0][1] < 2 * 14  # first flush happens before pass 2 has streamed every row
    left = {i for i, _ in texts(engine)}
    assert {ids[0][1], ids[3][1]} <= left
    assert not left & (set(candidates) - {ids[3][1]})


def test_documents_neither_dilute_the_page_share_nor_lose_chunks(engine: Engine) -> None:  # SO-01
    pages(engine, 1, 4)
    for i in range(6):
        ids = add_page(engine, 1, f"https://e1.test/d{i}.pdf", [f"document {i}", "repeated"])
        with Session(engine) as session, session.begin():
            snapshot = session.get(SnapshotRow, snapshot_of(engine, ids[0]))
            assert snapshot is not None
            snapshot.content_type = "application/pdf"
    assert strip_entity_boilerplate(engine, 1) == 3
    assert [t for _, t in texts(engine)].count("repeated") == 6
