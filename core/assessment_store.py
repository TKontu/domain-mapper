"""``assessment`` and ``evidence`` rows for the Assess stage (AS-10).

ARCHITECTURE.md §4 stage 7 and §5: every completed ``landscape assess`` appends one
``assessment`` row (entity × criterion → status, rationale, provenance and route) plus one
``evidence`` row per extractor quote. Assessments are append-only; the "current" view is a later
item (latest per entity, criterion and rubric version). :func:`record_assessment` writes the
assessment and all its evidence in one transaction, so a row is never left without its quotes.
:func:`current_assessments` (AS-11) is the read-only current view: the latest row per entity,
criterion and rubric version with its evidence, read by ``landscape assessments``.

Only the §5 columns that this stage can fill are present now. ``prompt_version``,
``inherited_from_entity_id`` and the evidence ``source_id`` need later stages (cache keys, group
inheritance and the source catalogue); schema migrations remain a separate item, as in
``core.screen_store``. CV-08 adds evidence ``source_tier`` and own-site ``page_kind``
(nullable; derived by ``core.source_tier`` and passed in by the writer).

The declarative base is ``core.runs.Base`` (reused, not duplicated), so
``core.runs.create_all`` creates both tables. Consumers (the review queue, current-view queries
and reporting) are later rows, unwired by design; the production writer is ``landscape assess``
(:func:`app.cli.run_assess`).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy import Connection, Dialect, Engine
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.types import TypeDecorator

import core.brief_store  # noqa: F401  (registers entity_brief/offering for the new FKs)
from core.assess import Extraction
from core.chunk_store import ChunkRow
from core.entity_store import Entity, not_merged_entity
from core.quote_context import quote_context
from core.runs import Base
from core.snapshot_store import SnapshotRow
from core.source_tier import PAGE_KINDS, SOURCE_TIERS
from core.verify import Route

DECIDED_BY_AUTO: Final = "auto"
"""Every row this stage writes is decided automatically (not by cloud LLM or a human)."""

PIPELINE_FLAT: Final = "flat"
PIPELINE_STAGED: Final = "staged"
"""Pipeline of every row the flat assess chain writes; NULL (rows before CV-04) reads as flat."""
_PIPELINES: Final = (PIPELINE_FLAT, PIPELINE_STAGED)

_IN_CHUNK: Final = 500
"""Evidence ids per ``IN`` list, well under SQLite and PostgreSQL bind limits."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


class UtcDateTime(TypeDecorator[datetime]):
    """Store an aware datetime as UTC; read it back as aware UTC.

    Same contract as :class:`core.screen_store.UtcDateTime`; SQLite persists wall time only, so
    the value is converted to UTC wall time on bind and re-tagged UTC on read.
    """

    impl = sa.DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware")
        utc = value.astimezone(UTC)
        return utc.replace(tzinfo=None) if dialect.name == "sqlite" else utc

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class FlatDefaultPipeline(TypeDecorator[str]):
    """``assessment.pipeline``: NULL (rows written before CV-04) reads back as ``flat``."""

    impl = sa.String(16)
    cache_ok = True

    def process_result_value(self, value: str | None, dialect: Dialect) -> str:
        return PIPELINE_FLAT if value is None else value


BASIS_STATED = "stated"
BASIS_INFERRED = "inferred"
BASIS_ASSERTED = "asserted"
BASES = (BASIS_STATED, BASIS_INFERRED, BASIS_ASSERTED)


_INFERENCE_WRITE: ContextVar[bool] = ContextVar("_INFERENCE_WRITE", default=False)
"""Set only by :func:`core.inference_store.record_inferred` around its value write (SO-04)."""


def check_basis(basis: str | None) -> None:
    """Raise ``ValueError`` unless ``basis`` may be written now (SO-04).

    ``None`` (not recorded), ``stated`` and ``asserted`` are accepted. ``inferred`` is accepted
    only inside :func:`core.inference_store.record_inferred`, which writes the inference record
    and its premises with the value (option B step 2); a direct writer call refuses it.
    """
    if basis is None:
        return
    if not isinstance(basis, str):
        raise ValueError(f"basis must be one of {', '.join(BASES)}, got {basis!r}")
    if basis in (BASIS_STATED, BASIS_ASSERTED):
        return
    if basis == BASIS_INFERRED:
        if _INFERENCE_WRITE.get():
            return
        raise ValueError(
            "basis 'inferred' needs an inference record: write it via "
            "core.inference_store.record_inferred"
        )
    raise ValueError(f"basis must be one of {', '.join(BASES)}, got {basis!r}")


def _validate_positive_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def _validate_non_negative_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0, got {value!r}")
    return value


def _validate_single_line_str(name: str, value: object) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{name} must not contain CR or LF characters")
    return value


def _validate_non_blank_line(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{name} must not contain CR or LF characters")
    return value


def _validate_optional_non_blank_line(name: str, value: object) -> str | None:
    if value is None:
        return None
    return _validate_non_blank_line(name, value)


def _validate_id_sequence(
    name: str, item_name: str, values: object, *, allow_zero: bool = False
) -> list[int]:
    min_value = 0 if allow_zero else 1
    if isinstance(values, (str, bytes, bytearray, Mapping)) or not isinstance(values, Iterable):
        raise ValueError(f"{name} must be a sequence of integers >= {min_value}")
    validator = _validate_non_negative_int if allow_zero else _validate_positive_int
    return [validator(item_name, item) for item in values]


def _validate_vote_statuses(vote_statuses: object) -> list[str]:
    if isinstance(vote_statuses, (str, bytes, bytearray, Mapping)) or not isinstance(
        vote_statuses, Iterable
    ):
        raise ValueError("vote_statuses must be a sequence of non-blank strings")
    return [_validate_non_blank_line("vote_statuses item", status) for status in vote_statuses]


def _validate_evidence_sources(
    evidence_sources: object,
) -> dict[int, tuple[str | None, str | None]]:
    if evidence_sources is None:
        return {}
    if not isinstance(evidence_sources, Mapping):
        raise ValueError(
            f"evidence_sources must be a mapping or None, got {type(evidence_sources).__name__}"
        )
    validated: dict[int, tuple[str | None, str | None]] = {}
    for chunk_id, value in evidence_sources.items():
        # Existing callers/tests (e.g. test_export_tier) pass 0-based synthetic chunk ids.
        _validate_non_negative_int("evidence_sources key", chunk_id)
        if not isinstance(value, tuple) or len(value) != 2:
            raise ValueError(
                f"evidence_sources values must be (tier, kind) 2-tuples, got {value!r}"
            )
        tier, kind = value
        if tier is not None and (not isinstance(tier, str) or tier not in SOURCE_TIERS):
            raise ValueError(
                f"evidence_sources tier must be None or one of {', '.join(SOURCE_TIERS)}, "
                f"got {tier!r}"
            )
        if kind is not None and (not isinstance(kind, str) or kind not in PAGE_KINDS):
            raise ValueError(
                f"evidence_sources kind must be None or one of {', '.join(PAGE_KINDS)}, "
                f"got {kind!r}"
            )
        validated[chunk_id] = (tier, kind)
    return validated


def _validate_assessment_write(
    *,
    entity_id: int,
    criterion_id: str,
    extraction: Extraction,
    route: Route,
    rubric_version: str,
    extractor_model: str,
    verifier_model: str,
    run_id: int,
    retrieved_chunk_ids: Sequence[int],
    evidence_sources: Mapping[int, tuple[str | None, str | None]] | None,
    pipeline: str,
    abstain_reason: str | None,
    entity_brief_id: int | None,
    basis: str | None,
    precap_status: str | None,
    cap_reason: str | None,
    own_abstain_reason: str | None,
    vote_statuses: Sequence[str],
    criterion_sha256: str | None,
) -> tuple[list[int], dict[int, tuple[str | None, str | None]], list[str]]:
    _validate_non_negative_int("entity_id", entity_id)
    _validate_positive_int("run_id", run_id)
    _validate_non_blank_line("criterion_id", criterion_id)
    _validate_non_blank_line("rubric_version", rubric_version)
    _validate_single_line_str("extractor_model", extractor_model)
    _validate_single_line_str("verifier_model", verifier_model)
    if not isinstance(extraction, Extraction):
        raise ValueError(f"extraction must be an Extraction, got {type(extraction).__name__}")
    if not isinstance(route, Route):
        raise ValueError(f"route must be a Route, got {type(route).__name__}")
    if not isinstance(pipeline, str) or pipeline not in _PIPELINES:
        raise ValueError(f"pipeline must be one of {', '.join(_PIPELINES)}, got {pipeline!r}")
    if entity_brief_id is not None:
        _validate_positive_int("entity_brief_id", entity_brief_id)
    _validate_optional_non_blank_line("abstain_reason", abstain_reason)
    _validate_optional_non_blank_line("precap_status", precap_status)
    _validate_optional_non_blank_line("cap_reason", cap_reason)
    _validate_optional_non_blank_line("own_abstain_reason", own_abstain_reason)
    _validate_optional_non_blank_line("criterion_sha256", criterion_sha256)
    check_basis(basis)
    validated_chunk_ids = _validate_id_sequence(
        "retrieved_chunk_ids", "retrieved_chunk_id", retrieved_chunk_ids
    )
    validated_sources = _validate_evidence_sources(evidence_sources)
    validated_votes = _validate_vote_statuses(vote_statuses)
    return validated_chunk_ids, validated_sources, validated_votes


class AssessmentRow(Base):
    """One entity × criterion assessment; append-only, one row per completed assess."""

    __tablename__ = "assessment"
    __table_args__ = (
        sa.CheckConstraint(
            "decided_by IN ('auto', 'cloud_llm', 'human')", name="ck_assessment_decided_by"
        ),
        sa.CheckConstraint(
            "route_kind IN ('accept', 'adjudicate', 'silent')", name="ck_assessment_route_kind"
        ),
        sa.CheckConstraint("pipeline IN ('flat', 'staged')", name="ck_assessment_pipeline"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Indexed without a foreign key, like screen_result.entity_id: the row outlives entity deletes.
    entity_id: Mapped[int] = mapped_column(index=True)
    criterion_id: Mapped[str] = mapped_column(sa.String(128))
    status: Mapped[str] = mapped_column(sa.String(64))
    # Reserved for a later stage (cloud adjudication / human review set it); always NULL here.
    confidence: Mapped[float | None] = mapped_column()
    rationale: Mapped[str] = mapped_column(sa.Text)
    rubric_version: Mapped[str] = mapped_column(sa.String(64))
    extractor_model: Mapped[str] = mapped_column(sa.String(128))
    verifier_model: Mapped[str] = mapped_column(sa.String(128))
    decided_by: Mapped[str] = mapped_column(sa.String(16), default=DECIDED_BY_AUTO)
    route_kind: Mapped[str] = mapped_column(sa.String(16))
    # CV-07-RC: the route's confidence label (``high``/``medium``); NULL when the route had none.
    # Separate from the float ``confidence`` above, which stays reserved for later stages.
    route_confidence: Mapped[str | None] = mapped_column(sa.String(16))
    # CV-04 (D-009): why a silent row abstained (design §6.1); NULL for rows that did not.
    abstain_reason: Mapped[str | None] = mapped_column(sa.String(64))
    # SA-07: the extractor's own abstain reason when a gate reason replaced ``abstain_reason``.
    own_abstain_reason: Mapped[str | None] = mapped_column(sa.String(64))
    # CV-04: ``flat`` (today's chain) or ``staged``; nullable so older rows stay valid.
    pipeline: Mapped[str] = mapped_column(
        FlatDefaultPipeline(), nullable=True, default=PIPELINE_FLAT
    )
    entity_brief_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("entity_brief.id"), index=True
    )
    # AS-21: retrieved chunks the context pack dropped (``Extraction.omitted``); NULL for rows
    # written before the column. Consumer: stored data / later audits, unwired by design.
    omitted_chunks: Mapped[int | None] = mapped_column()
    # SO-04 (option B step 1): how the value is known; NULL = not recorded (older rows).
    basis: Mapped[str | None] = mapped_column(sa.String(16))
    # D-018 (round 513): status before a gate ceiling or conjunct cap lowered it, and which cap
    # (``core.assess_staged.cap_reason``); NULL when uncapped or written before the columns.
    # Consumers: the support judge (``core.support_check``) and export (``app.cli``).
    precap_status: Mapped[str | None] = mapped_column(sa.String(64))
    cap_reason: Mapped[str | None] = mapped_column(sa.String(128))
    # SA-08: sha256 of the criterion's canonical JSON at assess time (:func:`criterion_sha256`);
    # NULL for rows written before the column. Consumer: ``scores-export`` stale marking.
    criterion_sha256: Mapped[str | None] = mapped_column(sa.String(64))
    run_id: Mapped[int] = mapped_column(sa.ForeignKey("run.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=_utcnow)


class EvidenceRow(Base):
    """One extractor quote backing an assessment or an attribute value (AT-05).

    ``grounded`` records the check outcome. Assessment evidence sets ``assessment_id``; attribute
    evidence sets ``attribute_value_id`` and leaves ``assessment_id`` NULL.
    """

    __tablename__ = "evidence"
    __table_args__ = (
        sa.CheckConstraint(
            "source_tier IN (" + ", ".join(f"'{t}'" for t in SOURCE_TIERS) + ")",
            name="ck_evidence_source_tier",
        ),
        sa.CheckConstraint(
            "page_kind IN (" + ", ".join(f"'{k}'" for k in PAGE_KINDS) + ")",
            name="ck_evidence_page_kind",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int | None] = mapped_column(sa.ForeignKey("assessment.id"), index=True)
    attribute_value_id: Mapped[int | None] = mapped_column(
        sa.ForeignKey("attribute_value.id"), index=True
    )
    # CV-04: offering-inventory evidence references its ``offering`` row.
    offering_row_id: Mapped[int | None] = mapped_column(sa.ForeignKey("offering.id"), index=True)
    chunk_id: Mapped[int] = mapped_column(index=True)
    quote: Mapped[str] = mapped_column(sa.Text)
    grounded: Mapped[bool] = mapped_column()
    # CV-08: design §7 tier and own-site page kind; NULL when not derived (older rows included).
    source_tier: Mapped[str | None] = mapped_column(sa.String(32))
    page_kind: Mapped[str | None] = mapped_column(sa.String(32))
    # RD-02f: nearest heading plus one preceding sentence before the quote; NULL when none or
    # for older rows. The literal ``quote`` stays the grounding input.
    context: Mapped[str | None] = mapped_column(sa.Text)


class InferenceRow(Base):
    """The inference record of one ``inferred`` value (SO-04 option B step 2).

    ``value_table``/``value_id`` name the value row (no foreign key: the value tables differ).
    ``ceiling`` is computed at write time (ruling Q1 A) and stored, so readers do not recompute
    it. ``check_outcome`` records a later check of the inference step; NULL until one exists.
    Writer: :func:`core.inference_store.record_inferred`; reader: ``inference_many``.
    """

    __tablename__ = "inference"
    __table_args__ = (
        sa.CheckConstraint("ceiling IN ('low', 'medium', 'high')", name="ck_inference_ceiling"),
        sa.Index("ix_inference_value", "value_table", "value_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    value_table: Mapped[str] = mapped_column(sa.String(64))
    value_id: Mapped[int] = mapped_column()
    rule_or_model: Mapped[str] = mapped_column(sa.String(128))
    version: Mapped[str] = mapped_column(sa.String(64))
    run_id: Mapped[int | None] = mapped_column(sa.ForeignKey("run.id"), index=True)
    ceiling: Mapped[str] = mapped_column(sa.String(16))
    check_outcome: Mapped[str | None] = mapped_column(sa.String(64))


class InferencePremiseRow(Base):
    """One premise of an inference: a stored evidence row or a non-page ``source_ref``."""

    __tablename__ = "inference_premise"
    __table_args__ = (
        sa.CheckConstraint(
            "source_tier IN (" + ", ".join(f"'{t}'" for t in SOURCE_TIERS) + ")",
            name="ck_inference_premise_source_tier",
        ),
        sa.CheckConstraint(
            "page_kind IN (" + ", ".join(f"'{k}'" for k in PAGE_KINDS) + ")",
            name="ck_inference_premise_page_kind",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    inference_id: Mapped[int] = mapped_column(sa.ForeignKey("inference.id"), index=True)
    kind: Mapped[str] = mapped_column(sa.String(32))
    evidence_id: Mapped[int | None] = mapped_column(sa.ForeignKey("evidence.id"), index=True)
    source_ref: Mapped[str | None] = mapped_column(sa.Text)
    source_tier: Mapped[str] = mapped_column(sa.String(32))
    page_kind: Mapped[str | None] = mapped_column(sa.String(32))


class AssessmentRetrievalRow(Base):
    """One chunk retrieval handed to the extractor for an assessment, with its rank (EQ-03).

    Written for every assessment, silent ones included, so an audit can separate "crawled, not
    retrieved" from "retrieved, judged silent". ``rank`` is 0-based, best first. ``chunk_id`` is
    indexed without a foreign key, like ``evidence.chunk_id``. Production writer:
    :func:`record_assessment` (via ``landscape assess``); reader: ``core.evidence_audit``.
    """

    __tablename__ = "assessment_retrieval"

    assessment_id: Mapped[int] = mapped_column(sa.ForeignKey("assessment.id"), primary_key=True)
    rank: Mapped[int] = mapped_column(primary_key=True)
    chunk_id: Mapped[int] = mapped_column(index=True)


class AssessmentVoteRow(Base):
    """SA-09: one extractor sample's status of a voted cell (``assess --staged --quote-vote N``).

    ``sample`` is 0-based in call order; the assessment's own ``status`` is the vote's winner.
    A new table, so ``create_all`` adds it to an existing database; unvoted cells have no rows.
    """

    __tablename__ = "assessment_vote"

    assessment_id: Mapped[int] = mapped_column(sa.ForeignKey("assessment.id"), primary_key=True)
    sample: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(sa.String(64))


def record_assessment(
    engine: Engine,
    *,
    entity_id: int,
    criterion_id: str,
    extraction: Extraction,
    route: Route,
    rubric_version: str,
    extractor_model: str,
    verifier_model: str,
    run_id: int,
    retrieved_chunk_ids: Sequence[int] = (),
    evidence_sources: Mapping[int, tuple[str | None, str | None]] | None = None,
    pipeline: str = PIPELINE_FLAT,
    abstain_reason: str | None = None,
    entity_brief_id: int | None = None,
    basis: str | None = None,
    precap_status: str | None = None,
    cap_reason: str | None = None,
    own_abstain_reason: str | None = None,
    vote_statuses: Sequence[str] = (),
    criterion_sha256: str | None = None,
) -> int:
    """Append one assessment and one evidence row per quote in one transaction; return its id.

    ``confidence`` stays NULL (the route's label goes to ``route_confidence``, CV-07-RC) and
    ``decided_by`` is ``auto``: an accept route already records
    the extractor/verifier provenance, while cloud adjudication and human review are later
    stages. Any database error rolls the whole write back, so no assessment is stored without
    its evidence. ``retrieved_chunk_ids`` (EQ-03) are the chunks retrieval handed the extractor,
    best first; one ``assessment_retrieval`` row each is written in the same transaction.
    ``evidence_sources`` (CV-08) maps a quote's chunk id to ``(source_tier, page_kind)``
    (:func:`core.source_tier.chunk_sources`); chunks absent from it are stored NULL.
    ``pipeline``/``abstain_reason``/``entity_brief_id`` (CV-07) are set by ``--staged``; the flat
    chain leaves them at their defaults (``flat``, NULL, NULL). ``extraction.omitted`` (AS-20) is
    stored as ``omitted_chunks`` (AS-21). ``basis`` (SO-04) is checked by :func:`check_basis`
    before anything is written.
    """
    validated_chunk_ids, validated_sources, validated_votes = _validate_assessment_write(
        entity_id=entity_id,
        criterion_id=criterion_id,
        extraction=extraction,
        route=route,
        rubric_version=rubric_version,
        extractor_model=extractor_model,
        verifier_model=verifier_model,
        run_id=run_id,
        retrieved_chunk_ids=retrieved_chunk_ids,
        evidence_sources=evidence_sources,
        pipeline=pipeline,
        abstain_reason=abstain_reason,
        entity_brief_id=entity_brief_id,
        basis=basis,
        precap_status=precap_status,
        cap_reason=cap_reason,
        own_abstain_reason=own_abstain_reason,
        vote_statuses=vote_statuses,
        criterion_sha256=criterion_sha256,
    )
    with Session(engine) as session, session.begin():
        return _write_assessment_validated(
            session,
            entity_id=entity_id,
            criterion_id=criterion_id,
            extraction=extraction,
            route=route,
            rubric_version=rubric_version,
            extractor_model=extractor_model,
            verifier_model=verifier_model,
            run_id=run_id,
            retrieved_chunk_ids=validated_chunk_ids,
            evidence_sources=validated_sources,
            pipeline=pipeline,
            abstain_reason=abstain_reason,
            entity_brief_id=entity_brief_id,
            basis=basis,
            precap_status=precap_status,
            cap_reason=cap_reason,
            own_abstain_reason=own_abstain_reason,
            vote_statuses=validated_votes,
            criterion_sha256=criterion_sha256,
        )


def write_assessment(
    session: Session,
    *,
    entity_id: int,
    criterion_id: str,
    extraction: Extraction,
    route: Route,
    rubric_version: str,
    extractor_model: str,
    verifier_model: str,
    run_id: int,
    retrieved_chunk_ids: Sequence[int] = (),
    evidence_sources: Mapping[int, tuple[str | None, str | None]] | None = None,
    pipeline: str = PIPELINE_FLAT,
    abstain_reason: str | None = None,
    entity_brief_id: int | None = None,
    basis: str | None = None,
    precap_status: str | None = None,
    cap_reason: str | None = None,
    own_abstain_reason: str | None = None,
    vote_statuses: Sequence[str] = (),
    criterion_sha256: str | None = None,
) -> int:
    """:func:`record_assessment` inside the caller's ``session`` (flushes, does not commit).

    ES-01: lets :func:`core.inference_store.record_inferred` write a group-attributed cell with
    basis ``inferred`` and its inference record in one transaction.
    """
    validated_chunk_ids, validated_sources, validated_votes = _validate_assessment_write(
        entity_id=entity_id,
        criterion_id=criterion_id,
        extraction=extraction,
        route=route,
        rubric_version=rubric_version,
        extractor_model=extractor_model,
        verifier_model=verifier_model,
        run_id=run_id,
        retrieved_chunk_ids=retrieved_chunk_ids,
        evidence_sources=evidence_sources,
        pipeline=pipeline,
        abstain_reason=abstain_reason,
        entity_brief_id=entity_brief_id,
        basis=basis,
        precap_status=precap_status,
        cap_reason=cap_reason,
        own_abstain_reason=own_abstain_reason,
        vote_statuses=vote_statuses,
        criterion_sha256=criterion_sha256,
    )
    return _write_assessment_validated(
        session,
        entity_id=entity_id,
        criterion_id=criterion_id,
        extraction=extraction,
        route=route,
        rubric_version=rubric_version,
        extractor_model=extractor_model,
        verifier_model=verifier_model,
        run_id=run_id,
        retrieved_chunk_ids=validated_chunk_ids,
        evidence_sources=validated_sources,
        pipeline=pipeline,
        abstain_reason=abstain_reason,
        entity_brief_id=entity_brief_id,
        basis=basis,
        precap_status=precap_status,
        cap_reason=cap_reason,
        own_abstain_reason=own_abstain_reason,
        vote_statuses=validated_votes,
        criterion_sha256=criterion_sha256,
    )


def _write_assessment_validated(
    session: Session,
    *,
    entity_id: int,
    criterion_id: str,
    extraction: Extraction,
    route: Route,
    rubric_version: str,
    extractor_model: str,
    verifier_model: str,
    run_id: int,
    retrieved_chunk_ids: Sequence[int],
    evidence_sources: Mapping[int, tuple[str | None, str | None]],
    pipeline: str,
    abstain_reason: str | None,
    entity_brief_id: int | None,
    basis: str | None,
    precap_status: str | None,
    cap_reason: str | None,
    own_abstain_reason: str | None,
    vote_statuses: Sequence[str],
    criterion_sha256: str | None,
) -> int:
    sources = evidence_sources
    row = AssessmentRow(
        entity_id=entity_id,
        criterion_id=criterion_id,
        status=extraction.status,
        confidence=None,
        rationale=extraction.rationale,
        rubric_version=rubric_version,
        extractor_model=extractor_model,
        verifier_model=verifier_model,
        decided_by=DECIDED_BY_AUTO,
        route_kind=route.kind,
        route_confidence=route.confidence,
        pipeline=pipeline,
        abstain_reason=abstain_reason,
        entity_brief_id=entity_brief_id,
        omitted_chunks=extraction.omitted,
        basis=basis,
        precap_status=precap_status,
        cap_reason=cap_reason,
        own_abstain_reason=own_abstain_reason,
        criterion_sha256=criterion_sha256,
        run_id=run_id,
    )
    session.add(row)
    session.flush()
    assessment_id: int = row.id
    located = {q.chunk_id for q in extraction.quotes if q.grounded and q.span is not None}
    chunks = {
        c.id: c
        for c in session.scalars(sa.select(ChunkRow).where(ChunkRow.id.in_(located)))
    } if located else {}  # fmt: skip
    for quote in extraction.quotes:
        tier, kind = sources.get(quote.chunk_id, (None, None))
        chunk = chunks.get(quote.chunk_id) if quote.grounded else None
        session.add(
            EvidenceRow(
                assessment_id=assessment_id,
                chunk_id=quote.chunk_id,
                quote=quote.text,
                grounded=quote.grounded,
                source_tier=tier,
                page_kind=kind,
                context=quote_context(chunk.text, quote.span, chunk.heading_path or ())
                if chunk is not None
                else None,
            )
        )
    for rank, chunk_id in enumerate(retrieved_chunk_ids):
        session.add(
            AssessmentRetrievalRow(assessment_id=assessment_id, chunk_id=chunk_id, rank=rank)
        )
    for sample, status in enumerate(vote_statuses):
        session.add(AssessmentVoteRow(assessment_id=assessment_id, sample=sample, status=status))
    return assessment_id


@dataclass(frozen=True)
class CurrentEvidence:
    """One evidence row of a current assessment."""

    chunk_id: int
    quote: str
    grounded: bool
    snapshot_id: int | None = None
    url: str | None = None
    fetched_at: datetime | None = None
    # SO-04: as stored (CV-08); None is unknown.
    source_tier: str | None = None
    page_kind: str | None = None
    id: int | None = field(default=None, compare=False)
    """``evidence.id``, which tells two equal quotes of a cell apart (PARTLY-781); None where the
    reader does not set it. Consumer: ``landscape export``, which does not print it."""


@dataclass(frozen=True)
class CurrentAssessment:
    """The latest assessment for one (entity, criterion, rubric version) with its evidence."""

    id: int
    entity_id: int
    criterion_id: str
    status: str
    confidence: float | None
    rationale: str
    rubric_version: str
    extractor_model: str
    verifier_model: str
    decided_by: str
    route_kind: str
    run_id: int
    created_at: datetime
    evidence: tuple[CurrentEvidence, ...]
    route_confidence: str | None = None
    abstain_reason: str | None = None
    basis: str | None = None
    precap_status: str | None = None
    """D-018: status before a cap lowered it (``assessment.precap_status``); None if uncapped."""
    cap_reason: str | None = None
    own_abstain_reason: str | None = None
    """SA-07: the extractor's own abstain reason (``assessment.own_abstain_reason``)."""
    criterion_sha256: str | None = None
    """SA-08: ``assessment.criterion_sha256``; None when not recorded (older rows)."""


def current_assessments(
    engine: Engine,
    *,
    entity_id: int | None = None,
    criterion_id: str | None = None,
    rubric_version: str | None = None,
) -> list[CurrentAssessment]:
    """Return the latest assessment per (entity, criterion, rubric version); read-only.

    The whole view as a list of :func:`iter_current_assessments`; same order and filters.
    """
    return list(
        iter_current_assessments(
            engine,
            entity_id=entity_id,
            criterion_id=criterion_id,
            rubric_version=rubric_version,
        )
    )


def iter_current_assessments(
    engine: Engine | Connection,
    *,
    entity_id: int | None = None,
    entity_ids: Sequence[int] | None = None,
    criterion_id: str | None = None,
    rubric_version: str | None = None,
    batch_size: int = 500,
) -> Iterator[CurrentAssessment]:
    """Yield the latest assessment per (entity, criterion, rubric version) in batches; read-only.

    Latest is the highest ``created_at``, ties broken by the highest ``id``. One windowed SQL
    statement (SQLite >= 3.25 and PostgreSQL) selects the rows, filters applied before ranking,
    fetched ``batch_size`` rows at a time; each batch's evidence is fetched with it, so at most
    one batch plus its evidence is held. Ordered by entity id, criterion id and rubric version.
    ``engine`` may be a ``Connection``: the stream then runs on it, so a caller can issue other
    reads on that same connection between rows instead of checking out a second one.
    ``entity_ids`` restricts the view to those entities (an empty sequence yields nothing
    without querying). Cells left on an entity folded into another (``entity.merged_into`` set,
    RD-00 :mod:`core.entity_merge`) are not current. The session stays open until the generator
    is exhausted or closed.
    Production callers: ``app.cli.run_export``, ``app.cli.run_scores_export`` and
    :func:`current_assessments`.
    """
    _validate_positive_int("batch_size", batch_size)
    if entity_id is not None:
        _validate_non_negative_int("entity_id", entity_id)
    validated_entity_ids = (
        None
        if entity_ids is None
        else _validate_id_sequence("entity_ids", "entity_id", entity_ids, allow_zero=True)
    )
    _validate_optional_non_blank_line("criterion_id", criterion_id)
    _validate_optional_non_blank_line("rubric_version", rubric_version)
    if validated_entity_ids is not None and not validated_entity_ids:
        return iter(())
    return _iter_current(
        engine, entity_id, validated_entity_ids, criterion_id, rubric_version, batch_size
    )


def merged_entities() -> sa.Select[Any]:
    """Ids of entities folded into another (RD-00 :mod:`core.entity_merge`); cells hidden."""
    return sa.select(Entity.id).where(sa.not_(not_merged_entity()))


def not_merged(entity_id: sa.orm.InstrumentedAttribute[int]) -> sa.ColumnElement[bool]:
    """RV-06: true when ``entity_id`` (an assessment's entity column) is not a merged entity.

    The one predicate every reader of current cells uses to drop cells left on a merged entity.
    """
    return sa.not_(entity_id.in_(merged_entities()))


def _iter_current(
    engine: Engine | Connection,
    entity_id: int | None,
    entity_ids: Sequence[int] | None,
    criterion_id: str | None,
    rubric_version: str | None,
    batch_size: int,
) -> Iterator[CurrentAssessment]:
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
    if entity_id is not None:
        inner = inner.where(a.entity_id == entity_id)
    if entity_ids is not None:
        inner = inner.where(a.entity_id.in_(list(entity_ids)))
    if criterion_id is not None:
        inner = inner.where(a.criterion_id == criterion_id)
    if rubric_version is not None:
        inner = inner.where(a.rubric_version == rubric_version)
    ranked = inner.subquery()
    table = AssessmentRow.__table__
    stmt = (
        sa.select(table)
        .join(ranked, ranked.c.id == table.c.id)
        .where(ranked.c.rank == 1)
        .order_by(table.c.entity_id, table.c.criterion_id, table.c.rubric_version)
        .execution_options(yield_per=batch_size)
    )
    with Session(engine) as session:
        for batch in session.execute(stmt).partitions():
            rows = list(batch)
            evidence = _evidence_for(session, [row.id for row in rows])
            for row in rows:
                yield CurrentAssessment(
                    id=row.id,
                    entity_id=row.entity_id,
                    criterion_id=row.criterion_id,
                    status=row.status,
                    confidence=row.confidence,
                    rationale=row.rationale,
                    rubric_version=row.rubric_version,
                    extractor_model=row.extractor_model,
                    verifier_model=row.verifier_model,
                    decided_by=row.decided_by,
                    route_kind=row.route_kind,
                    run_id=row.run_id,
                    created_at=row.created_at,
                    evidence=tuple(evidence.get(row.id, ())),
                    route_confidence=row.route_confidence,
                    abstain_reason=row.abstain_reason,
                    basis=row.basis,
                    precap_status=row.precap_status,
                    cap_reason=row.cap_reason,
                    own_abstain_reason=row.own_abstain_reason,
                    criterion_sha256=row.criterion_sha256,
                )


def _evidence_for(session: Session, ids: Sequence[int]) -> dict[int, list[CurrentEvidence]]:
    found: dict[int, list[CurrentEvidence]] = {}
    for start in range(0, len(ids), _IN_CHUNK):
        chunk = ids[start : start + _IN_CHUNK]
        # LEFT OUTER JOINs keep evidence whose chunk or snapshot row is absent (no FKs).
        stmt = (
            sa.select(EvidenceRow, SnapshotRow.id, SnapshotRow.final_url, SnapshotRow.fetched_at)
            .outerjoin(ChunkRow, ChunkRow.id == EvidenceRow.chunk_id)
            .outerjoin(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
            .where(EvidenceRow.assessment_id.in_(chunk))
            .order_by(EvidenceRow.assessment_id, EvidenceRow.id)
        )
        for ev, snapshot_id, url, fetched_at in session.execute(stmt):
            if ev.assessment_id is None:  # pragma: no cover - excluded by the IN filter
                continue
            found.setdefault(ev.assessment_id, []).append(
                CurrentEvidence(
                    ev.chunk_id,
                    ev.quote,
                    ev.grounded,
                    snapshot_id,
                    url,
                    fetched_at,
                    ev.source_tier,
                    ev.page_kind,
                    ev.id,
                )
            )
    return found
