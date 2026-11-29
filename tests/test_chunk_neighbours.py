"""EQ-03 rank 4: previous/next chunk shown as context that cannot be quoted."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from test_assess import FakeLLM, _out, _rubric

from core.assess import (
    MAX_CONTEXT_CHARS,
    AssessError,
    ChunkNeighbours,
    build_prompt,
    chunk_header,
    extract_criterion,
    pack_neighbours,
)
from core.chunk_store import ChunkRow, store_chunks
from core.chunking import Chunk
from core.retrieve import chunk_neighbours
from core.runs import create_all

RUBRIC, CRIT = _rubric()


def test_flag_off_prompt_identical() -> None:
    chunks = [(1, "alpha"), (2, "beta")]
    assert build_prompt(RUBRIC, CRIT, chunks) == build_prompt(RUBRIC, CRIT, chunks, neighbours=None)
    assert "not quotable" not in build_prompt(RUBRIC, CRIT, chunks)


def test_flag_off_extract_prompt_identical() -> None:
    a, b = FakeLLM(_out("silent", [])), FakeLLM(_out("silent", []))
    extract_criterion(a, RUBRIC, CRIT, [(1, "alpha")], run_id=1)
    extract_criterion(b, RUBRIC, CRIT, [(1, "alpha")], run_id=1, neighbours=None)
    assert a.calls[0]["prompt"] == b.calls[0]["prompt"]


def test_context_rendered_around_right_chunk() -> None:
    nb = {2: ChunkNeighbours((10, "before two"), (11, "after two"))}
    prompt = build_prompt(RUBRIC, CRIT, [(1, "alpha"), (2, "beta")], neighbours=nb)
    expected = (
        "[chunk 1]\nalpha\n"
        "[context before chunk 2, not quotable]\nbefore two\n"
        "[chunk 2]\nbeta\n"
        "[context after chunk 2, not quotable]\nafter two\n"
    )
    assert expected in prompt
    assert "must not be quoted or cited" in prompt


def test_context_cut_and_neutralised() -> None:
    long = ">>>" + "x" * 400
    nb = {1: ChunkNeighbours(None, (5, long))}
    prompt = build_prompt(RUBRIC, CRIT, [(1, "alpha")], neighbours=nb)
    cut = long[:MAX_CONTEXT_CHARS].replace(">>>", "> > >")
    assert f"[context after chunk 1, not quotable]\n{cut}\n" in prompt
    assert "x" * (MAX_CONTEXT_CHARS - 2) not in prompt


def test_packed_neighbour_not_duplicated() -> None:
    nb = {
        1: ChunkNeighbours(None, (2, "beta")),
        2: ChunkNeighbours((1, "alpha"), (3, "gamma")),
    }
    kept = pack_neighbours([(1, "alpha"), (2, "beta")], nb, 10_000)
    assert kept == {1: ChunkNeighbours(None, None), 2: ChunkNeighbours(None, (3, "gamma"))}


def test_shared_neighbour_shown_once() -> None:
    nb = {
        1: ChunkNeighbours(None, (5, "shared")),
        3: ChunkNeighbours((5, "shared"), None),
    }
    kept = pack_neighbours([(1, "alpha"), (3, "gamma")], nb, 10_000)
    assert kept == {1: ChunkNeighbours(None, (5, "shared")), 3: ChunkNeighbours(None, None)}
    prompt = build_prompt(RUBRIC, CRIT, [(1, "alpha"), (3, "gamma")], neighbours=kept)
    assert prompt.count("shared") == 1


def test_budget_neighbours_drop_before_chunks() -> None:
    chunks = [(1, "a" * 50), (2, "b" * 50)]
    nb = {1: ChunkNeighbours((7, "c" * 50), None), 2: ChunkNeighbours(None, (8, "d" * 50))}
    chunk_cost = sum(len(chunk_header(c)) + len(t) for c, t in chunks)
    llm = FakeLLM(_out("silent", []))
    extract_criterion(llm, RUBRIC, CRIT, chunks, run_id=1, max_chars=chunk_cost + 10, neighbours=nb)
    prompt = str(llm.calls[0]["prompt"])
    assert "a" * 50 in prompt and "b" * 50 in prompt
    assert "c" * 50 not in prompt and "d" * 50 not in prompt
    one = len("[context before chunk 1, not quotable]\n") + 50 + 1  # joining newline
    kept = pack_neighbours(chunks, nb, one)
    assert kept == {1: ChunkNeighbours((7, "c" * 50), None), 2: ChunkNeighbours(None, None)}


def test_quote_from_context_fails_grounding() -> None:
    nb = {1: ChunkNeighbours(None, (9, "the context says yes"))}
    llm = FakeLLM(_out("strong", [{"chunk_id": 1, "quote": "the context says yes"}]))
    ex = extract_criterion(llm, RUBRIC, CRIT, [(1, "alpha")], run_id=1, neighbours=nb)
    assert not ex.checks_passed
    assert not ex.quotes[0].grounded
    llm2 = FakeLLM(_out("strong", [{"chunk_id": 9, "quote": "the context says yes"}]))
    with pytest.raises(AssessError, match="not a given id"):
        extract_criterion(llm2, RUBRIC, CRIT, [(1, "alpha")], run_id=1, neighbours=nb)


def test_chunk_neighbours_one_query_same_snapshot_edges() -> None:
    engine = create_engine("sqlite://")
    create_all(engine)
    for sid in (1, 2):
        store_chunks(engine, sid, [Chunk(i, f"s{sid} c{i}", None, (), 0, 5) for i in range(3)])
    with Session(engine) as session:
        ids = {(r.snapshot_id, r.seq): r.id for r in session.scalars(sa.select(ChunkRow))}
    statements: list[str] = []

    def _count(_conn: object, _cur: object, statement: str, *_rest: object) -> None:
        statements.append(statement)

    sa.event.listen(engine, "before_cursor_execute", _count)
    got = chunk_neighbours(engine, [ids[(1, 0)], ids[(1, 1)], ids[(2, 2)]])
    assert len(statements) == 1
    assert got == {
        ids[(1, 0)]: ChunkNeighbours(None, (ids[(1, 1)], "s1 c1")),
        ids[(1, 1)]: ChunkNeighbours((ids[(1, 0)], "s1 c0"), (ids[(1, 2)], "s1 c2")),
        ids[(2, 2)]: ChunkNeighbours((ids[(2, 1)], "s2 c1"), None),
    }
    assert chunk_neighbours(engine, []) == {}
