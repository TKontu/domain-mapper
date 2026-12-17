"""Tests for core.retrieve (AS-02, AS-06, AS-08): keyword/hybrid retrieval and reranking."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from adapters.embedding import RerankHit
from adapters.llm import LlmResult
from core.assess import extract_criterion
from core.chunk_store import ChunkRow, store_chunks
from core.chunking import Chunk
from core.keyword_search import search_chunks
from core.retrieve import (
    build_query,
    carried_evidence,
    chunk_labels,
    chunk_neighbours,
    normalise_text,
    retrieve_evidence,
)
from core.runs import create_all
from core.scope_pack import Criterion, Rubric
from core.snapshot_store import SnapshotRow


def make_engine(tmp_path: Path) -> Engine:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'rt.db'}")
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
        Chunk(seq=i, text=t, page=None, heading_path=("S",), char_start=0, char_end=len(t))
        for i, t in enumerate(texts)
    ]
    store_chunks(engine, snapshot_id, chunks)


def stored_texts(engine: Engine) -> dict[int, str]:
    with Session(engine) as session:
        return {r.id: r.text for r in session.query(ChunkRow).all()}


def ids_by_text(engine: Engine) -> dict[str, int]:
    with Session(engine) as session:
        return {r.text: r.id for r in session.scalars(sa.select(ChunkRow))}


def set_embedding(
    engine: Engine, chunk_id: int, vector: list[float], model: str = "fake-embed"
) -> None:
    with Session(engine) as session, session.begin():
        session.execute(
            sa.update(ChunkRow)
            .where(ChunkRow.id == chunk_id)
            .values(embedding=vector, embedding_model=model)
        )


class FakeEmbedder:
    def __init__(self, vector: list[float], model: str = "fake-embed") -> None:
        self.model = model
        self.vector = vector
        self.calls: list[list[str]] = []

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [list(self.vector) for _ in texts]


class BadShapeEmbedder:
    model = "fake-embed"

    def __init__(self, vectors: list[list[float]]) -> None:
        self.vectors = vectors

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return self.vectors


class FakeReranker:
    """Score documents by position (descending unless ``scores`` is given)."""

    model = "fake-rerank"

    def __init__(self, scores: Sequence[float] | None = None) -> None:
        self.scores = None if scores is None else list(scores)
        self.queries: list[str] = []
        self.documents: list[list[str]] = []
        self.top_ns: list[int] = []

    def rerank(self, query: str, documents: Sequence[str], top_n: int) -> list[RerankHit]:
        docs = list(documents)
        self.queries.append(query)
        self.documents.append(docs)
        self.top_ns.append(top_n)
        if self.scores is None:
            scores = [float(len(docs) - position) for position in range(len(docs))]
        else:
            scores = (self.scores + [0.0] * len(docs))[: len(docs)]
        hits = [RerankHit(index=index, score=score) for index, score in enumerate(scores)]
        hits.sort(key=lambda hit: (-hit.score, hit.index))
        return hits[:top_n]


class FixedReranker:
    """Return a fixed hit list, ignoring ``top_n``, to exercise the caller's checks."""

    model = "fake-rerank"

    def __init__(self, hits: list[RerankHit]) -> None:
        self.hits = hits

    def rerank(self, query: str, documents: Sequence[str], top_n: int) -> list[RerankHit]:
        return list(self.hits)


def _rubric(hints: list[str] | None = None) -> tuple[Rubric, Criterion]:
    rubric = Rubric.model_validate(
        {
            "status_scale": [
                {"id": "strong", "label": "Strong", "value": 3, "color": "green"},
                {"id": "silent", "label": "Not stated", "value": None, "color": "white"},
            ],
            "topics": [
                {
                    "id": "terms",
                    "label": "Terms",
                    "criteria": [
                        {
                            "id": "public_terms",
                            "question": "Are general terms published?",
                            "applies_to": ["agency"],
                            "statuses": {"strong": "Terms published on the site."},
                            "retrieval_hints": hints if hints is not None else ["conditions"],
                        }
                    ],
                }
            ],
        }
    )
    return rubric, rubric.topics[0].criteria[0]


def test_build_query_rule() -> None:
    _, crit = _rubric(["alpha beta", "gamma"])
    assert build_query(crit) == "alpha beta gamma Are general terms published?"
    _, crit = _rubric([])
    assert build_query(crit) == "Are general terms published?"


def test_entity_filter(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    a, b = add_snapshot(engine, 1), add_snapshot(engine, 2)
    add_chunks(engine, a, ["general terms here"])
    add_chunks(engine, b, ["general terms there", "published terms conditions"])
    _, crit = _rubric()
    out = retrieve_evidence(engine, crit, entity_id=1)
    with Session(engine) as session:
        own = {r.id for r in session.query(ChunkRow).filter(ChunkRow.snapshot_id == a)}
    assert out and {cid for cid, _ in out} <= own


def test_at_most_n_in_score_order_with_stored_text(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(
        engine,
        snap,
        [f"terms {'published ' * i} filler" for i in range(8)] + ["unrelated words"],
    )
    _, crit = _rubric()
    out = retrieve_evidence(engine, crit, entity_id=1, n=3, k=6)
    hits = search_chunks(engine, build_query(crit), limit=6, entity_id=1)
    assert [cid for cid, _ in out] == [h.chunk_id for h in hits[:3]]
    texts = stored_texts(engine)
    assert all(text == texts[cid] for cid, text in out)


def test_hint_only_and_question_only_matches(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, ["the conditions apply", "nothing else", "general rules"])
    _, crit = _rubric(["conditions"])
    texts = [t for _, t in retrieve_evidence(engine, crit, entity_id=1)]
    assert "the conditions apply" in texts
    assert "general rules" in texts
    assert "nothing else" not in texts


def test_no_match_returns_empty(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, ["unrelated words only"])
    _, crit = _rubric()
    assert retrieve_evidence(engine, crit, entity_id=1) == []
    assert retrieve_evidence(engine, crit, entity_id=7) == []


def test_invalid_arguments(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    _, crit = _rubric()
    with pytest.raises(ValueError):
        retrieve_evidence(engine, crit, entity_id=1, n=0)
    with pytest.raises(ValueError):
        retrieve_evidence(engine, crit, entity_id=1, n=5, k=4)


class FakeLLM:
    model = "fake-local"

    def __init__(self, parsed: object) -> None:
        self.parsed = parsed
        self.prompts: list[str] = []

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult:
        self.prompts.append(prompt)
        return LlmResult(
            text="{}",
            parsed=self.parsed,  # type: ignore[arg-type]
            tokens_in=1,
            tokens_out=1,
            cost=0.0,
            cache_hit=False,
        )


def test_output_feeds_extract_criterion(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, ["Our general terms are published on this page."])
    rubric, crit = _rubric()
    chunks = retrieve_evidence(engine, crit, entity_id=1)
    cid = chunks[0][0]
    llm = FakeLLM(
        {
            "status": "strong",
            "quotes": [{"chunk_id": cid, "quote": "general terms are published"}],
            "rationale": "ok",
        }
    )
    result = extract_criterion(llm, rubric, crit, chunks, run_id=1)
    assert result.status == "strong" and result.checks_passed
    assert "Our general terms are published on this page." in llm.prompts[0]


def test_hybrid_fuses_both_legs_with_rrf(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    own = add_snapshot(engine, 1)
    other = add_snapshot(engine, 2)
    add_chunks(engine, own, ["hint only", "nothing relevant", "hint relevant", "other words"])
    add_chunks(engine, other, ["other entity"])
    ids = ids_by_text(engine)
    set_embedding(engine, ids["hint only"], [-1.0, 0.0])
    set_embedding(engine, ids["nothing relevant"], [1.0, 0.0])
    set_embedding(engine, ids["hint relevant"], [0.0, 1.0])
    set_embedding(engine, ids["other words"], [0.6, 0.8])
    set_embedding(engine, ids["other entity"], [1.0, 0.0])
    _, crit = _rubric(["hint"])
    fake = FakeEmbedder([1.0, 0.0])

    out = retrieve_evidence(engine, crit, entity_id=1, n=3, k=3, embedder=fake)

    assert fake.calls == [[crit.question]]
    # "hint relevant" is found by both legs and wins; "hint only" (keyword
    # only) and "nothing relevant" (vector only) tie on 1/(60+1) and break by id.
    assert [cid for cid, _ in out] == [
        ids["hint relevant"],
        ids["hint only"],
        ids["nothing relevant"],
    ]
    assert [text for _, text in out] == ["hint relevant", "hint only", "nothing relevant"]
    texts = stored_texts(engine)
    assert all(text == texts[cid] for cid, text in out)


def test_hybrid_model_selects_stored_embedding_group(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, ["hint only", "nothing relevant"])
    ids = ids_by_text(engine)
    set_embedding(engine, ids["hint only"], [-1.0, 0.0], "other-model")
    set_embedding(engine, ids["nothing relevant"], [1.0, 0.0], "other-model")
    _, crit = _rubric(["hint"])
    fake = FakeEmbedder([1.0, 0.0])

    # No stored vectors for the embedder's own model: keyword leg only.
    out = retrieve_evidence(engine, crit, entity_id=1, n=2, k=2, embedder=fake)
    assert [cid for cid, _ in out] == [ids["hint only"]]

    out = retrieve_evidence(engine, crit, entity_id=1, n=2, k=2, embedder=fake, model="other-model")
    assert [cid for cid, _ in out] == [ids["hint only"], ids["nothing relevant"]]


def test_hybrid_honours_entity_filter(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    own = add_snapshot(engine, 1)
    other = add_snapshot(engine, 2)
    add_chunks(engine, own, ["own page words"])
    add_chunks(engine, other, ["other page words"])
    ids = ids_by_text(engine)
    set_embedding(engine, ids["own page words"], [1.0, 0.0])
    set_embedding(engine, ids["other page words"], [1.0, 0.0])
    _, crit = _rubric([])
    fake = FakeEmbedder([1.0, 0.0])

    out = retrieve_evidence(engine, crit, entity_id=1, n=6, k=6, embedder=fake)
    assert [text for _, text in out] == ["own page words"]


def test_embedder_none_path_ignores_model(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, ["general terms here", "nothing else"])
    _, crit = _rubric()

    baseline = retrieve_evidence(engine, crit, entity_id=1, n=3, k=6)
    assert retrieve_evidence(engine, crit, entity_id=1, n=3, k=6, model="ignored") == baseline
    assert baseline


def test_hybrid_argument_validation_before_embedding(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    _, crit = _rubric()
    fake = FakeEmbedder([1.0])
    with pytest.raises(ValueError):
        retrieve_evidence(engine, crit, entity_id=1, n=0, embedder=fake)
    with pytest.raises(ValueError):
        retrieve_evidence(engine, crit, entity_id=1, n=5, k=4, embedder=fake)
    with pytest.raises(ValueError):
        retrieve_evidence(engine, crit, entity_id=1, embedder=FakeEmbedder([1.0], model=""))
    assert fake.calls == []


def test_hybrid_requires_one_well_formed_vector(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    _, crit = _rubric()
    with pytest.raises(ValueError):
        retrieve_evidence(engine, crit, entity_id=1, embedder=BadShapeEmbedder([]))
    with pytest.raises(ValueError):
        retrieve_evidence(engine, crit, entity_id=1, embedder=BadShapeEmbedder([[1.0], [2.0]]))


def test_hybrid_propagates_dimension_mismatch(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, ["unrelated words"])
    ids = ids_by_text(engine)
    set_embedding(engine, ids["unrelated words"], [1.0, 0.0])
    _, crit = _rubric([])
    with pytest.raises(ValueError):
        retrieve_evidence(engine, crit, entity_id=1, embedder=FakeEmbedder([1.0, 0.0, 0.0]))


def test_reranker_reorders_keyword_pool_and_receives_question(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, [f"terms passage {i}" for i in range(5)])
    _, crit = _rubric(["terms"])
    pool_ids = [
        hit.chunk_id for hit in search_chunks(engine, build_query(crit), limit=4, entity_id=1)
    ]
    assert len(pool_ids) == 4
    texts = stored_texts(engine)
    reranker = FakeReranker(scores=[0.1, 0.2, 0.3, 0.4])

    out = retrieve_evidence(engine, crit, entity_id=1, n=2, k=4, reranker=reranker)

    assert reranker.queries == [crit.question]
    assert reranker.top_ns == [2]
    assert reranker.documents == [[texts[cid] for cid in pool_ids]]
    assert len(reranker.documents[0]) <= 4
    assert [cid for cid, _ in out] == [pool_ids[3], pool_ids[2]]
    assert [text for _, text in out] == [texts[cid] for cid in (pool_ids[3], pool_ids[2])]


def test_reranker_reorders_hybrid_fused_pool(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    own = add_snapshot(engine, 1)
    add_chunks(engine, own, ["hint only", "nothing relevant", "hint relevant", "other words"])
    ids = ids_by_text(engine)
    set_embedding(engine, ids["hint only"], [-1.0, 0.0])
    set_embedding(engine, ids["nothing relevant"], [1.0, 0.0])
    set_embedding(engine, ids["hint relevant"], [0.0, 1.0])
    set_embedding(engine, ids["other words"], [0.6, 0.8])
    _, crit = _rubric(["hint"])
    embedder = FakeEmbedder([1.0, 0.0])
    fused_pool = retrieve_evidence(engine, crit, entity_id=1, n=4, k=4, embedder=embedder)
    pool_ids = [cid for cid, _ in fused_pool]
    assert len(pool_ids) == 4
    reranker = FakeReranker(scores=[0.1, 0.2, 0.3, 0.4])

    out = retrieve_evidence(
        engine, crit, entity_id=1, n=2, k=4, embedder=embedder, reranker=reranker
    )

    assert reranker.queries == [crit.question]
    assert reranker.top_ns == [2]
    assert reranker.documents == [[text for _, text in fused_pool]]
    assert [cid for cid, _ in out] == [pool_ids[3], pool_ids[2]]


def test_reranker_orders_distinct_scores_descending(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, [f"terms passage {i}" for i in range(4)])
    _, crit = _rubric(["terms"])
    pool_ids = [
        hit.chunk_id for hit in search_chunks(engine, build_query(crit), limit=4, entity_id=1)
    ]
    reranker = FixedReranker(
        [
            RerankHit(index=0, score=0.2),
            RerankHit(index=2, score=0.9),
            RerankHit(index=1, score=0.5),
        ]
    )

    out = retrieve_evidence(engine, crit, entity_id=1, n=3, k=4, reranker=reranker)

    assert [cid for cid, _ in out] == [pool_ids[2], pool_ids[1], pool_ids[0]]


def test_reranker_ties_break_by_chunk_id_ascending(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, [f"terms passage {i}" for i in range(4)])
    _, crit = _rubric(["terms"])
    pool_ids = [
        hit.chunk_id for hit in search_chunks(engine, build_query(crit), limit=4, entity_id=1)
    ]
    reranker = FixedReranker(
        [
            RerankHit(index=3, score=0.9),
            RerankHit(index=1, score=0.9),
            RerankHit(index=2, score=0.5),
            RerankHit(index=0, score=0.5),
        ]
    )

    out = retrieve_evidence(engine, crit, entity_id=1, n=2, k=4, reranker=reranker)

    assert [cid for cid, _ in out] == [pool_ids[1], pool_ids[3]]


def test_reranker_output_is_capped_at_n(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, [f"terms passage {i}" for i in range(4)])
    _, crit = _rubric(["terms"])
    pool_ids = [
        hit.chunk_id for hit in search_chunks(engine, build_query(crit), limit=4, entity_id=1)
    ]
    reranker = FixedReranker(
        [
            RerankHit(index=0, score=0.9),
            RerankHit(index=1, score=0.8),
            RerankHit(index=2, score=0.7),
        ]
    )

    out = retrieve_evidence(engine, crit, entity_id=1, n=1, k=4, reranker=reranker)

    assert [cid for cid, _ in out] == [pool_ids[0]]


def test_reranker_rejects_out_of_range_index(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, [f"terms passage {i}" for i in range(4)])
    _, crit = _rubric(["terms"])

    for bad_index in (4, -1):
        reranker = FixedReranker([RerankHit(index=bad_index, score=0.9)])
        with pytest.raises(ValueError):
            retrieve_evidence(engine, crit, entity_id=1, n=2, k=4, reranker=reranker)


# CR-349: consent, login and job pages take evidence places last
def _furniture_engine(tmp_path: Path) -> Engine:
    """Furniture chunks score higher on both legs; ordinary chunks have the higher ids."""
    engine = make_engine(tmp_path)
    consent = add_snapshot(engine, 1, "https://example.test/cookie-policy")
    service = add_snapshot(engine, 1, "https://example.test/services")
    add_chunks(engine, consent, ["hint hint hint", "hint hint", "hint hint words"])
    add_chunks(engine, service, ["hint with other long words", "hint with some more long words"])
    ids = ids_by_text(engine)
    for text, chunk_id in ids.items():
        set_embedding(engine, chunk_id, [1.0, 0.0] if chunk_id <= 3 else [float(len(text)), 90.0])
    return engine


def _ids(chunks: list[tuple[int, str]]) -> list[int]:
    return [chunk_id for chunk_id, _ in chunks]


def test_furniture_takes_keyword_places_last(tmp_path: Path) -> None:
    engine = _furniture_engine(tmp_path)
    _, crit = _rubric(["hint"])
    assert _ids(retrieve_evidence(engine, crit, entity_id=1, n=2, k=2)) == [4, 5]
    assert _ids(retrieve_evidence(engine, crit, entity_id=1, n=3, k=3)) == [4, 5, 1]
    # Other callers of the keyword search keep the plain score order.
    plain = search_chunks(engine, build_query(crit), limit=2, entity_id=1)
    assert [h.chunk_id for h in plain] == [1, 2]


def test_furniture_is_used_when_nothing_else_matches(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    add_chunks(engine, add_snapshot(engine, 1, "https://example.test/login"), ["hint", "other"])
    _, crit = _rubric(["hint"])
    assert _ids(retrieve_evidence(engine, crit, entity_id=1)) == [1]


def test_furniture_takes_fused_places_last(tmp_path: Path) -> None:
    engine = _furniture_engine(tmp_path)
    _, crit = _rubric(["hint"])
    fake = FakeEmbedder([1.0, 0.0])
    out = retrieve_evidence(engine, crit, entity_id=1, n=5, k=5, embedder=fake)
    assert set(_ids(out)[:2]) == {4, 5}
    assert _ids(out)[2] == 1
    out = retrieve_evidence(engine, crit, entity_id=1, n=2, k=2, embedder=fake)
    assert set(_ids(out)) == {4, 5}


def test_fusion_keeps_furniture_found_by_both_legs_behind_one_leg_hits(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    login = add_snapshot(engine, 1, "https://example.test/login")
    service = add_snapshot(engine, 1, "https://example.test/services")
    add_chunks(engine, login, ["hint both legs"])
    add_chunks(engine, service, ["hint keyword only", "vector only"])
    set_embedding(engine, 1, [1.0, 0.0])
    set_embedding(engine, 3, [0.0, 1.0])
    _, crit = _rubric(["hint"])
    out = retrieve_evidence(engine, crit, entity_id=1, n=3, k=3, embedder=FakeEmbedder([1.0, 0.0]))
    assert _ids(out) == [2, 3, 1]


@pytest.mark.parametrize("where", ["hint", "question"])
def test_criterion_about_a_furniture_subject_ranks_nothing_down(tmp_path: Path, where: str) -> None:
    engine = _furniture_engine(tmp_path)
    _, crit = _rubric(["hint", "GDPR"] if where == "hint" else ["hint"])
    if where == "question":
        crit = crit.model_copy(update={"question": "Is a privacy policy published?"})
    assert _ids(retrieve_evidence(engine, crit, entity_id=1, n=2, k=2)) == [1, 2]
    fake = FakeEmbedder([1.0, 0.0])
    out = retrieve_evidence(engine, crit, entity_id=1, n=2, k=2, embedder=fake)
    assert _ids(out) == [1, 2]


@pytest.mark.parametrize("hybrid", [False, True])
def test_reranker_orders_the_pool_it_is_given(tmp_path: Path, hybrid: bool) -> None:
    engine = _furniture_engine(tmp_path)
    _, crit = _rubric(["hint"])
    embedder = FakeEmbedder([1.0, 0.0]) if hybrid else None
    reranker = FakeReranker(scores=[0.1, 0.2, 0.9])
    out = retrieve_evidence(
        engine, crit, entity_id=1, n=3, k=3, embedder=embedder, reranker=reranker
    )
    texts = stored_texts(engine)
    pool = reranker.documents[0]
    assert set(pool[:2]) == {texts[4], texts[5]} and pool[2] == texts[1]
    # The reranker may still put the furniture chunk first.
    assert [text for _, text in out] == [pool[2], pool[1], pool[0]]


# IX-06: chunks that match only function words take keyword places last
@pytest.mark.parametrize("hybrid", [False, True])
def test_function_word_chunks_take_keyword_places_last(tmp_path: Path, hybrid: bool) -> None:
    engine = make_engine(tmp_path)
    add_chunks(
        engine,
        add_snapshot(engine, 1),
        ["are the on are the on", "conditions among several other long words"],
    )
    _, crit = _rubric(["conditions"])
    crit = crit.model_copy(update={"question": "Are the rules on the site?"})
    # No stored embeddings: the hybrid path gets its hits from the keyword leg alone.
    embedder = FakeEmbedder([1.0, 0.0]) if hybrid else None
    for n, expected in ((1, [2]), (2, [2, 1])):
        out = retrieve_evidence(engine, crit, entity_id=1, n=n, k=n, embedder=embedder)
        assert _ids(out) == expected
    # Other callers of the keyword search keep the plain score order.
    assert [h.chunk_id for h in search_chunks(engine, build_query(crit), entity_id=1)] == [1, 2]


# IX-09: one cell's evidence places never hold the same text twice
def _same_text_engine(tmp_path: Path, pages: list[list[str]]) -> Engine:
    """One page per list; chunk ids run on over the pages. Chunk ``i`` has a vector that ranks
    it ``i``-th on the vector leg of ``FakeEmbedder([1.0, 0.0])``."""
    engine = make_engine(tmp_path)
    for number, texts in enumerate(pages):
        add_chunks(engine, add_snapshot(engine, 1, f"https://example.test/{number}"), texts)
    for chunk_id in stored_texts(engine):
        set_embedding(engine, chunk_id, [100.0, float(chunk_id)])
    return engine


# Same length, so the keyword score falls with the number of hint words.
FIRST, SECOND, THIRD = "hint hint hint one", "hint hint pad two", "hint pad pad three"


@pytest.mark.parametrize("hybrid", [False, True])
@pytest.mark.parametrize("rerank", [False, True])
def test_equal_text_takes_one_place(tmp_path: Path, hybrid: bool, rerank: bool) -> None:
    engine = _same_text_engine(tmp_path, [[FIRST], [FIRST, SECOND], [THIRD]])
    _, crit = _rubric(["hint"])
    embedder = FakeEmbedder([1.0, 0.0]) if hybrid else None
    reranker = FakeReranker() if rerank else None
    for n, expected in ((1, [1]), (2, [1, 3]), (3, [1, 3, 4]), (4, [1, 3, 4])):
        out = retrieve_evidence(
            engine, crit, entity_id=1, n=n, k=4, embedder=embedder, reranker=reranker
        )
        assert _ids(out) == expected
    if reranker is not None:  # the reranker is not given the repeat either
        assert reranker.documents[-1] == [FIRST, SECOND, THIRD]


@pytest.mark.parametrize(
    ("other", "repeat"),
    [
        ("Hint  HINT\n\thint One ", True),  # white space and case
        ("hint hint hint ｏne", True),  # NFKC: no-break space, full-width letter
        ("hint hint hint two", False),
        ("hint hint hint 1", False),
        ("hint hint hint one.", False),
    ],
)
def test_only_white_space_case_and_nfkc_are_ignored(
    tmp_path: Path, other: str, repeat: bool
) -> None:
    engine = _same_text_engine(tmp_path, [[FIRST, other]])
    _, crit = _rubric(["hint"])
    out = retrieve_evidence(engine, crit, entity_id=1)
    assert out == ([(1, FIRST)] if repeat else [(1, FIRST), (2, other)])


@pytest.mark.parametrize("hybrid", [False, True])
@pytest.mark.parametrize("rerank", [False, True])
def test_repeats_that_fill_the_pool_do_not_starve_the_places(
    tmp_path: Path, hybrid: bool, rerank: bool
) -> None:
    engine = _same_text_engine(tmp_path, [[FIRST]] * 9 + [[SECOND], [SECOND], [THIRD]])
    _, crit = _rubric(["hint"])
    out = retrieve_evidence(
        engine,
        crit,
        entity_id=1,
        n=3,
        k=3,
        embedder=FakeEmbedder([1.0, 0.0]) if hybrid else None,
        reranker=FakeReranker() if rerank else None,
    )
    assert _ids(out) == [1, 10, 12]


def test_the_search_for_distinct_text_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _same_text_engine(tmp_path, [[FIRST]] * 4 + [[SECOND]])
    _, crit = _rubric(["hint"])
    monkeypatch.setattr("core.retrieve.DEPTH_FACTOR", 2)
    assert _ids(retrieve_evidence(engine, crit, entity_id=1, n=2, k=2)) == [1]
    monkeypatch.setattr("core.retrieve.DEPTH_FACTOR", 3)
    assert _ids(retrieve_evidence(engine, crit, entity_id=1, n=2, k=2)) == [1, 5]


def test_hybrid_order_of_distinct_chunks_is_the_fused_order(tmp_path: Path) -> None:
    """The fused ranks count repeats as before: a deeper look never reorders the top ``k``."""
    engine = _same_text_engine(
        tmp_path, [[FIRST], [FIRST], [SECOND], [THIRD], ["only the vector leg"]]
    )
    for chunk_id, x in ((1, 5.0), (2, 4.0), (3, 0.0), (4, 1.0), (5, 9.0)):
        set_embedding(engine, chunk_id, [x, 5.0])
    _, crit = _rubric(["hint"])
    fake = FakeEmbedder([1.0, 0.0])
    # Keyword leg 1 2 3 4, vector leg 5 1 2 4 3; the top 3 of each fuse to 1 2 5 3.
    out = retrieve_evidence(engine, crit, entity_id=1, n=3, k=3, embedder=fake)
    assert _ids(out) == [1, 5, 3]
    reranker = FakeReranker()
    retrieve_evidence(engine, crit, entity_id=1, n=3, k=3, embedder=fake, reranker=reranker)
    assert reranker.documents == [[FIRST, "only the vector leg", SECOND]]


def test_hybrid_fills_from_ordinary_pages_before_furniture(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    login = add_snapshot(engine, 1, "https://example.test/login")
    add_chunks(engine, login, ["hint login"])
    for number, text in enumerate(["vector same"] * 3 + ["vector other"]):
        add_chunks(engine, add_snapshot(engine, 1, f"https://example.test/{number}"), [text])
    for chunk_id in (2, 3, 4, 5):
        set_embedding(engine, chunk_id, [100.0, float(chunk_id)])
    _, crit = _rubric(["hint"])
    fake = FakeEmbedder([1.0, 0.0])
    # The top 2 hold two distinct texts, so nothing deeper is used.
    assert _ids(retrieve_evidence(engine, crit, entity_id=1, n=2, k=2, embedder=fake)) == [2, 1]
    # The top 3 also hold only two: the deeper ordinary chunk goes in, before the login page.
    out = retrieve_evidence(engine, crit, entity_id=1, n=3, k=3, embedder=fake)
    assert _ids(out) == [2, 5, 1]


class _UntouchedEngine:
    """Sentinel engine that fails immediately if any DB interaction is attempted."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"engine.{name} must not be accessed for invalid input")


def test_normalise_text_validates_type() -> None:
    assert normalise_text("") == ""
    assert normalise_text("  A\r\nB\tC  ") == "a b c"
    for bad in (None, 123, True, b"abc", ["abc"]):
        with pytest.raises(ValueError):
            normalise_text(bad)  # type: ignore[arg-type]


def test_build_query_validates_criterion() -> None:
    for bad in (None, "question", {"question": "x"}, 42, object()):
        with pytest.raises(ValueError):
            build_query(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_criterion", [None, "question", {"id": "c"}, 1, object()])
def test_retrieve_evidence_rejects_invalid_criterion_upfront(bad_criterion: object) -> None:
    engine: Engine = _UntouchedEngine()  # type: ignore[assignment]
    embedder = FakeEmbedder([1.0])
    reranker = FakeReranker()
    with pytest.raises(ValueError):
        retrieve_evidence(
            engine,
            bad_criterion,  # type: ignore[arg-type]
            entity_id=1,
            embedder=embedder,
            reranker=reranker,
        )
    assert embedder.calls == []
    assert reranker.queries == []


@pytest.mark.parametrize("bad_entity_id", [0, -1, True, False, 1.5, "1", None])
def test_retrieve_evidence_rejects_invalid_entity_id_upfront(bad_entity_id: object) -> None:
    engine: Engine = _UntouchedEngine()  # type: ignore[assignment]
    _, crit = _rubric()
    embedder = FakeEmbedder([1.0])
    with pytest.raises(ValueError):
        retrieve_evidence(
            engine,
            crit,
            entity_id=bad_entity_id,  # type: ignore[arg-type]
            embedder=embedder,
        )
    assert embedder.calls == []


@pytest.mark.parametrize("bad_n", [0, -1, True, False, 1.5, "1", None])
def test_retrieve_evidence_rejects_invalid_n_upfront(bad_n: object) -> None:
    engine: Engine = _UntouchedEngine()  # type: ignore[assignment]
    _, crit = _rubric()
    embedder = FakeEmbedder([1.0])
    with pytest.raises(ValueError):
        retrieve_evidence(
            engine,
            crit,
            entity_id=1,
            n=bad_n,  # type: ignore[arg-type]
            embedder=embedder,
        )
    assert embedder.calls == []


@pytest.mark.parametrize("bad_k", [0, -1, True, False, 1.5, "24", None, 2])
def test_retrieve_evidence_rejects_invalid_k_upfront(bad_k: object) -> None:
    engine: Engine = _UntouchedEngine()  # type: ignore[assignment]
    _, crit = _rubric()
    embedder = FakeEmbedder([1.0])
    with pytest.raises(ValueError):
        retrieve_evidence(
            engine,
            crit,
            entity_id=1,
            n=3,
            k=bad_k,  # type: ignore[arg-type]
            embedder=embedder,
        )
    assert embedder.calls == []


@pytest.mark.parametrize("bad_model", ["", "   ", "bad\nmodel", "bad\rmodel", 123, True])
@pytest.mark.parametrize("with_embedder", [False, True])
def test_retrieve_evidence_rejects_invalid_model_upfront(
    bad_model: object, with_embedder: bool
) -> None:
    engine: Engine = _UntouchedEngine()  # type: ignore[assignment]
    _, crit = _rubric()
    embedder = FakeEmbedder([1.0]) if with_embedder else None
    with pytest.raises(ValueError):
        retrieve_evidence(
            engine,
            crit,
            entity_id=1,
            embedder=embedder,
            model=bad_model,  # type: ignore[arg-type]
        )
    if embedder is not None:
        assert embedder.calls == []


@pytest.mark.parametrize("bad_model", ["", "   ", "bad\nmodel", "bad\rmodel", 123, None])
def test_retrieve_evidence_rejects_invalid_embedder_model_upfront(bad_model: object) -> None:
    engine: Engine = _UntouchedEngine()  # type: ignore[assignment]
    _, crit = _rubric()
    embedder = FakeEmbedder([1.0], model=bad_model)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        retrieve_evidence(engine, crit, entity_id=1, embedder=embedder)
    assert embedder.calls == []


@pytest.mark.parametrize("bad_index", [True, False, 1.0, "0", None, -1, 4])
def test_reranker_rejects_invalid_hit_index(tmp_path: Path, bad_index: object) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, [f"terms passage {i}" for i in range(4)])
    _, crit = _rubric(["terms"])
    reranker = FixedReranker([RerankHit(index=bad_index, score=0.5)])  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        retrieve_evidence(engine, crit, entity_id=1, n=2, k=4, reranker=reranker)


@pytest.mark.parametrize(
    "bad_score",
    [True, False, float("nan"), float("inf"), float("-inf"), "0.5", None],
)
def test_reranker_rejects_invalid_hit_score(tmp_path: Path, bad_score: object) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, [f"terms passage {i}" for i in range(4)])
    _, crit = _rubric(["terms"])
    reranker = FixedReranker([RerankHit(index=0, score=bad_score)])  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        retrieve_evidence(engine, crit, entity_id=1, n=2, k=4, reranker=reranker)


def test_reranker_accepts_integer_scores(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, 1)
    add_chunks(engine, snap, [f"terms passage {i}" for i in range(3)])
    _, crit = _rubric(["terms"])
    pool_ids = [
        hit.chunk_id for hit in search_chunks(engine, build_query(crit), limit=3, entity_id=1)
    ]
    reranker = FixedReranker([RerankHit(index=0, score=1), RerankHit(index=2, score=5)])
    out = retrieve_evidence(engine, crit, entity_id=1, n=2, k=3, reranker=reranker)
    assert _ids(out) == [pool_ids[2], pool_ids[0]]


@pytest.mark.parametrize("bad_entity_id", [0, -1, True, False, 1.5, "1", None])
def test_carried_evidence_rejects_invalid_entity_id_upfront(bad_entity_id: object) -> None:
    engine: Engine = _UntouchedEngine()  # type: ignore[assignment]
    with pytest.raises(ValueError):
        carried_evidence(engine, bad_entity_id, "public_terms")  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_criterion_id", ["", "   ", "bad\nid", "bad\rid", 123, None])
def test_carried_evidence_rejects_invalid_criterion_id_upfront(bad_criterion_id: object) -> None:
    engine: Engine = _UntouchedEngine()  # type: ignore[assignment]
    with pytest.raises(ValueError):
        carried_evidence(engine, 1, bad_criterion_id)  # type: ignore[arg-type]


@pytest.mark.parametrize("fn", [chunk_labels, chunk_neighbours])
@pytest.mark.parametrize("empty_ids", [[], (), range(0)])
def test_chunk_helpers_empty_valid_sequence_skips_db(fn: object, empty_ids: Sequence[int]) -> None:
    engine: Engine = _UntouchedEngine()  # type: ignore[assignment]
    assert fn(engine, empty_ids) == {}  # type: ignore[operator]


@pytest.mark.parametrize("fn", [chunk_labels, chunk_neighbours])
@pytest.mark.parametrize(
    "bad_ids",
    [
        "",
        "123",
        b"",
        b"123",
        bytearray(b"1"),
        None,
        123,
        {1, 2},
        {1: "a"},
        [0],
        [-1],
        [True],
        [False],
        [1, 0],
        [1, True],
        [1, "2"],
        [1, 1.5],
        [None],
    ],
)
def test_chunk_helpers_reject_invalid_ids_upfront(fn: object, bad_ids: object) -> None:
    engine: Engine = _UntouchedEngine()  # type: ignore[assignment]
    with pytest.raises(ValueError):
        fn(engine, bad_ids)  # type: ignore[operator]


@pytest.mark.parametrize("fn", [chunk_labels, chunk_neighbours])
def test_chunk_helpers_reject_generator_ids_upfront(fn: object) -> None:
    engine: Engine = _UntouchedEngine()  # type: ignore[assignment]
    with pytest.raises(ValueError):
        fn(engine, (i for i in [1, 2]))  # type: ignore[operator]
