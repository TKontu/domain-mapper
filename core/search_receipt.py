"""Search receipt for silent cells (CE-01): what was read before a cell was left ``not_stated``.

Read-only. For each silent assessment, from fields already stored:

* ``pages_read``, ``last_fetched``, ``source_kinds``, ``chunks_total``: the entity's current
  snapshots (:func:`core.snapshot_store.latest_snapshot_ids`) and their chunks.
* ``retrieved``: ``assessment_retrieval`` rows of the assessment; ``packed`` is ``retrieved``
  minus ``omitted_chunks``, ``None`` when ``omitted_chunks`` is not stored.
* ``hints``: the criterion's ``retrieval_hints``; ``hint_present``: any hint occurs on a current
  page under the whole-token rule (:func:`core.binary_review.hint_present`).
* ``question_asked``: false when the cell was gated before the criterion question was put
  (:data:`core.binary_review.GATED_REASONS`).
* ``abstain_reason``, ``run_id`` and ``run_date`` (the run's start).

Only the entity's own stored pages are read; no public register is checked. The receipt ``text``
says so and differs by ``question_asked``.

Scale: assessment ids are queried in batches of :data:`BATCH`; each entity's pages are read once
per batch, one page's chunk text at a time. Production caller: ``app.cli.run_export`` (the JSON
``receipt`` key is what the mosaic entity page shows).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from core.assessment_store import AssessmentRetrievalRow, AssessmentRow, not_merged
from core.binary_review import GATED_REASONS, hint_present, norm
from core.chunk_store import ChunkRow, present_chunk
from core.runs import Run
from core.snapshot_store import SnapshotRow, latest_snapshot_ids

BATCH: Final = 500
_SCOPE_NOTE: Final = "Only the entity's own pages were read; registers were not checked."


@dataclass(frozen=True)
class Receipt:
    pages_read: int
    last_fetched: str | None
    source_kinds: list[str]
    chunks_total: int
    retrieved: int
    packed: int | None
    hints: list[str]
    hint_present: bool
    question_asked: bool
    abstain_reason: str | None
    run_id: int
    run_date: str | None
    text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def receipt_text(question_asked: bool, pages_read: int) -> str:
    """Plain-language receipt line; differs by ``question_asked``."""
    pages = f"{pages_read} page{'' if pages_read == 1 else 's'}"
    if question_asked:
        head = f"Searched {pages}; the question was not answered."
    else:
        head = (
            f"The offering this question depends on was not found on {pages}; "
            "the question was not asked."
        )
    return f"{head} {_SCOPE_NOTE}"


@dataclass
class _Pages:
    count: int
    last: datetime | None
    kinds: list[str]
    chunks: int
    found: set[str]  # criterion ids with a hint on some current page


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _entity_pages(
    conn: Connection, entity_id: int, hints: Mapping[str, Sequence[str]], criteria: set[str]
) -> _Pages:
    sids = list(conn.execute(latest_snapshot_ids(entity_id)).scalars())
    pages = _Pages(0, None, [], 0, set())
    kinds: set[str] = set()
    for sid in sids:
        fetched, kind = conn.execute(
            sa.select(SnapshotRow.fetched_at, SnapshotRow.source_kind).where(SnapshotRow.id == sid)
        ).one()
        texts = list(
            conn.execute(
                sa.select(ChunkRow.text)
                .where(ChunkRow.snapshot_id == sid, present_chunk())
                .order_by(ChunkRow.seq)
            ).scalars()
        )
        pages.count += 1
        pages.chunks += len(texts)
        kinds.add(str(kind))
        if fetched is not None and (pages.last is None or fetched > pages.last):
            pages.last = fetched
        normed = norm(" ".join(texts))
        for crit in criteria - pages.found:
            if hint_present(hints.get(crit, ()), normed):
                pages.found.add(crit)
    pages.kinds = sorted(kinds)
    return pages


def search_receipts(
    conn: Connection, assessment_ids: Sequence[int], hints: Mapping[str, Sequence[str]]
) -> dict[int, Receipt]:
    """Receipt per assessment id (missing ids are absent); ``hints`` maps criterion id to hints.

    One query set per <= :data:`BATCH` ids; empty input returns ``{}`` without querying.
    """
    ids = list(assessment_ids)
    out: dict[int, Receipt] = {}
    retrieved_n = (
        sa.select(sa.func.count())
        .select_from(AssessmentRetrievalRow)
        .where(AssessmentRetrievalRow.assessment_id == AssessmentRow.id)
        .scalar_subquery()
    )
    for start in range(0, len(ids), BATCH):
        rows = conn.execute(
            sa.select(
                AssessmentRow.id,
                AssessmentRow.entity_id,
                AssessmentRow.criterion_id,
                AssessmentRow.abstain_reason,
                AssessmentRow.omitted_chunks,
                AssessmentRow.run_id,
                Run.started_at,
                retrieved_n,
            )
            .join(Run, Run.id == AssessmentRow.run_id, isouter=True)
            .where(
                AssessmentRow.id.in_(ids[start : start + BATCH]),
                not_merged(AssessmentRow.entity_id),
            )
        ).all()
        by_entity: dict[int, set[str]] = {}
        for r in rows:
            by_entity.setdefault(int(r.entity_id), set()).add(str(r.criterion_id))
        pages = {e: _entity_pages(conn, e, hints, crits) for e, crits in by_entity.items()}
        for r in rows:
            p = pages[int(r.entity_id)]
            retrieved = int(r[7])
            asked = r.abstain_reason not in GATED_REASONS
            out[int(r.id)] = Receipt(
                pages_read=p.count,
                last_fetched=_iso(p.last),
                source_kinds=p.kinds,
                chunks_total=p.chunks,
                retrieved=retrieved,
                packed=None if r.omitted_chunks is None else retrieved - int(r.omitted_chunks),
                hints=list(hints.get(str(r.criterion_id), ())),
                hint_present=str(r.criterion_id) in p.found,
                question_asked=asked,
                abstain_reason=r.abstain_reason,
                run_id=int(r.run_id),
                run_date=_iso(r.started_at),
                text=receipt_text(asked, p.count),
            )
    return out
