"""Portable Okapi BM25 keyword search over stored ``chunk`` rows (IX-03).

* :func:`tokenize` casefolds and splits into maximal runs of ``str.isalnum``
  characters; no stemming, and no word is left out.
* A chunk's document is its heading path words followed by its text words (EQ-02), in
  both passes, so df, avgdl and scoring use the same length.
* :func:`search_chunks` scores with BM25 (k1=1.2, b=0.75) over the corpus of all
  chunks of the latest snapshot per page (EQ-03 rank 2, ``latest_snapshot_ids``),
  optionally only snapshots with ``entity_id``; N, df and avgdl use that corpus. IDF is
  ``ln(1 + (N - df + 0.5) / (df + 0.5))``; repeated query terms count once.
* Two keyset passes over ``chunk.id`` ascending, ``batch_size`` rows per page:
  pass 1 gathers N, total length and df of query terms; pass 2 scores and keeps
  a heap of size ``limit``. Memory is one batch plus the heap; dialect-independent.
* ``furniture_last`` (CR-349) orders chunks of consent, login and job pages
  (``is_deferred_link`` of the snapshot's ``final_url``) after all others, before the ``limit``
  cut; scores and corpus are unchanged. Off by default; evidence retrieval turns it on.
* ``function_words_last`` (IX-06) scores a chunk that matches a content term of the query on
  content terms only, and orders chunks that match only :data:`FUNCTION_WORDS` after those,
  before the ``limit`` cut; they are never dropped. A listed word that the query writes in
  capitals ("IT") is a content term. With ``furniture_last`` the furniture order comes first.
  The corpus, df and avgdl are unchanged. Off by default; evidence retrieval turns it on.
* Residual: full scan per query (O(corpus)); a Postgres full-text index is later work.
"""

from __future__ import annotations

import heapq
import math
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session, aliased

from core.chunk_store import ChunkRow, present_chunk
from core.links import is_deferred_link
from core.snapshot_store import SnapshotRow, latest_snapshot_ids

K1: Final = 1.2
B: Final = 0.75
DEFAULT_BATCH_SIZE: Final = 500
# English function words (IX-06), casefolded. Closed word classes only: no nouns, adjectives or
# main verbs. Words with a common content sense ("mine", "need", "like", "inside") are left out.
FUNCTION_WORDS: Final[frozenset[str]] = frozenset(
    (
        # articles
        "a an the "
        # pronouns
        "i me my myself we us our ours ourselves you your yours yourself yourselves "
        "he him his himself she her hers herself it its itself "
        "they them their theirs themselves this that these those "
        # auxiliaries
        "am is are was were be been being do does did have has had having "
        "can could may might must shall should will would "
        # prepositions
        "about above across after against along among around as at before behind below between "
        "beyond by down during for from in into of off on onto out over per through throughout "
        "to toward towards under until up upon via with within without "
        # conjunctions
        "and or but nor if because although though while whereas unless whether since so than "
        # question words
        "who whom whose what which when where why how"
    ).split()
)


@dataclass(frozen=True)
class KeywordHit:
    chunk_id: int
    snapshot_id: int
    seq: int
    score: float
    heading_path: tuple[str, ...]
    furniture: bool = False  # set only with ``furniture_last``


def tokenize(text: str) -> list[str]:
    """Casefold ``text`` and return maximal runs of alphanumeric characters."""
    if not isinstance(text, str):
        raise ValueError("text must be a str")
    tokens: list[str] = []
    current: list[str] = []
    for ch in text.casefold():
        if ch.isalnum():
            current.append(ch)
        elif current:
            tokens.append("".join(current))
            current.clear()
    if current:
        tokens.append("".join(current))
    return tokens


def _function_terms(query: str) -> set[str]:
    """Query terms on :data:`FUNCTION_WORDS`, except words the query writes in capitals.

    Capitals means two or more letters, all upper case ("IT"); one such use is enough."""
    words = "".join(ch if ch.isalnum() else " " for ch in query).split()
    capitals = {word.casefold() for word in words if len(word) > 1 and word.isupper()}
    return (set(tokenize(query)) & FUNCTION_WORDS) - capitals


def search_chunks(
    engine: Engine,
    query: str,
    *,
    limit: int = 10,
    entity_id: int | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    furniture_last: bool = False,
    function_words_last: bool = False,
) -> list[KeywordHit]:
    """Return up to ``limit`` chunks with BM25 score > 0, score desc then chunk_id asc.

    With ``furniture_last``, consent, login and job pages follow all other pages (CR-349).
    With ``function_words_last``, chunks that match only function words of the query follow
    chunks that match a content term, which are scored on content terms only (IX-06); score
    order then holds within each group."""
    if not isinstance(query, str):
        raise ValueError("query must be a str")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be at least 1")
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    if entity_id is not None and (
        isinstance(entity_id, bool) or not isinstance(entity_id, int) or entity_id < 1
    ):
        raise ValueError("entity_id must be None or an integer >= 1")
    if not isinstance(furniture_last, bool):
        raise ValueError("furniture_last must be a bool")
    if not isinstance(function_words_last, bool):
        raise ValueError("function_words_last must be a bool")
    terms = set(tokenize(query))
    if not terms:
        return []

    n_docs = 0
    total_len = 0
    df: Counter[str] = Counter()
    with Session(engine) as session:
        for page in _pages(session, entity_id, batch_size):
            for row in page:
                tokens = _doc_tokens(row)
                n_docs += 1
                total_len += len(tokens)
                df.update(terms.intersection(tokens))
        if n_docs == 0 or not df:
            return []
        avgdl = total_len / n_docs
        idf = {t: math.log(1 + (n_docs - d + 0.5) / (d + 0.5)) for t, d in df.items()}

        function = _function_terms(query) if function_words_last else set()
        content_idf = {t: w for t, w in idf.items() if t not in function}
        function_idf = {t: w for t, w in idf.items() if t in function}

        heap: list[tuple[bool, bool, float, int, KeywordHit]] = []
        for page in _pages(session, entity_id, batch_size, with_url=furniture_last):
            for row in page:
                tokens = _doc_tokens(row)
                score = _score(tokens, content_idf, avgdl)
                has_content = score > 0
                if not has_content and function_idf:
                    score = _score(tokens, function_idf, avgdl)
                if score <= 0:
                    continue
                hit = KeywordHit(
                    chunk_id=row.id,
                    snapshot_id=row.snapshot_id,
                    seq=row.seq,
                    score=score,
                    heading_path=tuple(row.heading_path or ()),
                    furniture=furniture_last and is_deferred_link(row.final_url),
                )
                # Min-heap on (ordinary page, content match, score, -id): the root is the worst hit.
                item = (not hit.furniture, has_content, score, -row.id, hit)
                if len(heap) < limit:
                    heapq.heappush(heap, item)
                elif item[:4] > heap[0][:4]:
                    heapq.heapreplace(heap, item)
    return [item[4] for item in sorted(heap, key=lambda item: item[:4], reverse=True)]


def _doc_tokens(row: Any) -> list[str]:
    """Heading path words plus text words (EQ-02); one definition for both passes."""
    return tokenize(" ".join(row.heading_path or ())) + tokenize(row.text)


def _score(tokens: Sequence[str], idf: dict[str, float], avgdl: float) -> float:
    if not tokens:
        return 0.0
    tf = Counter(t for t in tokens if t in idf)
    norm = K1 * (1 - B + B * len(tokens) / avgdl)
    return sum(idf[t] * f * (K1 + 1) / (f + norm) for t, f in tf.items())


def _pages(
    session: Session, entity_id: int | None, batch_size: int, *, with_url: bool = False
) -> Iterator[Sequence[Any]]:
    stmt = sa.select(
        ChunkRow.id, ChunkRow.snapshot_id, ChunkRow.seq, ChunkRow.text, ChunkRow.heading_path
    )
    # EQ-03 rank 2: only chunks of the latest snapshot per page (and entity, if given).
    stmt = stmt.where(ChunkRow.snapshot_id.in_(latest_snapshot_ids(entity_id)), present_chunk())
    if with_url:  # aliased, so the subquery above does not correlate to this join
        page_of = aliased(SnapshotRow)
        stmt = stmt.add_columns(page_of.final_url).join(page_of, page_of.id == ChunkRow.snapshot_id)
    last_id = 0
    while True:
        page = session.execute(
            stmt.where(ChunkRow.id > last_id).order_by(ChunkRow.id).limit(batch_size)
        ).fetchall()
        if not page:
            return
        yield page
        last_id = page[-1].id
