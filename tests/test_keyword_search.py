"""Tests for portable BM25 keyword search over stored chunks (IX-03). Offline, SQLite."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session

from core.chunk_store import store_chunks
from core.chunking import Chunk
from core.keyword_search import FUNCTION_WORDS, KeywordHit, search_chunks, tokenize
from core.runs import create_all
from core.snapshot_store import SnapshotRow


def make_engine(tmp_path: Path) -> Engine:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'ks.db'}")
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


def add_chunks(
    engine: Engine,
    snapshot_id: int,
    texts: list[str],
    headings: list[tuple[str, ...]] | None = None,
) -> None:
    paths = headings or [() for _ in texts]
    chunks = [
        Chunk(seq=i, text=t, page=None, heading_path=h, char_start=0, char_end=len(t))
        for i, (t, h) in enumerate(zip(texts, paths, strict=True))
    ]
    store_chunks(engine, snapshot_id, chunks)


def test_tokenize_casefold_non_ascii_digits() -> None:
    assert tokenize("Straße MÜNCHEN, item-42 ok!") == ["strasse", "münchen", "item", "42", "ok"]
    assert tokenize("   ...  ") == []


def test_hand_computed_bm25_three_docs(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, None)
    add_chunks(engine, snap, ["apple banana", "apple apple cherry", "cherry date"])
    hits = search_chunks(engine, "Apple apple")  # repeated term counts once

    idf = math.log(1 + (3 - 2 + 0.5) / (2 + 0.5))
    avgdl = 7 / 3

    def term(tf: int, dl: int) -> float:
        return idf * tf * 2.2 / (tf + 1.2 * (1 - 0.75 + 0.75 * dl / avgdl))

    assert [h.seq for h in hits] == [1, 0]
    assert hits[0].score == pytest.approx(term(2, 3), abs=1e-9)
    assert hits[1].score == pytest.approx(term(1, 2), abs=1e-9)
    assert hits[0].snapshot_id == snap
    assert hits[0].heading_path == ()
    assert isinstance(hits[0], KeywordHit)


def test_entity_filter_restricts_corpus_and_stats(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    a = add_snapshot(engine, 1)
    b = add_snapshot(engine, 2)
    add_chunks(engine, a, ["widget alpha", "gamma beta"])
    add_chunks(engine, b, ["widget widget", "widget omega"])
    hits = search_chunks(engine, "widget", entity_id=1)
    assert [h.snapshot_id for h in hits] == [a]
    # corpus of entity 1: N=2, df=1, avgdl=2
    idf = math.log(1 + (2 - 1 + 0.5) / 1.5)
    assert hits[0].score == pytest.approx(idf * 2.2 / (1 + 1.2), abs=1e-9)
    assert search_chunks(engine, "widget", entity_id=99) == []


def test_tie_order_by_chunk_id_and_limit(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, None)
    add_chunks(engine, snap, ["same words", "other thing", "same words", "same words"])
    hits = search_chunks(engine, "same")
    ids = [h.chunk_id for h in hits]
    assert ids == sorted(ids) and len(ids) == 3
    assert [h.chunk_id for h in search_chunks(engine, "same", limit=2)] == ids[:2]


def test_empty_queries_and_corpus(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    assert search_chunks(engine, "anything") == []
    snap = add_snapshot(engine, None)
    add_chunks(engine, snap, ["neutral text"])
    assert search_chunks(engine, "") == []
    assert search_chunks(engine, "   ") == []
    assert search_chunks(engine, "!!! ---") == []
    assert search_chunks(engine, "missing") == []


def test_invalid_arguments(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    with pytest.raises(ValueError):
        search_chunks(engine, "x", limit=0)
    with pytest.raises(ValueError):
        search_chunks(engine, "x", batch_size=0)


def test_paging_batch_sizes_agree(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    a = add_snapshot(engine, 1)
    b = add_snapshot(engine, 2)
    texts = [f"term{i % 3} common filler {'extra ' * (i % 4)}" for i in range(11)]
    add_chunks(engine, a, texts)
    add_chunks(engine, b, texts[:5])
    for entity in (None, 1):
        results = [
            search_chunks(engine, "common term1 extra", limit=4, entity_id=entity, batch_size=n)
            for n in (1, 2, 500)
        ]
        assert results[0] == results[1] == results[2]
        assert len(results[0]) == 4


# EQ-02 rank 3: heading path words count as chunk words
def test_heading_path_words_match_and_count_in_length(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    snap = add_snapshot(engine, None)
    add_chunks(
        engine,
        snap,
        ["plain body words", "other text here"],
        [("Pricing", "Fees"), ()],
    )
    hits = search_chunks(engine, "fees")
    assert [h.seq for h in hits] == [0]
    assert hits[0].heading_path == ("Pricing", "Fees")
    # doc 0 has 3 text + 2 heading tokens; doc 1 has 3; avgdl = 8 / 2
    idf = math.log(1 + (2 - 1 + 0.5) / 1.5)
    norm = 1.2 * (1 - 0.75 + 0.75 * 5 / 4)
    assert hits[0].score == pytest.approx(idf * 2.2 / (1 + norm), abs=1e-9)


# CR-349: consent, login and job pages last, on request
def _furniture_corpus(engine: Engine) -> None:
    """Three high-scoring chunks on furniture pages (lowest ids), then two ordinary ones."""
    consent = add_snapshot(engine, 1, "https://example.test/privacy-policy")
    login = add_snapshot(engine, 1, "https://example.test/login")
    service = add_snapshot(engine, 1, "https://example.test/services")
    add_chunks(engine, consent, ["widget widget widget", "widget widget"])
    add_chunks(engine, login, ["widget widget widget"])
    add_chunks(engine, service, ["widget and other long words", "widget and some more long words"])


def test_furniture_last_orders_before_the_limit_cut(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    _furniture_corpus(engine)
    for size in (1, 2, 500):

        def ids(limit: int, size: int = size) -> list[int]:
            hits = search_chunks(
                engine, "widget", limit=limit, entity_id=1, batch_size=size, furniture_last=True
            )
            return [h.chunk_id for h in hits]

        # Ordinary by score, then furniture by score; 1 and 3 tie and break by id.
        assert ids(10) == [4, 5, 1, 3, 2]
        assert [ids(n) for n in (1, 2, 3)] == [[4], [4, 5], [4, 5, 1]]


def test_furniture_last_changes_order_only(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    _furniture_corpus(engine)
    default = search_chunks(engine, "widget", entity_id=1)
    assert [h.chunk_id for h in default] == [1, 3, 2, 4, 5]
    assert default == search_chunks(engine, "widget", entity_id=1, furniture_last=False)
    last = search_chunks(engine, "widget", entity_id=1, furniture_last=True)
    assert {h.chunk_id: h.score for h in last} == {h.chunk_id: h.score for h in default}
    assert {h.chunk_id for h in last if h.furniture} == {1, 2, 3}
    assert not any(h.furniture for h in default)


def test_furniture_last_with_only_furniture_and_empty_url(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    jobs = add_snapshot(engine, 1, "https://example.test/careers")
    add_chunks(engine, jobs, ["widget other", "widget widget"])
    hits = search_chunks(engine, "widget", entity_id=1, furniture_last=True)
    assert [h.chunk_id for h in hits] == [2, 1]
    # A page without a URL is ordinary.
    add_chunks(engine, add_snapshot(engine, 1, ""), ["widget and other long words"])
    hits = search_chunks(engine, "widget", entity_id=1, furniture_last=True)
    assert [h.chunk_id for h in hits] == [3, 2, 1]


def test_furniture_last_adds_no_query(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    _furniture_corpus(engine)
    statements: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    search_chunks(engine, "widget", entity_id=1)
    default = len(statements)
    search_chunks(engine, "widget", entity_id=1, furniture_last=True)
    assert len(statements) == 2 * default


# IX-06: chunks that match only function words last, on request
def _ids(hits: list[KeywordHit]) -> list[int]:
    return [h.chunk_id for h in hits]


def _function_word_corpus(engine: Engine) -> None:
    """Chunks 1, 2 and 4 match only function words of ``QUERY``; 3 and 5 match ``widget``."""
    page = add_snapshot(engine, 1)
    add_chunks(
        engine,
        page,
        [
            "in other long words",
            "does the in does the in",
            "widget among several other long words",
            "in other long words",
            "widget widget",
            "nothing shared",
        ],
    )


QUERY = "Does the widget work in"


def test_function_words_last_puts_one_content_word_before_many_function_words(
    tmp_path: Path,
) -> None:
    engine = make_engine(tmp_path)
    _function_word_corpus(engine)
    assert _ids(search_chunks(engine, QUERY, entity_id=1))[0] == 2
    for size in (1, 2, 500):
        for limit in (1, 2, 3, 4, 5, 10):
            hits = search_chunks(
                engine,
                QUERY,
                limit=limit,
                entity_id=1,
                batch_size=size,
                function_words_last=True,
            )
            # Content by score, then function-only by score; 1 and 4 tie and break by id.
            assert _ids(hits) == [5, 3, 2, 1, 4][:limit]


def test_function_words_last_scores_content_terms_only(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    add_chunks(
        engine, add_snapshot(engine, 1), ["the widget in the box", "the box", "widget", "other"]
    )
    hits = search_chunks(engine, "the widget in", entity_id=1, function_words_last=True)
    scores = {h.chunk_id: h.score for h in hits}
    content = {h.chunk_id: h.score for h in search_chunks(engine, "widget", entity_id=1)}
    function = {h.chunk_id: h.score for h in search_chunks(engine, "the in", entity_id=1)}
    assert scores == {**content, 2: function[2]}


def test_function_words_last_with_furniture_last_gives_four_tiers(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    consent = add_snapshot(engine, 1, "https://example.test/privacy-policy")
    service = add_snapshot(engine, 1, "https://example.test/services")
    add_chunks(engine, consent, ["the in the in", "widget widget"])
    add_chunks(engine, service, ["the in other words", "widget and several other long words"])

    def ids(limit: int, size: int) -> list[int]:
        return _ids(
            search_chunks(
                engine,
                "the widget in",
                limit=limit,
                entity_id=1,
                batch_size=size,
                furniture_last=True,
                function_words_last=True,
            )
        )

    for size in (1, 3, 500):
        assert [ids(n, size) for n in (1, 2, 3, 4)] == [[4], [4, 3], [4, 3, 2], [4, 3, 2, 1]]


@pytest.mark.parametrize("word", ["IT", "WHO", "CAN"])
def test_function_word_in_capitals_is_a_content_word(tmp_path: Path, word: str) -> None:
    engine = make_engine(tmp_path)
    low = word.lower()
    add_chunks(engine, add_snapshot(engine, 1), ["the the the", f"{low} and other long words"])

    def ids(query: str) -> list[int]:
        return _ids(search_chunks(engine, query, entity_id=1, function_words_last=True))

    # In capitals the word is content, also when the query repeats it in lower case.
    assert ids(f"the {word} widget") == ids(f"{low} the {word}-widget") == [2, 1]
    # Lower case or title case: both chunks match function words only, so score decides.
    assert ids(f"the {low} widget") == ids(f"the {word.title()} widget") == [1, 2]


def test_single_capital_letter_stays_a_function_word(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    add_chunks(engine, add_snapshot(engine, 1), ["a a a", "widget and other long words"])
    hits = search_chunks(engine, "A widget", entity_id=1, function_words_last=True)
    assert _ids(hits) == [2, 1]


@pytest.mark.parametrize(
    "query",
    ["does the in", "widget words", "the missing in"],
    ids=["function words only", "no function word", "content word not in corpus"],
)
def test_function_words_last_keeps_order_and_scores(tmp_path: Path, query: str) -> None:
    engine = make_engine(tmp_path)
    _function_word_corpus(engine)
    default = search_chunks(engine, query, entity_id=1)
    assert default
    assert search_chunks(engine, query, entity_id=1, function_words_last=True) == default


def test_function_words_last_is_off_by_default(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    _function_word_corpus(engine)
    default = search_chunks(engine, QUERY, entity_id=1)
    assert default == search_chunks(engine, QUERY, entity_id=1, function_words_last=False)
    assert [h.score for h in default] == sorted((h.score for h in default), reverse=True)
    assert default != search_chunks(engine, QUERY, entity_id=1, function_words_last=True)


def test_function_word_list_is_casefolded_and_leaves_content_words_out() -> None:
    assert all(tokenize(word) == [word] for word in FUNCTION_WORDS)
    assert {"the", "it", "does", "in", "and", "which"} <= FUNCTION_WORDS
    assert not FUNCTION_WORDS & {"own", "new", "public", "provider", "mine", "need", "use"}


def test_function_words_last_adds_no_query(tmp_path: Path) -> None:
    engine = make_engine(tmp_path)
    _function_word_corpus(engine)
    statements: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    search_chunks(engine, QUERY, entity_id=1)
    default = len(statements)
    search_chunks(engine, QUERY, entity_id=1, function_words_last=True)
    assert len(statements) == 2 * default


class _UntouchedEngine:
    """Sentinel engine that fails if any attribute is accessed."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"engine should not be touched before validation ({name})")


@pytest.mark.parametrize("bad_text", [None, 123, 1.5, True, False, b"abc", ["a"]])
def test_tokenize_rejects_non_str(bad_text: object) -> None:
    with pytest.raises(ValueError):
        tokenize(bad_text)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("query", "kwargs"),
    [
        (None, {}),
        (123, {}),
        (True, {}),
        (b"widget", {}),
        (["widget"], {}),
        ("x", {"limit": 0}),
        ("x", {"limit": -1}),
        ("x", {"limit": True}),
        ("x", {"limit": False}),
        ("x", {"limit": 1.5}),
        ("x", {"limit": "1"}),
        ("x", {"limit": None}),
        ("x", {"batch_size": 0}),
        ("x", {"batch_size": -5}),
        ("x", {"batch_size": True}),
        ("x", {"batch_size": False}),
        ("x", {"batch_size": 2.0}),
        ("x", {"batch_size": "10"}),
        ("x", {"batch_size": None}),
        ("x", {"entity_id": 0}),
        ("x", {"entity_id": -1}),
        ("x", {"entity_id": True}),
        ("x", {"entity_id": False}),
        ("x", {"entity_id": 1.5}),
        ("x", {"entity_id": "1"}),
        ("x", {"furniture_last": 0}),
        ("x", {"furniture_last": 1}),
        ("x", {"furniture_last": "true"}),
        ("x", {"furniture_last": None}),
        ("x", {"function_words_last": 0}),
        ("x", {"function_words_last": 1}),
        ("x", {"function_words_last": "false"}),
        ("x", {"function_words_last": None}),
    ],
)
def test_search_chunks_validates_upfront_before_touching_engine(
    monkeypatch: pytest.MonkeyPatch, query: object, kwargs: dict[str, object]
) -> None:
    import core.keyword_search as keyword_search

    def _forbid_session(*args: object, **kw: object) -> object:
        raise AssertionError("Session should not be opened before validation")

    monkeypatch.setattr(keyword_search, "Session", _forbid_session)
    with pytest.raises(ValueError):
        search_chunks(_UntouchedEngine(), query, **kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize("empty_query", ["", "   ", "!!! ---"])
@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0},
        {"limit": True},
        {"batch_size": 0},
        {"batch_size": False},
        {"entity_id": 0},
        {"entity_id": -2},
        {"entity_id": True},
        {"entity_id": "1"},
        {"furniture_last": 1},
        {"furniture_last": None},
        {"function_words_last": 0},
        {"function_words_last": "yes"},
    ],
)
def test_search_chunks_validates_before_empty_query_early_return(
    monkeypatch: pytest.MonkeyPatch, empty_query: str, kwargs: dict[str, object]
) -> None:
    import core.keyword_search as keyword_search

    def _forbid_session(*args: object, **kw: object) -> object:
        raise AssertionError("Session should not be opened before validation")

    monkeypatch.setattr(keyword_search, "Session", _forbid_session)
    with pytest.raises(ValueError):
        search_chunks(_UntouchedEngine(), empty_query, **kwargs)  # type: ignore[arg-type]
