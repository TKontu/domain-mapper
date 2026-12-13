"""Per-URL snapshot comparison of one entity across two crawl runs (SD-01).

ARCHITECTURE §4 "Re-crawl": only changed snapshots should trigger re-assessment. This module is
the read-only first slice: for one entity it takes the latest snapshot per URL in each of two
runs (latest by ``fetched_at``, then ``id``) and classifies every URL as ``changed``,
``unchanged``, ``added`` (head only) or ``removed`` (base only). Equal body hashes (``sha256``)
are unchanged; with different hashes the page is still unchanged when both snapshots have chunks
and their texts are equal in order (SD-05), and the hash decides when either has none.

By default the two most recent runs (highest ids) that hold snapshots for the entity are
compared. Selection happens in SQL per (run, url) for that one entity; no whole-table load, no
writes, no body diff. Chunk texts are streamed into one digest per snapshot, only for pages whose
body hash differs.

:func:`stale_assessments` (SD-02) maps a diff onto the entity's current assessments: one
is stale when any of its evidence or retrieval URLs is ``changed`` or ``removed``, and a silent
one also when the head run ``added`` a page with chunks (SD-05). Production caller:
``app.cli.run_reassess_plan``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import batched
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from core.assess import SILENT
from core.assessment_store import (
    AssessmentRetrievalRow,
    CurrentAssessment,
    iter_current_assessments,
)
from core.chunk_store import ChunkRow, present_chunk
from core.snapshot_store import SnapshotRow

STATUSES = ("changed", "unchanged", "added", "removed")

_IN_CHUNK: Final = 500
"""Ids per ``IN`` list, well under SQLite and PostgreSQL bind limits."""
_STREAM_BATCH: Final = 200
"""Chunk texts fetched at a time while digesting."""


class SnapshotDiffError(ValueError):
    """The requested comparison has no two runs with snapshots for the entity."""


@dataclass(frozen=True)
class UrlDiff:
    url: str
    status: str


@dataclass(frozen=True)
class SnapshotDiff:
    entity_id: int
    base_run_id: int
    head_run_id: int
    urls: list[UrlDiff]

    def counts(self) -> dict[str, int]:
        out = dict.fromkeys(STATUSES, 0)
        for item in self.urls:
            out[item.status] += 1
        return out


@dataclass(frozen=True)
class _Page:
    """The latest snapshot of one URL in one run."""

    snapshot_id: int
    sha256: str
    final_url: str


@dataclass(frozen=True)
class _Comparison:
    diff: SnapshotDiff
    base: dict[str, _Page]
    head: dict[str, _Page]


def _latest_rows(session: Session, entity_id: int, run_id: int) -> dict[str, _Page]:
    """Latest snapshot per URL in one run."""
    ranked = (
        sa.select(
            SnapshotRow.id,
            SnapshotRow.url,
            SnapshotRow.sha256,
            SnapshotRow.final_url,
            sa.func.row_number()
            .over(
                partition_by=SnapshotRow.url,
                order_by=(SnapshotRow.fetched_at.desc(), SnapshotRow.id.desc()),
            )
            .label("rn"),
        )
        .where(SnapshotRow.entity_id == entity_id, SnapshotRow.run_id == run_id)
        .subquery()
    )
    rows = session.execute(
        sa.select(ranked.c.url, ranked.c.id, ranked.c.sha256, ranked.c.final_url).where(
            ranked.c.rn == 1
        )
    )
    return {url: _Page(sid, sha, final) for url, sid, sha, final in rows}


def _text_digests(session: Session, snapshot_ids: Sequence[int]) -> dict[int, bytes]:
    """Digest of each snapshot's chunk texts in ``seq`` order; absent when it has no chunks.

    Each text is hashed on its own first, so moving a chunk boundary changes the digest. Texts
    are streamed; only one digest per snapshot is kept.
    """
    hashers: dict[int, hashlib._Hash] = {}
    for ids in batched(snapshot_ids, _IN_CHUNK):
        stmt = (
            sa.select(ChunkRow.snapshot_id, ChunkRow.text)
            .where(ChunkRow.snapshot_id.in_(ids), present_chunk())
            .order_by(ChunkRow.snapshot_id, ChunkRow.seq)
            .execution_options(yield_per=_STREAM_BATCH)
        )
        for snapshot_id, text in session.execute(stmt):
            hasher = hashers.setdefault(snapshot_id, hashlib.sha256())
            hasher.update(hashlib.sha256(text.encode("utf-8")).digest())
    return {snapshot_id: hasher.digest() for snapshot_id, hasher in hashers.items()}


def _same_text_urls(
    session: Session, base: Mapping[str, _Page], head: Mapping[str, _Page]
) -> set[str]:
    """URLs in both runs whose body hash differs but whose chunk texts are equal in order."""
    differing = [u for u in base.keys() & head.keys() if base[u].sha256 != head[u].sha256]
    ids = [page[u].snapshot_id for u in differing for page in (base, head)]
    digests = _text_digests(session, ids)
    same = set()
    for url in differing:
        old = digests.get(base[url].snapshot_id)
        if old is not None and old == digests.get(head[url].snapshot_id):
            same.add(url)
    return same


def _runs_with_snapshots(session: Session, entity_id: int) -> list[int]:
    stmt = (
        sa.select(SnapshotRow.run_id)
        .where(SnapshotRow.entity_id == entity_id, SnapshotRow.run_id.is_not(None))
        .group_by(SnapshotRow.run_id)
        .order_by(SnapshotRow.run_id.desc())
    )
    return [r for r in session.scalars(stmt) if r is not None]


def diff_entity_runs(
    engine: Engine,
    entity_id: int,
    base_run_id: int | None = None,
    head_run_id: int | None = None,
) -> SnapshotDiff:
    """See :func:`_compare`; returns only the diff."""
    return _compare(engine, entity_id, base_run_id, head_run_id).diff


def _compare(
    engine: Engine,
    entity_id: int,
    base_run_id: int | None,
    head_run_id: int | None,
) -> _Comparison:
    """Compare the latest snapshot per URL of ``entity_id`` in two runs; read-only.

    Unset runs default to the most recent runs holding snapshots for the entity: the head
    is the newest (newer than an explicit base), the base the newest run older than the head.
    Raises :class:`SnapshotDiffError` when fewer than two such runs exist, a named run has no
    snapshots for the entity, base and head are the same run, or an explicit base has no newer
    run (never diffs in reverse).
    """
    with Session(engine) as session:
        runs = _runs_with_snapshots(session, entity_id)
        for named in (base_run_id, head_run_id):
            if named is not None and named not in runs:
                raise SnapshotDiffError(f"run {named} has no snapshots for entity {entity_id}")
        if base_run_id is not None and base_run_id == head_run_id:
            raise SnapshotDiffError("base and head run are the same")
        head = head_run_id
        if head is None and base_run_id is not None:
            head = next((r for r in runs if r > base_run_id), None)
            if head is None:
                raise SnapshotDiffError(
                    f"no run newer than base run {base_run_id} has snapshots for entity {entity_id}"
                )
        if head is None:
            head = runs[0] if runs else None
        base = base_run_id
        if base is None and head is not None:
            base = next((r for r in runs if r < head), None)
        if head is None or base is None or base == head:
            raise SnapshotDiffError(f"entity {entity_id} has fewer than two runs with snapshots")
        base_rows = _latest_rows(session, entity_id, base)
        head_rows = _latest_rows(session, entity_id, head)
        same_text = _same_text_urls(session, base_rows, head_rows)
    urls = []
    for url in sorted(base_rows.keys() | head_rows.keys()):
        if url not in head_rows:
            status = "removed"
        elif url not in base_rows:
            status = "added"
        elif base_rows[url].sha256 == head_rows[url].sha256 or url in same_text:
            status = "unchanged"
        else:
            status = "changed"
        urls.append(UrlDiff(url=url, status=status))
    diff = SnapshotDiff(entity_id=entity_id, base_run_id=base, head_run_id=head, urls=urls)
    return _Comparison(diff=diff, base=base_rows, head=head_rows)


STALE_STATUSES = frozenset({"changed", "removed"})


@dataclass(frozen=True)
class StaleAssessment:
    assessment_id: int
    criterion_id: str
    rubric_version: str
    urls: list[UrlDiff]


@dataclass(frozen=True)
class StalePlan:
    diff: SnapshotDiff
    stale: list[StaleAssessment]
    current: int


def _added_with_chunks(engine: Engine, compared: _Comparison) -> set[str]:
    """``added`` URLs whose head snapshot has at least one chunk."""
    added = {
        compared.head[d.url].snapshot_id: d.url for d in compared.diff.urls if d.status == "added"
    }
    found: set[str] = set()
    with Session(engine) as session:
        for ids in batched(added, _IN_CHUNK):
            stmt = (
                sa.select(ChunkRow.snapshot_id)
                .where(ChunkRow.snapshot_id.in_(ids), present_chunk())
                .distinct()
            )
            found.update(added[snapshot_id] for snapshot_id in session.scalars(stmt))
    return found


def _with_retrieval_urls(
    engine: Engine, assessments: Iterator[CurrentAssessment]
) -> Iterator[tuple[CurrentAssessment, set[str]]]:
    """Each assessment with the final URLs of the pages its retrieval rows came from.

    Retrieval rows are read per batch of assessments; one whose chunk or snapshot row is absent
    has no URL and is ignored, like evidence without one.
    """
    for batch in batched(assessments, _IN_CHUNK):
        urls: dict[int, set[str]] = {}
        stmt = (
            sa.select(AssessmentRetrievalRow.assessment_id, SnapshotRow.final_url)
            .join(ChunkRow, ChunkRow.id == AssessmentRetrievalRow.chunk_id)
            .join(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
            .where(AssessmentRetrievalRow.assessment_id.in_([a.id for a in batch]))
            .distinct()
        )
        with Session(engine) as session:
            for assessment_id, url in session.execute(stmt):
                urls.setdefault(assessment_id, set()).add(url)
        for assessment in batch:
            yield assessment, urls.get(assessment.id, set())


def stale_assessments(
    engine: Engine,
    entity_id: int,
    base_run_id: int | None = None,
    head_run_id: int | None = None,
) -> StalePlan:
    """Current assessments of ``entity_id`` a snapshot diff makes stale; read-only.

    Runs :func:`diff_entity_runs` (same run selection and errors), then streams the entity's
    current assessments. One is stale when a page of its evidence or retrieval rows is changed or
    removed; a silent one also when the head run added a page that has chunks, since a new page
    can answer it (SD-05). Rows without a URL are ignored; each stale assessment lists its
    triggering URLs once, sorted. Result sorted by criterion id then rubric version.

    SD-03: evidence cites a snapshot's ``final_url``, so an evidence or retrieval URL matches a
    changed or removed URL when it equals that URL or its ``final_url`` in the base or head run
    (exact match only). The reported trigger is always the diffed snapshot ``url``.
    """
    compared = _compare(engine, entity_id, base_run_id, head_run_id)
    diff = compared.diff
    status_of = {d.url: d.status for d in diff.urls}
    added = _added_with_chunks(engine, compared)
    trigger: dict[str, set[str]] = {}
    for url, status in status_of.items():
        if status not in STALE_STATUSES:
            continue
        finals = {run[url].final_url for run in (compared.base, compared.head) if url in run}
        for alias in {url} | finals:
            trigger.setdefault(alias, set()).add(url)
    stale: list[StaleAssessment] = []
    current = 0
    assessments = iter_current_assessments(engine, entity_id=entity_id)
    for assessment, pages in _with_retrieval_urls(engine, assessments):
        current += 1
        pages = pages | {ev.url for ev in assessment.evidence if ev.url is not None}
        hits = {u for page in pages for u in trigger.get(page, ())}
        if assessment.status == SILENT:
            hits |= added
        if hits:
            stale.append(
                StaleAssessment(
                    assessment_id=assessment.id,
                    criterion_id=assessment.criterion_id,
                    rubric_version=assessment.rubric_version,
                    urls=[UrlDiff(url=u, status=status_of[u]) for u in sorted(hits)],
                )
            )
    stale.sort(key=lambda s: (s.criterion_id, s.rubric_version))
    return StalePlan(diff=diff, stale=stale, current=current)
