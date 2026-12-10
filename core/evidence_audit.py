"""Evidence-quality audit over a deterministic random sample of current assessments (EQ-01).

:func:`sample_current_ids` streams the ids of current assessments (latest per entity × criterion ×
rubric version, same ranking as :func:`core.assessment_store.iter_current_assessments`) and draws
a seeded reservoir sample of ``n``; only sampled assessments' evidence is then loaded
(:func:`audit_sample`). EQ-03 adds a ``retrieved`` section: neutral counts of the chunks retrieval
handed the extractor (``assessment_retrieval``), split silent / non-silent; old DBs report zero.
CV-08 adds ``source_tiers`` / ``page_kinds`` counts over sampled evidence (``unset`` for NULL).
The report holds neutral counts only — no chunk text; :func:`frames`
yields the optional (assessment, criterion, chunk text, URL) rows for a later relevance judgement.
Read-only; no network and no LLM call. Production caller: ``landscape evidence-audit``.
"""

from __future__ import annotations

import random
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import urlsplit

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from core.assessment_store import AssessmentRetrievalRow, AssessmentRow, EvidenceRow, not_merged
from core.chunk_store import ChunkRow
from core.entity_store import Entity
from core.snapshot_store import SnapshotRow
from core.source_tier import PAGE_KINDS, SOURCE_TIERS

SILENT: Final = "silent"
SHORT_CHUNK: Final = 300
UNSET: Final = "unset"
BUCKETS: Final = ("<100", "100-300", "300-1000", ">=1000", "missing")
PAGE_TYPES: Final = ("homepage", "pdf", "other", "unknown")
_IN_CHUNK: Final = 500


def page_type(url: str | None) -> str:
    """``homepage`` (path empty or ``/``), ``pdf`` (path ends ``.pdf``), ``other``; ``unknown``."""
    if not url:
        return "unknown"
    path = urlsplit(url).path
    if path in ("", "/"):
        return "homepage"
    if path.lower().endswith(".pdf"):
        return "pdf"
    return "other"


def length_bucket(length: int | None) -> str:
    """The chunk-length bucket of ``length`` characters; ``missing`` for an absent chunk."""
    if length is None:
        return "missing"
    if length < 100:
        return "<100"
    if length < 300:
        return "100-300"
    if length < 1000:
        return "300-1000"
    return ">=1000"


@dataclass(frozen=True)
class AuditEvidence:
    chunk_id: int
    chunk_length: int | None
    page_type: str
    grounded: bool
    url: str | None
    text: str | None
    source_tier: str | None = None
    page_kind: str | None = None


@dataclass(frozen=True)
class AuditAssessment:
    id: int
    criterion_id: str
    silent: bool
    evidence: tuple[AuditEvidence, ...]
    retrieved: tuple[AuditEvidence, ...] = ()


def sample_current_ids(
    engine: Engine,
    n: int,
    seed: int,
    *,
    scope_id: str | None = None,
    rubric_version: str | None = None,
) -> list[int]:
    """Return a seeded sample of at most ``n`` current assessment ids, ascending; streams ids."""
    if n < 0:
        raise ValueError(f"sample must be >= 0, got {n}")
    a = AssessmentRow
    rank = (
        sa.func.row_number()
        .over(
            partition_by=(a.entity_id, a.criterion_id, a.rubric_version),
            order_by=(a.created_at.desc(), a.id.desc()),
        )
        .label("rank")
    )
    inner = sa.select(a.id, rank).where(not_merged(a.entity_id))
    if scope_id is not None:
        inner = inner.join(Entity, Entity.id == a.entity_id).where(Entity.scope_id == scope_id)
    if rubric_version is not None:
        inner = inner.where(a.rubric_version == rubric_version)
    ranked = inner.subquery()
    stmt = (
        sa.select(ranked.c.id)
        .where(ranked.c.rank == 1)
        .order_by(ranked.c.id)
        .execution_options(yield_per=1000)
    )
    rng = random.Random(seed)
    reservoir: list[int] = []
    with Session(engine) as session:
        for seen, (assessment_id,) in enumerate(session.execute(stmt)):
            if seen < n:
                reservoir.append(assessment_id)
            else:
                j = rng.randint(0, seen)
                if j < n:
                    reservoir[j] = assessment_id
    return sorted(reservoir)


def load_sample(engine: Engine, ids: Sequence[int]) -> list[AuditAssessment]:
    """Load the sampled assessments and their evidence (chunk and snapshot by outer join)."""
    heads: dict[int, tuple[str, bool]] = {}
    evidence: dict[int, list[AuditEvidence]] = {}
    retrieved: dict[int, list[AuditEvidence]] = {}
    with Session(engine) as session:
        for start in range(0, len(ids), _IN_CHUNK):
            part = list(ids[start : start + _IN_CHUNK])
            for row_id, criterion, status in session.execute(
                sa.select(AssessmentRow.id, AssessmentRow.criterion_id, AssessmentRow.status).where(
                    AssessmentRow.id.in_(part)
                )
            ):
                heads[row_id] = (criterion, status == SILENT)
            stmt = (
                sa.select(
                    EvidenceRow.assessment_id,
                    EvidenceRow.chunk_id,
                    EvidenceRow.grounded,
                    EvidenceRow.source_tier,
                    EvidenceRow.page_kind,
                    ChunkRow.text,
                    SnapshotRow.final_url,
                    SnapshotRow.url,
                )
                .outerjoin(ChunkRow, ChunkRow.id == EvidenceRow.chunk_id)
                .outerjoin(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
                .where(EvidenceRow.assessment_id.in_(part))
                .order_by(EvidenceRow.assessment_id, EvidenceRow.id)
            )
            for aid, chunk_id, grounded, tier, kind, text, final_url, url in session.execute(stmt):
                if aid is None:  # pragma: no cover - excluded by the IN filter
                    continue
                link = final_url or url
                evidence.setdefault(aid, []).append(
                    AuditEvidence(
                        chunk_id=chunk_id,
                        chunk_length=None if text is None else len(text),
                        page_type=page_type(link),
                        grounded=bool(grounded),
                        url=link,
                        text=text,
                        source_tier=tier,
                        page_kind=kind,
                    )
                )
            r = AssessmentRetrievalRow
            retrieval = (
                sa.select(
                    r.assessment_id,
                    r.chunk_id,
                    ChunkRow.text,
                    SnapshotRow.final_url,
                    SnapshotRow.url,
                )
                .outerjoin(ChunkRow, ChunkRow.id == r.chunk_id)
                .outerjoin(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
                .where(r.assessment_id.in_(part))
                .order_by(r.assessment_id, r.rank)
            )
            for aid, chunk_id, text, final_url, url in session.execute(retrieval):
                link = final_url or url
                retrieved.setdefault(aid, []).append(
                    AuditEvidence(
                        chunk_id=chunk_id,
                        chunk_length=None if text is None else len(text),
                        page_type=page_type(link),
                        grounded=False,
                        url=link,
                        text=None,
                    )
                )
    return [
        AuditAssessment(
            i,
            heads[i][0],
            heads[i][1],
            tuple(evidence.get(i, ())),
            tuple(retrieved.get(i, ())),
        )
        for i in sorted(heads)
    ]


def _retrieved_counts(sample: Sequence[AuditAssessment], silent: bool) -> dict[str, Any]:
    buckets = dict.fromkeys(BUCKETS, 0)
    pages = dict.fromkeys(PAGE_TYPES, 0)
    for item in sample:
        if item.silent != silent:
            continue
        for ev in item.retrieved:
            buckets[length_bucket(ev.chunk_length)] += 1
            pages[ev.page_type] += 1
    return {"total": sum(buckets.values()), "chunk_length_buckets": buckets, "page_types": pages}


def build_report(sample: Sequence[AuditAssessment], *, n: int, seed: int) -> dict[str, Any]:
    """The neutral-count JSON report for ``sample``; never contains chunk text or URLs."""
    buckets = dict.fromkeys(BUCKETS, 0)
    pages = dict.fromkeys(PAGE_TYPES, 0)
    tiers = dict.fromkeys((*SOURCE_TIERS, UNSET), 0)
    kinds = dict.fromkeys((*PAGE_KINDS, UNSET), 0)
    only_short = 0
    rows: list[dict[str, Any]] = []
    for item in sample:
        for ev in item.evidence:
            buckets[length_bucket(ev.chunk_length)] += 1
            pages[ev.page_type] += 1
            tiers[ev.source_tier or UNSET] += 1
            kinds[ev.page_kind or UNSET] += 1
        if len(item.evidence) == 1:
            length = item.evidence[0].chunk_length
            if length is not None and length < SHORT_CHUNK:
                only_short += 1
        rows.append(
            {
                "assessment_id": item.id,
                "criterion_id": item.criterion_id,
                "silent": item.silent,
                "evidence_count": len(item.evidence),
                "evidence": [
                    {
                        "chunk_id": ev.chunk_id,
                        "chunk_length": ev.chunk_length,
                        "page_type": ev.page_type,
                        "grounded": ev.grounded,
                    }
                    for ev in item.evidence
                ],
            }
        )
    total = len(sample)
    return {
        "sample_requested": n,
        "seed": seed,
        "sampled": total,
        "silent": sum(1 for item in sample if item.silent),
        "non_silent": sum(1 for item in sample if not item.silent),
        "evidence_total": sum(buckets.values()),
        "chunk_length_buckets": buckets,
        "page_types": pages,
        "source_tiers": tiers,
        "page_kinds": kinds,
        "only_one_short_chunk": only_short,
        "only_one_short_chunk_share": (only_short / total) if total else 0.0,
        "assessments": rows,
        "retrieved": {
            "total": sum(len(item.retrieved) for item in sample),
            "assessments_with_retrieval": sum(1 for item in sample if item.retrieved),
            "silent": _retrieved_counts(sample, True),
            "non_silent": _retrieved_counts(sample, False),
        },
    }


def frames(sample: Sequence[AuditAssessment]) -> Iterator[dict[str, Any]]:
    """One relevance-judgement frame per sampled evidence row (chunk text and URL included)."""
    for item in sample:
        for ev in item.evidence:
            yield {
                "assessment_id": item.id,
                "criterion_id": item.criterion_id,
                "chunk_text": ev.text,
                "url": ev.url,
            }
