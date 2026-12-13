"""Readers of present text leave out old chunks kept by ``rechunk --keep-answers`` (REPARSE-722)."""

from __future__ import annotations

import hashlib
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

import core.attribute_store  # noqa: F401 - registers attribute_value for create_all
from app import cli
from core.chunk_store import ChunkRow, store_chunks
from core.chunking import Chunk
from core.digest import build_digest
from core.embed_store import pending_chunks
from core.keyword_search import search_chunks
from core.presence_extract import compile_terms, extract_presence
from core.retrieve import chunk_neighbours
from core.runs import create_all
from core.screen_store import load_entity_text
from core.snapshot_store import SnapshotRow
from core.vector_search import search_chunks_by_vector

PAGES = {
    "/": ["We lease garden tools in Finland.", "Tools are cleaned after each lease."],
    "/repair": ["Repair of garden tools.", "Spare parts for mowers.", "Opening hours."],
}
MODEL = "invented-model"


@pytest.fixture
def engine(tmp_path: Path) -> Any:
    eng = create_engine(f"sqlite:///{tmp_path}/dm.sqlite")
    create_all(eng)
    for path, texts in PAGES.items():
        url = f"https://tools.test{path}"
        with Session(eng) as session, session.begin():
            snap = SnapshotRow(
                entity_id=1,
                url=url,
                final_url=url,
                content_type="text/html",
                sha256=hashlib.sha256(url.encode()).hexdigest(),
                fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
                source_kind="web",
            )
            session.add(snap)
            session.flush()
            sid = snap.id
        store_chunks(
            eng, sid, [Chunk(i, t, None, ("Tools", path), i, i + 9) for i, t in enumerate(texts)]
        )
    with Session(eng) as session, session.begin():
        for row in session.scalars(sa.select(ChunkRow)):
            row.embedding, row.embedding_model = [1.0, float(row.id)], MODEL
    yield eng
    eng.dispose()


def readings(engine: Engine) -> dict[str, Any]:
    """What each reader of present text gives for entity 1, hashed where it is long."""

    def short(value: object) -> str:
        return hashlib.sha256(repr(value).encode()).hexdigest()[:16]

    digest = build_digest(engine, 1)
    keyword = search_chunks(engine, "garden tools mowers finland", entity_id=1)
    vector = search_chunks_by_vector(engine, [1.0, 0.0], model=MODEL, limit=20, entity_id=1)
    with Session(engine) as session:
        terms = compile_terms({"FI": ["Finland"], "SE": ["Sweden"]})
        presence = [(m.country, m.chunk_id) for m in extract_presence(session, terms, [1])]
    with sqlite3.connect(str(engine.url.database)) as con:
        pages = [p.text for p in cli._page_passages(con, 1, Counter())]
        whole = cli._snapshot_text(con, 2)
    return {
        "digest": digest.sha256[:16],
        "content": digest.content_sha256[:16],
        "input": cli._chunk_fingerprints(engine, [1])[1][:16],
        "keyword": short([(h.chunk_id, round(h.score, 9)) for h in keyword]),
        "vector": [h.chunk_id for h in vector],
        "near": short(sorted(chunk_neighbours(engine, range(1, 6)).items())),
        "screen": short(load_entity_text(engine, 1)),
        "presence": presence,
        "pages": short(pages),
        "whole": short(whole),
    }


BASE: dict[str, Any] = {
    "digest": "47d6c2517498762c",
    "content": "882e6ec50b97f618",
    "input": "143f17459f9ee150",
    "keyword": "3831d504913ab9e8",
    "vector": [1, 2, 3, 4, 5],
    "near": "5c9a1316bd0a92f2",
    "screen": "5042b51df58836c4",
    "presence": [("FI", 1)],
    "pages": "b485e7f18ff67a68",
    "whole": "2afef1c2f04fe93e",
}


def test_readers_give_the_values_of_before_without_kept_chunks(engine: Engine) -> None:
    """Taken from the code before kept chunks existed, so stored results stay current."""
    assert readings(engine) == BASE


def test_readers_leave_out_a_kept_old_chunk(engine: Engine) -> None:
    """A kept chunk stands after the chunks of the parse; each reader gives what it gave before."""
    with Session(engine) as session, session.begin():
        for sid, n in ((1, 2), (2, 3)):
            text = "Old text: garden tools in Finland and Sweden, mowers."
            row = ChunkRow(snapshot_id=sid, seq=n, text=text, heading_path=[], page=None)
            row.char_start, row.char_end = 0, len(text)
            row.embedding, row.embedding_model = [1.0, 0.0], MODEL
            session.add(row)
    assert readings(engine) == BASE
    with Session(engine) as session:  # by id it is still found
        assert session.scalar(sa.select(sa.func.count(ChunkRow.id))) == 7


def test_unknown_parse_count_hides_nothing(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        session.execute(sa.update(SnapshotRow).values(parsed_chunks=None))
    assert readings(engine) == BASE


def test_a_removed_repeat_does_not_hide_the_chunks_after_it(engine: Engine) -> None:
    """The removal deletes rows but changes neither ``seq`` nor ``parsed_chunks``."""
    with Session(engine) as session, session.begin():
        session.execute(sa.delete(ChunkRow).where(ChunkRow.id == 3))
    hits = search_chunks(engine, "opening mowers", entity_id=1)
    assert sorted(h.chunk_id for h in hits) == [4, 5]


def test_kept_old_chunk_without_vector_is_not_pending(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        session.add(
            ChunkRow(snapshot_id=1, seq=2, text="old", heading_path=[], char_start=0, char_end=3)
        )
    with Session(engine) as session:
        assert session.scalars(sa.select(ChunkRow.id).where(pending_chunks(MODEL))).all() == []
        assert (
            len(session.scalars(sa.select(ChunkRow.id).where(pending_chunks("other"))).all()) == 5
        )
