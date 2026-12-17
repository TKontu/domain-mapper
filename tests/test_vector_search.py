"""Tests for cosine vector search over stored chunk embeddings (AS-06). Offline, SQLite."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from core.chunk_store import ChunkRow, store_chunks
from core.chunking import Chunk
from core.runs import create_all
from core.snapshot_store import SnapshotRow
from core.vector_search import VectorHit, search_chunks_by_vector


def make_engine(tmp_path: Path) -> Engine:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'vs.db'}")
    create_all(engine)
    return engine


def add_snapshot(
    engine: Engine, entity_id: int | None, url: str = "https://example.test/page"
) -> int:
    row = SnapshotRow(
        entity_id=entity_id,
        url=url,
        final_url=url,
        content_type="text/html",
        sha256="0" * 64,
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        source_kind="web",
    )
    with Session(engine) as session, session.begin():
        session.add(row)
        session.flush()
        return row.id


def add_chunks(engine: Engine, snapshot_id: int, texts: list[str]) -> None:
    chunks = [
        Chunk(seq=i, text=t, page=None, heading_path=("S", f"T{i}"), char_start=0, char_end=len(t))
        for i, t in enumerate(texts)
    ]
    store_chunks(engine, snapshot_id, chunks)


def ids_by_text(engine: Engine) -> dict[str, int]:
    with Session(engine) as session:
        return {r.text: r.id for r in session.scalars(sa.select(ChunkRow))}


def set_embedding(
    engine: Engine,
    chunk_id: int,
    vector: list[float] | None,
    model: str | None,
) -> None:
    with Session(engine) as session, session.begin():
        session.execute(
            sa.update(ChunkRow)
            .where(ChunkRow.id == chunk_id)
            .values(embedding=vector, embedding_model=model)
        )


def test_ranks_by_cosine_and_caps_limit(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, None)
    texts = ["same direction", "diagonal", "orthogonal", "opposite"]
    add_chunks(engine, snap, texts)
    ids = ids_by_text(engine)
    set_embedding(engine, ids["same direction"], [1.0, 0.0, 0.0], "m1")
    set_embedding(engine, ids["diagonal"], [1.0, 1.0, 0.0], "m1")
    set_embedding(engine, ids["orthogonal"], [0.0, 1.0, 0.0], "m1")
    set_embedding(engine, ids["opposite"], [-1.0, 0.0, 0.0], "m1")

    hits = search_chunks_by_vector(engine, [1.0, 0.0, 0.0], model="m1", limit=3)

    assert [h.chunk_id for h in hits] == [
        ids["same direction"],
        ids["diagonal"],
        ids["orthogonal"],
    ]
    assert [h.score for h in hits] == pytest.approx([1.0, math.sqrt(0.5), 0.0], abs=1e-9)
    assert isinstance(hits[0], VectorHit)
    assert hits[0].snapshot_id == snap
    assert hits[0].heading_path == ("S", "T0")
    assert len(search_chunks_by_vector(engine, [1.0, 0.0, 0.0], model="m1", limit=10)) == 4


def test_model_entity_and_null_embedding_filters(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    own = add_snapshot(engine, 1)
    other = add_snapshot(engine, 2)
    add_chunks(engine, own, ["wanted model", "other model", "null vector", "null model"])
    add_chunks(engine, other, ["other entity"])
    ids = ids_by_text(engine)
    set_embedding(engine, ids["wanted model"], [1.0, 0.0], "m1")
    set_embedding(engine, ids["other model"], [1.0, 0.0], "m2")
    set_embedding(engine, ids["null vector"], None, "m1")
    set_embedding(engine, ids["null model"], [1.0, 0.0], None)
    set_embedding(engine, ids["other entity"], [1.0, 0.0], "m1")

    query = [1.0, 0.0]
    assert [
        h.chunk_id
        for h in search_chunks_by_vector(engine, query, model="m1", limit=10, entity_id=1)
    ] == [ids["wanted model"]]
    assert {h.chunk_id for h in search_chunks_by_vector(engine, query, model="m1", limit=10)} == {
        ids["wanted model"],
        ids["other entity"],
    }
    assert search_chunks_by_vector(engine, query, model="m1", limit=10, entity_id=99) == []
    assert search_chunks_by_vector(engine, query, model="missing", limit=10) == []


def test_ties_break_by_chunk_id_and_limit_keeps_lowest_ids(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, None)
    add_chunks(engine, snap, ["first tie", "second tie", "third tie"])
    ids = ids_by_text(engine)
    for text in ("first tie", "second tie", "third tie"):
        set_embedding(engine, ids[text], [1.0, 0.0], "m1")

    hits = search_chunks_by_vector(engine, [1.0, 0.0], model="m1", limit=2)
    assert [h.chunk_id for h in hits] == [ids["first tie"], ids["second tie"]]
    assert hits[0].score == hits[1].score == pytest.approx(1.0)


def test_dimension_mismatch_raises_value_error_naming_chunk(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, None)
    add_chunks(engine, snap, ["secret evidence phrase", "secret evidence phrase two"])
    ids = ids_by_text(engine)
    set_embedding(engine, ids["secret evidence phrase"], [1.0, 0.0], "m1")
    set_embedding(engine, ids["secret evidence phrase two"], [1.0, 0.0, 0.0], "m1")

    with pytest.raises(ValueError) as info:
        search_chunks_by_vector(engine, [1.0, 0.0], model="m1", limit=2)
    assert str(ids["secret evidence phrase two"]) in str(info.value)
    assert "secret evidence" not in str(info.value)


def test_batch_sizes_page_across_the_boundary(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, None)
    add_chunks(engine, snap, [f"neutral text {i}" for i in range(11)])
    ids = ids_by_text(engine)
    for i in range(11):
        set_embedding(engine, ids[f"neutral text {i}"], [1.0, i / 10, 0.0], "m1")

    query = [1.0, 0.0, 0.0]
    results = [
        search_chunks_by_vector(engine, query, model="m1", limit=4, batch_size=size)
        for size in (1, 2, 5, 500)
    ]
    assert results[0] == results[1] == results[2] == results[3]
    assert [h.chunk_id for h in results[0]] == [ids[f"neutral text {i}"] for i in range(4)]


def test_empty_corpus_and_unembedded_rows(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    assert search_chunks_by_vector(engine, [1.0], model="m1", limit=1) == []
    snap = add_snapshot(engine, None)
    add_chunks(engine, snap, ["never embedded"])
    assert search_chunks_by_vector(engine, [1.0], model="m1", limit=1) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"model": "m1", "limit": 0},
        {"model": "m1", "limit": 1, "batch_size": 0},
        {"model": "", "limit": 1},
    ],
)
def test_invalid_arguments(tmp_path: Path, kwargs: dict[str, object]) -> None:
    engine = make_engine(tmp_path)
    with pytest.raises(ValueError):
        search_chunks_by_vector(engine, [1.0], **kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "query",
    [
        [],
        [math.nan],
        [math.inf],
        [True],
        ["x"],
        [0.0, 0.0],
    ],
)
def test_invalid_query_vectors(tmp_path: Path, query: list[object]) -> None:
    engine = make_engine(tmp_path)
    with pytest.raises(ValueError):
        search_chunks_by_vector(
            engine,
            query,  # type: ignore[arg-type]
            model="m1",
            limit=1,
        )


# CR-349: consent, login and job pages last, on request
def test_furniture_last_orders_before_the_limit_cut(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    add_chunks(engine, add_snapshot(engine, 1, "https://example.test/login"), ["f1", "f2", "f3"])
    add_chunks(engine, add_snapshot(engine, 1, "https://example.test/services"), ["o1", "o2"])
    add_chunks(engine, add_snapshot(engine, 1, ""), ["no url"])
    vectors = {
        "f1": [1.0, 1.0],
        "f2": [1.0, 0.0],
        "f3": [1.0, 0.0],
        "o1": [0.0, 1.0],
        "o2": [1.0, 2.0],
        "no url": [0.0, 1.0],
    }
    ids = ids_by_text(engine)
    for text, vector in vectors.items():
        set_embedding(engine, ids[text], vector, "m1")
    names = {chunk_id: text for text, chunk_id in ids.items()}

    def search(limit: int, **kwargs: int | bool) -> list[VectorHit]:
        return search_chunks_by_vector(
            engine, [1.0, 0.0], model="m1", limit=limit, entity_id=1, **kwargs
        )

    default = search(10)
    assert [names[h.chunk_id] for h in default] == ["f2", "f3", "f1", "o2", "o1", "no url"]
    assert default == search(10, furniture_last=False)
    for size in (1, 2, 500):
        last = search(10, batch_size=size, furniture_last=True)
        assert [names[h.chunk_id] for h in last] == ["o2", "o1", "no url", "f2", "f3", "f1"]
        assert {h.chunk_id: h.score for h in last} == {h.chunk_id: h.score for h in default}
        for limit in (1, 2, 4):
            assert search(limit, batch_size=size, furniture_last=True) == last[:limit]
    assert [names[h.chunk_id] for h in last if h.furniture] == ["f2", "f3", "f1"]


class _UnusableEngine:
    """Sentinel engine that fails loudly if a DB session is ever opened."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"engine should not be touched before validation (accessed {name!r})")


def _forbid_session(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("Session should not be opened before argument validation")


@pytest.mark.parametrize(
    "kwargs",
    [
        # limit
        {"model": "m1", "limit": 0},
        {"model": "m1", "limit": -1},
        {"model": "m1", "limit": True},
        {"model": "m1", "limit": False},
        {"model": "m1", "limit": 1.5},
        {"model": "m1", "limit": "1"},
        {"model": "m1", "limit": None},
        # batch_size
        {"model": "m1", "limit": 1, "batch_size": 0},
        {"model": "m1", "limit": 1, "batch_size": -5},
        {"model": "m1", "limit": 1, "batch_size": True},
        {"model": "m1", "limit": 1, "batch_size": False},
        {"model": "m1", "limit": 1, "batch_size": 2.5},
        {"model": "m1", "limit": 1, "batch_size": "5"},
        {"model": "m1", "limit": 1, "batch_size": None},
        # model
        {"model": "", "limit": 1},
        {"model": "   ", "limit": 1},
        {"model": "\t", "limit": 1},
        {"model": "m1\nm2", "limit": 1},
        {"model": "m1\rm2", "limit": 1},
        {"model": "m1\r\nm2", "limit": 1},
        {"model": None, "limit": 1},
        {"model": 123, "limit": 1},
        {"model": True, "limit": 1},
        # entity_id
        {"model": "m1", "limit": 1, "entity_id": 0},
        {"model": "m1", "limit": 1, "entity_id": -1},
        {"model": "m1", "limit": 1, "entity_id": True},
        {"model": "m1", "limit": 1, "entity_id": False},
        {"model": "m1", "limit": 1, "entity_id": 1.5},
        {"model": "m1", "limit": 1, "entity_id": "1"},
        # furniture_last
        {"model": "m1", "limit": 1, "furniture_last": 1},
        {"model": "m1", "limit": 1, "furniture_last": 0},
        {"model": "m1", "limit": 1, "furniture_last": "true"},
        {"model": "m1", "limit": 1, "furniture_last": None},
    ],
)
def test_invalid_arguments_fail_before_opening_session(
    monkeypatch: pytest.MonkeyPatch, kwargs: dict[str, object]
) -> None:
    monkeypatch.setattr("core.vector_search.Session", _forbid_session)
    with pytest.raises(ValueError):
        search_chunks_by_vector(_UnusableEngine(), [1.0], **kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "query",
    [
        [],
        [math.nan],
        [math.inf],
        [-math.inf],
        [True],
        [False],
        ["x"],
        [0.0, 0.0],
        [10**400],
        "12",
        b"\x01\x02",
        bytearray(b"\x01\x02"),
        {1.0, 2.0},
        None,
        123,
    ],
)
def test_invalid_query_vectors_fail_before_opening_session(
    monkeypatch: pytest.MonkeyPatch, query: object
) -> None:
    monkeypatch.setattr("core.vector_search.Session", _forbid_session)
    with pytest.raises(ValueError):
        search_chunks_by_vector(
            _UnusableEngine(),  # type: ignore[arg-type]
            query,  # type: ignore[arg-type]
            model="m1",
            limit=1,
        )


def test_generator_query_vector_fails_before_opening_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("core.vector_search.Session", _forbid_session)
    with pytest.raises(ValueError):
        search_chunks_by_vector(
            _UnusableEngine(),  # type: ignore[arg-type]
            (x for x in [1.0]),  # type: ignore[arg-type]
            model="m1",
            limit=1,
        )


def test_overflow_safe_cosine_for_large_and_small_finite_vectors(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, None)
    add_chunks(engine, snap, ["same large", "diag large", "opposite large", "zero"])
    ids = ids_by_text(engine)
    set_embedding(engine, ids["same large"], [1e200, 1e200], "m1")
    set_embedding(engine, ids["diag large"], [1e200, 0.0], "m1")
    set_embedding(engine, ids["opposite large"], [-1e200, -1e200], "m1")
    set_embedding(engine, ids["zero"], [0.0, 0.0], "m1")

    hits = search_chunks_by_vector(engine, [1e200, 1e200], model="m1", limit=10)
    assert [h.chunk_id for h in hits] == [
        ids["same large"],
        ids["diag large"],
        ids["zero"],
        ids["opposite large"],
    ]
    assert all(math.isfinite(h.score) and -1.0 <= h.score <= 1.0 for h in hits)
    assert [h.score for h in hits] == pytest.approx(
        [1.0, math.sqrt(0.5), 0.0, -1.0],
        abs=1e-9,
    )

    # Even vectors whose Euclidean norm exceeds float max stay finite and accurate.
    snap_extreme = add_snapshot(engine, None, "https://example.test/extreme")
    add_chunks(engine, snap_extreme, ["same extreme"])
    extreme_id = ids_by_text(engine)["same extreme"]
    set_embedding(engine, extreme_id, [1e308, 1e308], "m-extreme")
    extreme_hits = search_chunks_by_vector(engine, [1e308, 1e308], model="m-extreme", limit=1)
    assert [h.chunk_id for h in extreme_hits] == [extreme_id]
    assert extreme_hits[0].score == pytest.approx(1.0, abs=1e-9)

    # Tiny finite vectors also stay finite and non-zero without underflow.
    snap_small = add_snapshot(engine, None, "https://example.test/small")
    add_chunks(engine, snap_small, ["same small"])
    small_id = ids_by_text(engine)["same small"]
    set_embedding(engine, small_id, [1e-200, 1e-200], "m-small")
    small_hits = search_chunks_by_vector(engine, [1e-200, 1e-200], model="m-small", limit=1)
    assert [h.chunk_id for h in small_hits] == [small_id]
    assert small_hits[0].score == pytest.approx(1.0, abs=1e-9)
