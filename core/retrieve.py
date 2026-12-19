"""Evidence retrieval for one entity × criterion (AS-02, AS-06).

Query rule (:func:`build_query`): the criterion's ``retrieval_hints`` in their
declared order, followed by its ``question``, joined with single spaces. BM25
tokenisation then treats repeated terms once (see :mod:`core.keyword_search`).

:func:`retrieve_evidence` has these shapes:

* ``embedder=None`` (default): keyword-only. It runs
  :func:`core.keyword_search.search_chunks` for the entity with ``limit=k``,
  keeps the first ``n`` hits in hit (score) order and loads their texts in one
  query, returning the ``(chunk_id, text)`` pairs that
  :func:`core.assess.extract_criterion` takes.
* ``embedder`` given: hybrid. It embeds the criterion ``question`` once, runs the
  keyword leg on :func:`build_query` and the vector leg
  (:func:`core.vector_search.search_chunks_by_vector`, stored embeddings for
  ``model``) with ``limit=k`` each, fuses them by reciprocal-rank fusion
  (``k_rrf=60``, ties by ``chunk_id`` ascending) and cuts to ``n``.

Site furniture (CR-349): chunks of consent/privacy, login/account and job pages
(:func:`core.links.is_deferred_link`) come after every other matching chunk in both legs
(before the ``k`` cut) and after fusion; they are never dropped. A criterion whose
:func:`build_query` names such a subject (:func:`core.links.names_deferred_subject`) is
exempt: nothing is ranked down for it. A reranker still orders its pool freely.

Function words (IX-06): in the keyword leg, chunks that share only function words ("the", "in")
with the query come after every chunk that shares a content word (before the ``k`` cut, within
the CR-349 order); they are never dropped. The vector leg and the fusion do not use this rule.

With ``reranker`` given, the candidate pool (keyword top-``k``, or fused top-``k``
on the hybrid path) is loaded once and reranked on the criterion ``question``;
the result is returned in reranker order (score descending, ties by
``chunk_id`` ascending) cut to ``n``. An out-of-range hit index raises
``ValueError``.

Distinct text (IX-09): a chunk whose :func:`normalise_text` equals that of a chunk already chosen
is skipped and the next distinct candidate takes the place; the first in the order wins. With a
reranker this holds for the pool it is given. Each leg returns up to ``DEPTH_FACTOR * k`` hits from
its one scan. Hits beyond the top ``k`` are used only when the top ``k`` hold too few distinct
texts; they never change the order of the top ``k``. A distinct match beyond that depth is not
found, so a place can then stay empty.

ARCHITECTURE.md §4 stage 7 targets hybrid retrieval (BM25 on hints + vector on
question) → top-k → reranker → top-n; ``k`` is the reranker's candidate pool.

Unwired by design: the production caller is the later ``landscape assess`` CLI row,
which passes an :class:`~adapters.embedding.Embedder`; until then only tests call
the hybrid path. The ``reranker`` argument is likewise unwired until the later
``landscape assess`` reranker row (AS-09). Scale: inherits the O(entity corpus)
scan of ``search_chunks`` and the vector leg (IX-03/AS-06 residuals); texts
are loaded ``n`` at a time (``k`` with a reranker) until enough distinct ones are found, so a cell
holds at most two such pages of texts and reads at most ``DEPTH_FACTOR * k`` texts per leg
(hybrid: plus the fused top ``k`` once more). One rerank call covers at most ``k`` texts, cut to
``n``.
"""

from __future__ import annotations

import math
import unicodedata
from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from adapters.embedding import Embedder, Reranker
from core.assess import SILENT, ChunkLabel, ChunkNeighbours
from core.assessment_store import AssessmentRow, EvidenceRow
from core.chunk_store import ChunkRow, present_chunk
from core.keyword_search import KeywordHit, search_chunks
from core.links import names_deferred_subject
from core.scope_pack import PRESENCE_NOT_STATED, Criterion
from core.snapshot_store import SnapshotRow, latest_snapshot_ids
from core.vector_search import VectorHit, search_chunks_by_vector

RRF_K: Final = 60
# IX-09: how far each leg looks for distinct texts, as a multiple of ``k`` (480 hits for k=24).
DEPTH_FACTOR: Final = 20
# RETR-735: how many chunks of the last quoted answer are carried into a new assessment.
CARRIED_MAX: Final = 2


def _validate_positive_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def _validate_non_blank_str(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{name} must not contain CR or LF characters")
    return value


def _validate_optional_non_blank_str(name: str, value: object) -> str | None:
    if value is None:
        return None
    return _validate_non_blank_str(name, value)


def _validate_criterion(criterion: object) -> Criterion:
    if not isinstance(criterion, Criterion):
        raise ValueError(f"criterion must be a Criterion, got {type(criterion).__name__}")
    return criterion


def _validate_positive_int_sequence(name: str, values: object) -> list[int]:
    if isinstance(values, (str, bytes, bytearray)) or not isinstance(values, Sequence):
        raise ValueError(f"{name} must be a sequence of integers >= 1")
    return [_validate_positive_int(f"{name} element", item) for item in values]


def normalise_text(text: str) -> str:
    """The form in which two chunk texts count as the same (IX-09): Unicode NFKC, case folded,
    white space collapsed. Nothing fuzzy: another number, word or punctuation mark is another text.

    Callers: :func:`retrieve_evidence`, :func:`carried_evidence`,
    :func:`core.assess_staged.order_evidence` and :func:`core.assess_staged.lost_passage`."""
    if not isinstance(text, str):
        raise ValueError(f"text must be a str, got {type(text).__name__}")
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def build_query(criterion: Criterion) -> str:
    """Return ``retrieval_hints`` then ``question``, joined with single spaces."""
    validated = _validate_criterion(criterion)
    return " ".join([*validated.retrieval_hints, validated.question])


def retrieve_evidence(
    engine: Engine,
    criterion: Criterion,
    *,
    entity_id: int,
    n: int = 6,
    k: int = 24,
    embedder: Embedder | None = None,
    model: str | None = None,
    reranker: Reranker | None = None,
) -> list[tuple[int, str]]:
    """Return up to ``n`` ``(chunk_id, text)`` pairs for ``entity_id``, best first, no text twice.

    With ``embedder`` given, ``model`` selects the stored embedding model
    (default: ``embedder.model``) and both legs are fused by reciprocal-rank
    fusion. Without it, the keyword-only AS-02 path runs and ``model`` is unused.
    With ``reranker`` given, the top-``k`` candidate pool is reranked on the
    criterion ``question`` and cut to ``n``.
    """
    validated_criterion = _validate_criterion(criterion)
    validated_entity_id = _validate_positive_int("entity_id", entity_id)
    validated_n = _validate_positive_int("n", n)
    validated_k = _validate_positive_int("k", k)
    if validated_k < validated_n:
        raise ValueError("k must be at least n")
    validated_model = _validate_optional_non_blank_str("model", model)
    query = build_query(validated_criterion)
    furniture_last = not names_deferred_subject(query)
    depth = validated_k * DEPTH_FACTOR
    wanted = validated_n if reranker is None else validated_k
    if embedder is None:
        hits = search_chunks(
            engine,
            query,
            limit=depth,
            entity_id=validated_entity_id,
            furniture_last=furniture_last,
            function_words_last=True,
        )
        found = _distinct(engine, [hit.chunk_id for hit in hits], wanted)
        return (
            found
            if reranker is None
            else _rerank(validated_criterion, found, reranker=reranker, n=validated_n)
        )

    resolved_model = _validate_non_blank_str(
        "model", validated_model if validated_model is not None else embedder.model
    )
    vectors = embedder.embed([validated_criterion.question])
    if len(vectors) != 1:
        raise ValueError("embedder must return exactly one vector for the question")
    keyword_hits = search_chunks(
        engine,
        query,
        limit=depth,
        entity_id=validated_entity_id,
        furniture_last=furniture_last,
        function_words_last=True,
    )
    vector_hits = search_chunks_by_vector(
        engine,
        vectors[0],
        model=resolved_model,
        limit=depth,
        entity_id=validated_entity_id,
        furniture_last=furniture_last,
    )
    found = _distinct(
        engine, _fuse(keyword_hits[:validated_k], vector_hits[:validated_k], k=validated_k), wanted
    )
    if len(found) < wanted and max(len(keyword_hits), len(vector_hits)) > validated_k:
        found = _distinct(engine, _fuse(keyword_hits, vector_hits, k=validated_k), wanted)
    return (
        found
        if reranker is None
        else _rerank(validated_criterion, found, reranker=reranker, n=validated_n)
    )


def _fuse(keyword: Sequence[KeywordHit], vector: Sequence[VectorHit], *, k: int) -> list[int]:
    """Reciprocal-rank fusion; higher score first, ties by chunk id ascending.

    Chunks in the top ``k`` of a leg are scored on those ranks alone and precede chunks found only
    deeper (IX-09). Hits marked ``furniture`` follow all others, whatever their score (CR-349)."""
    top: dict[int, float] = {}
    deep: dict[int, float] = {}
    furniture: set[int] = set()
    legs: tuple[Sequence[KeywordHit | VectorHit], ...] = (keyword, vector)
    for leg in legs:
        for rank, hit in enumerate(leg, start=1):
            scores = top if rank <= k else deep
            scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + 1.0 / (RRF_K + rank)
            if hit.furniture:
                furniture.add(hit.chunk_id)
    ranked = {**deep, **top}
    return sorted(ranked, key=lambda cid: (cid in furniture, cid not in top, -ranked[cid], cid))


def _distinct(engine: Engine, ids: Sequence[int], wanted: int) -> list[tuple[int, str]]:
    """The first ``wanted`` of ``ids`` whose text is not a repeat, with their texts (IX-09).

    Loads ``wanted`` texts per query and stops as soon as enough distinct ones are found."""
    out: list[tuple[int, str]] = []
    seen: set[str] = set()
    for start in range(0, len(ids), wanted):
        for chunk_id, text in _with_texts(engine, ids[start : start + wanted]):
            key = normalise_text(text)
            if key in seen:
                continue
            seen.add(key)
            out.append((chunk_id, text))
            if len(out) == wanted:
                return out
    return out


def _rerank(
    criterion: Criterion,
    candidates: Sequence[tuple[int, str]],
    *,
    reranker: Reranker,
    n: int,
) -> list[tuple[int, str]]:
    """Rerank the candidate pool on the question, return the top ``n``.

    Hits index into the candidate pool; the result is score descending, ties by
    chunk id ascending. An out-of-range index is a malformed response.
    """
    hits = reranker.rerank(criterion.question, [text for _, text in candidates], top_n=n)
    ranked: list[tuple[float, int, str]] = []
    for hit in hits:
        index = hit.index
        if (
            isinstance(index, bool)
            or not isinstance(index, int)
            or not 0 <= index < len(candidates)
        ):
            raise ValueError(f"reranker hit index {index!r} is out of range")
        score = hit.score
        if (
            isinstance(score, bool)
            or not isinstance(score, (int, float))
            or not math.isfinite(score)
        ):
            raise ValueError(f"reranker hit score must be a finite number, got {score!r}")
        chunk_id, text = candidates[index]
        ranked.append((float(score), chunk_id, text))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [(chunk_id, text) for _, chunk_id, text in ranked[:n]]


def _with_texts(engine: Engine, ids: Sequence[int]) -> list[tuple[int, str]]:
    if not ids:
        return []
    with Session(engine) as session:
        rows = session.execute(sa.select(ChunkRow.id, ChunkRow.text).where(ChunkRow.id.in_(ids)))
        texts = {row.id: row.text for row in rows}
    return [(chunk_id, texts[chunk_id]) for chunk_id in ids]


def carried_evidence(engine: Engine, entity_id: int, criterion_id: str) -> list[tuple[int, str]]:
    """The current chunks with the quotes of the pair's last quoted answer (RETR-735, RETR-740).

    The last quoted answer is the latest assessment that is not silent and has a grounded quote.
    A chunk has a quote when its :func:`normalise_text` contains the quote's. Only chunks that
    :func:`core.keyword_search.search_chunks` can return count: current pages, last parse. In
    quote order, each quote not yet in a chosen chunk adds one: the chunk it was cited from if
    that is still current, else the lowest id. At most :data:`CARRIED_MAX`.

    Scale: one answer's quotes; an indexed cited-chunk lookup runs first, and the streamed
    fallback scan (pages of 500) runs only for unresolved quotes and exits once all are matched.
    Production callers: ``landscape assess --staged --carry-evidence`` (``app/cli.py``) and
    :func:`core.assess_staged.lost_passage`.
    """
    validated_entity_id = _validate_positive_int("entity_id", entity_id)
    validated_criterion_id = _validate_non_blank_str("criterion_id", criterion_id)
    a = AssessmentRow
    grounded = sa.exists().where(EvidenceRow.assessment_id == a.id, EvidenceRow.grounded)
    last = (
        sa.select(a.id)
        .where(
            a.entity_id == validated_entity_id,
            a.criterion_id == validated_criterion_id,
            a.route_kind != "silent",
            a.status.not_in([SILENT, PRESENCE_NOT_STATED]),
            grounded,
        )
        .order_by(a.created_at.desc(), a.id.desc())
        .limit(1)
    )
    with Session(engine) as session:
        rows = session.execute(
            sa.select(EvidenceRow.chunk_id, EvidenceRow.quote)
            .where(EvidenceRow.assessment_id == last.scalar_subquery(), EvidenceRow.grounded)
            .order_by(EvidenceRow.id)
        ).all()
        quotes = [(row.chunk_id, normalise_text(row.quote)) for row in rows]
        quotes = [(cited, quote) for cited, quote in quotes if quote]
        if not quotes:
            return []
        found: dict[int, tuple[int, str, str]] = {}  # place in ``quotes`` -> (id, text, key)
        cited_ids = {cited for cited, _ in quotes if cited is not None}
        if cited_ids:
            fast_stmt = sa.select(ChunkRow.id, ChunkRow.text).where(
                ChunkRow.id.in_(cited_ids),
                ChunkRow.snapshot_id.in_(latest_snapshot_ids(validated_entity_id)),
                present_chunk(),
            )
            cited_chunks = {
                chunk_id: (text, normalise_text(text))
                for chunk_id, text in session.execute(fast_stmt)
            }
            for place, (cited, quote) in enumerate(quotes):
                if cited in cited_chunks:
                    text, key = cited_chunks[cited]
                    if quote in key:
                        found[place] = (cited, text, key)
        unresolved = [place for place in range(len(quotes)) if place not in found]
        if unresolved:
            stmt = (
                sa.select(ChunkRow.id, ChunkRow.text)
                .where(
                    ChunkRow.snapshot_id.in_(latest_snapshot_ids(validated_entity_id)),
                    present_chunk(),
                )
                .order_by(ChunkRow.id)
                .execution_options(yield_per=500)
            )
            result = session.execute(stmt)
            try:
                for chunk_id, text in result:
                    key = normalise_text(text)
                    still: list[int] = []
                    for place in unresolved:
                        if quotes[place][1] in key:
                            found[place] = (chunk_id, text, key)
                        else:
                            still.append(place)
                    unresolved = still
                    if not unresolved:
                        break
            finally:
                result.close()
    out: list[tuple[int, str]] = []
    keys: list[str] = []
    for place, (_, quote) in enumerate(quotes):
        if place not in found or any(quote in key for key in keys):
            continue
        chunk_id, text, key = found[place]
        out.append((chunk_id, text))
        keys.append(key)
        if len(out) == CARRIED_MAX:
            break
    return out


def chunk_labels(engine: Engine, ids: Sequence[int]) -> dict[int, ChunkLabel]:
    """Heading path and snapshot ``final_url`` per chunk id for prompt labels (EQ-02,
    EQ-03 rank 4), and its place on the page (COREQ-783); one query joining chunk to snapshot,
    empty for no ids."""
    validated_ids = _validate_positive_int_sequence("ids", ids)
    if not validated_ids:
        return {}
    with Session(engine) as session:
        rows = session.execute(
            sa.select(
                ChunkRow.id,
                ChunkRow.heading_path,
                ChunkRow.snapshot_id,
                ChunkRow.seq,
                SnapshotRow.final_url,
            )
            .outerjoin(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
            .where(ChunkRow.id.in_(validated_ids))
        )
        return {
            row.id: ChunkLabel(
                tuple(row.heading_path or ()), row.final_url or None, (row.snapshot_id, row.seq)
            )
            for row in rows
        }


def chunk_neighbours(engine: Engine, ids: Sequence[int]) -> dict[int, ChunkNeighbours]:
    """Same-snapshot ``seq-1``/``seq+1`` chunk per id as ``(chunk_id, text)`` (EQ-03 rank 4).

    One self-join query over ``ids`` (at most two neighbour rows each); a chunk at a snapshot
    edge has ``None`` on that side; ids not found are absent; empty for no ids. Production
    caller: ``landscape assess --neighbours`` (``app/cli.py``)."""
    validated_ids = _validate_positive_int_sequence("ids", ids)
    if not validated_ids:
        return {}
    base = sa.orm.aliased(ChunkRow)
    near = sa.orm.aliased(ChunkRow)
    stmt = (
        sa.select(base.id, base.seq, near.id.label("nid"), near.seq.label("nseq"), near.text)
        .join(
            near,
            sa.and_(
                near.snapshot_id == base.snapshot_id,
                near.seq.in_([base.seq - 1, base.seq + 1]),
                present_chunk(near),
            ),
        )
        .where(base.id.in_(validated_ids), present_chunk(base))
    )
    found: dict[int, dict[str, tuple[int, str]]] = {}
    with Session(engine) as session:
        for row in session.execute(stmt):
            side = "before" if row.nseq < row.seq else "after"
            found.setdefault(row.id, {})[side] = (row.nid, row.text)
    return {
        cid: ChunkNeighbours(found.get(cid, {}).get("before"), found.get(cid, {}).get("after"))
        for cid in validated_ids
        if cid in found
    }
