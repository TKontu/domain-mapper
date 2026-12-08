"""``attribute_value`` rows for quantitative attributes (AT-01).

ARCHITECTURE.md §2 (an Attribute is a typed int/float/enum/bool/date fact), §4 stage 8
(quantitative attributes) and §5: ``attribute_value(id, entity_id, attribute_id, value_json, unit,
confidence, run_id)``. :func:`record_attribute_value` validates a value against the scope pack's
:class:`core.scope_pack.Attribute` and appends one row; :func:`current_attribute_values` returns
the latest row per attribute for one entity.

The declarative base is ``core.runs.Base`` (reused, not duplicated), so ``core.runs.create_all``
creates the ``attribute_value`` table alongside the other tables. Schema migrations remain a
separate item. AT-05 links evidence: ``record_attribute_value(evidence=...)`` appends
``evidence`` rows with ``attribute_value_id`` set, and :func:`attribute_evidence_many` reads them
back in batches of <=500 ids. Both are unwired by design; attribute extraction is their production
caller.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, Session, mapped_column

from core.assessment_store import CurrentEvidence, EvidenceRow, check_basis
from core.runs import Base, Run
from core.scope_pack import Attribute
from core.source_tier import SOURCE_TIERS


class AttributeValueRow(Base):
    """One observed value for one entity attribute; append-only, one row per observation."""

    __tablename__ = "attribute_value"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Indexed without a foreign key, like screen_result.entity_id: the row outlives entity deletes.
    entity_id: Mapped[int] = mapped_column(index=True)
    attribute_id: Mapped[str] = mapped_column(sa.String(128), index=True)
    value_json: Mapped[Any] = mapped_column(sa.JSON)
    unit: Mapped[str | None] = mapped_column(sa.String(64))
    confidence: Mapped[float | None] = mapped_column()
    run_id: Mapped[int | None] = mapped_column(sa.ForeignKey("run.id"), index=True)
    # SO-04: stated / asserted (inferred later); NULL = not recorded.
    basis: Mapped[str | None] = mapped_column(sa.String(16))
    # SO-09: tier of a value read from a source without a chunk (``registry``); NULL otherwise.
    source_tier: Mapped[str | None] = mapped_column(sa.String(32))
    # REGTIER-02: register receipt of a register-tier value (source id/URL, read UTC, file sha256).
    register_source: Mapped[str | None] = mapped_column(sa.String(512))
    register_fetched_utc: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    register_sha256: Mapped[str | None] = mapped_column(sa.String(64))


def _checked_value(attribute: Attribute, value: object) -> Any:
    """Return the JSON-storable form of ``value``; raise ``ValueError`` if it is not valid.

    ``bool`` is a subclass of ``int``, so it is rejected explicitly for ``int`` and ``float``.
    A ``float`` attribute accepts a whole number and stores it as a float, so the value keeps its
    type across the JSON round trip. A ``date`` attribute accepts an ISO 8601 string or a
    :class:`datetime.date` (not a ``datetime``) and always stores the ISO date string.
    """
    kind = attribute.type
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(
                f"attribute {attribute.id!r} expects an int value, got {type(value).__name__}"
            )
        return value
    if kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(
                f"attribute {attribute.id!r} expects a float value, got {type(value).__name__}"
            )
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"attribute {attribute.id!r} expects a finite float value")
        return number
    if kind == "enum":
        if not isinstance(value, str):
            raise ValueError(
                f"attribute {attribute.id!r} expects an enum string, got {type(value).__name__}"
            )
        if attribute.values and value not in attribute.values:
            raise ValueError(
                f"attribute {attribute.id!r} expects one of {attribute.values!r}, got {value!r}"
            )
        return value
    if kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(
                f"attribute {attribute.id!r} expects a bool value, got {type(value).__name__}"
            )
        return value
    if kind == "str":
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"attribute {attribute.id!r} expects a non-empty string")
        return value
    if kind == "date":
        if isinstance(value, datetime):
            raise ValueError(f"attribute {attribute.id!r} expects an ISO 8601 date, got datetime")
        if isinstance(value, date):
            return value.isoformat()
        if not isinstance(value, str):
            raise ValueError(
                f"attribute {attribute.id!r} expects an ISO 8601 date, got {type(value).__name__}"
            )
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError(
                f"attribute {attribute.id!r} expects an ISO 8601 date, got {value!r}"
            ) from None
        return value
    raise ValueError(  # pragma: no cover - the Attribute Literal excludes other types
        f"attribute {attribute.id!r} has unsupported type {kind!r}"
    )


def record_attribute_value(
    session: Session,
    entity_id: int,
    attribute: Attribute,
    value: object,
    *,
    confidence: float | None = None,
    run_id: int | None = None,
    evidence: Sequence[tuple[int, str, bool]] = (),
    evidence_sources: Mapping[int, tuple[str | None, str | None]] | None = None,
    basis: str | None = None,
    source_tier: str | None = None,
    register_receipt: tuple[str, datetime, str] | None = None,
) -> int:
    """Validate ``value`` and append one ``attribute_value`` row; return its id.

    The value is checked against ``attribute`` before the session is touched, so an invalid value
    writes nothing. The row stores the validated ``value_json`` and the attribute's ``unit``. The
    caller owns the transaction; this function flushes but does not commit. Each
    ``(chunk_id, quote, grounded)`` in ``evidence`` appends one ``evidence`` row linked by
    ``attribute_value_id`` (``assessment_id`` NULL) in the same session. ``evidence_sources``
    (SO-04) maps a chunk id to ``(source_tier, page_kind)``, as in
    :func:`core.assessment_store.record_assessment`; chunks absent from it are stored NULL.
    ``basis`` (SO-04) is checked by :func:`core.assessment_store.check_basis` first.
    ``source_tier`` (SO-09) is the tier of the value itself when it has no chunk, e.g. a register
    value; it must be one of :data:`core.source_tier.SOURCE_TIERS`. ``register_receipt``
    (REGTIER-02) is ``(source id or URL, fetch UTC, response sha256)`` of a register value.
    """
    check_basis(basis)
    if source_tier is not None and source_tier not in SOURCE_TIERS:
        raise ValueError(f"unknown source tier {source_tier!r}")
    stored = _checked_value(attribute, value)
    row = AttributeValueRow(
        entity_id=entity_id,
        attribute_id=attribute.id,
        value_json=stored,
        unit=attribute.unit,
        confidence=confidence,
        run_id=run_id,
        basis=basis,
        source_tier=source_tier,
    )
    if register_receipt is not None:
        row.register_source, row.register_fetched_utc, row.register_sha256 = register_receipt
    session.add(row)
    session.flush()
    sources = evidence_sources or {}
    for chunk_id, quote, grounded in evidence:
        tier, kind = sources.get(chunk_id, (None, None))
        session.add(
            EvidenceRow(
                attribute_value_id=row.id,
                chunk_id=chunk_id,
                quote=quote,
                grounded=grounded,
                source_tier=tier,
                page_kind=kind,
            )
        )
    if evidence:
        session.flush()
    return row.id


ATTRIBUTE_EVIDENCE_BATCH = 500


def attribute_evidence_many(
    session: Session, attribute_value_ids: Sequence[int]
) -> dict[int, list[CurrentEvidence]]:
    """Return evidence per attribute value id, in evidence id order; read-only (AT-05).

    One query per <=500 ids; values without evidence are absent; empty input returns ``{}``
    without querying. Source tier and page kind are as stored (SO-04).
    """
    ids = list(attribute_value_ids)
    found: dict[int, list[CurrentEvidence]] = {}
    for start in range(0, len(ids), ATTRIBUTE_EVIDENCE_BATCH):
        stmt = (
            sa.select(EvidenceRow)
            .where(
                EvidenceRow.attribute_value_id.in_(ids[start : start + ATTRIBUTE_EVIDENCE_BATCH])
            )
            .order_by(EvidenceRow.attribute_value_id, EvidenceRow.id)
        )
        for ev in session.scalars(stmt):
            if ev.attribute_value_id is None:  # pragma: no cover - excluded by the IN filter
                continue
            found.setdefault(ev.attribute_value_id, []).append(
                CurrentEvidence(
                    ev.chunk_id,
                    ev.quote,
                    ev.grounded,
                    source_tier=ev.source_tier,
                    page_kind=ev.page_kind,
                )
            )
    return found


def current_attribute_values(session: Session, entity_id: int) -> dict[str, Any]:
    """Return ``entity_id``'s latest decoded value per attribute id; read-only.

    Latest is the highest ``id``. Only one entity's rows are read, and the query returns just the
    newest row per attribute rather than every version. An entity with no values yields ``{}``.
    """
    latest_ids = (
        sa.select(sa.func.max(AttributeValueRow.id).label("id"))
        .where(AttributeValueRow.entity_id == entity_id)
        .group_by(AttributeValueRow.attribute_id)
        .subquery()
    )
    stmt = (
        sa.select(AttributeValueRow.attribute_id, AttributeValueRow.value_json)
        .join(latest_ids, AttributeValueRow.id == latest_ids.c.id)
        .order_by(AttributeValueRow.attribute_id)
    )
    return {attribute_id: value for attribute_id, value in session.execute(stmt)}


def current_attribute_value_rows_many(
    session: Session, entity_ids: Sequence[int]
) -> dict[int, dict[str, tuple[int, Any, str | None, str | None]]]:
    """Return ``(attribute_value id, decoded value, unit, basis)`` of the latest row per attribute
    per entity.

    Read-only (AT-10, AT-11). One query for all ids (callers bound the ``IN`` list); latest is the
    highest ``id``; ``unit`` is the stored row's unit (``None`` when it has none); ``basis`` is the
    stored SO-04 mark (``None`` when not recorded); entities without values are absent; empty
    input returns ``{}`` without querying.
    Production caller: ``app.cli.run_attributes_export`` (to look up current-value evidence
    and unit).
    """
    if not entity_ids:
        return {}
    latest_ids = (
        sa.select(sa.func.max(AttributeValueRow.id).label("id"))
        .where(AttributeValueRow.entity_id.in_(list(entity_ids)))
        .group_by(AttributeValueRow.entity_id, AttributeValueRow.attribute_id)
        .subquery()
    )
    stmt = (
        sa.select(
            AttributeValueRow.entity_id,
            AttributeValueRow.attribute_id,
            AttributeValueRow.id,
            AttributeValueRow.value_json,
            AttributeValueRow.unit,
            AttributeValueRow.basis,
        )
        .join(latest_ids, AttributeValueRow.id == latest_ids.c.id)
        .order_by(AttributeValueRow.entity_id, AttributeValueRow.attribute_id)
    )
    result: dict[int, dict[str, tuple[int, Any, str | None, str | None]]] = {}
    for entity_id, attribute_id, row_id, value, unit, basis in session.execute(stmt):
        result.setdefault(entity_id, {})[attribute_id] = (row_id, value, unit, basis)
    return result


def attribute_value_receipts_many(
    session: Session, row_ids: Sequence[int]
) -> dict[int, dict[str, Any]]:
    """REGTIER-569: per ``attribute_value`` id with a value-level ``source_tier`` (SO-09), the
    tier and a receipt ``{run_id, stage, recorded_utc}`` from the writing run; a value with a
    register receipt (REGTIER-02) adds ``register_source``, ``register_fetched_utc``,
    ``register_sha256``.

    Read-only, one query; rows without ``source_tier`` are absent, and ``receipt`` is ``None``
    for a tiered row without a run. ``recorded_utc`` is the run's start (ISO 8601, UTC).
    Production caller: ``app.cli._entity_facts`` (export ``facts``).
    """
    if not row_ids:
        return {}
    stmt = (
        sa.select(
            AttributeValueRow.id,
            AttributeValueRow.source_tier,
            Run.id,
            Run.stage,
            Run.started_at,
            AttributeValueRow.register_source,
            AttributeValueRow.register_fetched_utc,
            AttributeValueRow.register_sha256,
        )
        .outerjoin(Run, AttributeValueRow.run_id == Run.id)
        .where(AttributeValueRow.id.in_(list(row_ids)), AttributeValueRow.source_tier.is_not(None))
    )
    result: dict[int, dict[str, Any]] = {}
    for row_id, tier, run_id, stage, started, reg_source, reg_utc, reg_sha in session.execute(stmt):
        receipt: dict[str, Any] | None = None
        if run_id is not None:
            when = started if started.tzinfo else started.replace(tzinfo=UTC)
            receipt = {
                "run_id": run_id,
                "stage": stage,
                "recorded_utc": when.astimezone(UTC).isoformat(),
            }
        if reg_source is not None:
            fetched = None
            if reg_utc is not None:
                aware = reg_utc if reg_utc.tzinfo else reg_utc.replace(tzinfo=UTC)
                fetched = aware.astimezone(UTC).isoformat()
            receipt = (receipt or {}) | {
                "register_source": reg_source,
                "register_fetched_utc": fetched,
                "register_sha256": reg_sha,
            }
        result[row_id] = {"source_tier": tier, "receipt": receipt}
    return result


def current_attribute_values_many(
    session: Session, entity_ids: Sequence[int]
) -> dict[int, dict[str, Any]]:
    """Return the latest decoded value per attribute for each of ``entity_ids``; read-only (AT-04).

    One query for all ids (callers bound the ``IN`` list; ``run_attributes_extract`` uses <=500).
    Latest is the highest ``id``; entities without values are absent; empty input returns ``{}``
    without querying. Delegates to :func:`current_attribute_value_rows_many`.
    """
    return {
        entity_id: {attribute_id: value for attribute_id, (_, value, _u, _b) in values.items()}
        for entity_id, values in current_attribute_value_rows_many(session, entity_ids).items()
    }
