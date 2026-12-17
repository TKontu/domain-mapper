"""``entity_identifier`` rows: register identifiers with confidence and receipt (SO-10).

Operator ruling "LM identifiers" (HANDOFF.md): identifiers are loaded into their own store with a
confidence and a receipt; "checked, not listed" may be said only for high or medium confidence
(:func:`checkable`); an identifier not found in a register is stored as
``name_matched_unconfirmed``; an identifier the register lists for several candidates (to be told
apart by accreditation scope or site) is stored as ``ambiguous``, which is not checkable.
:func:`normalise_confidence` maps the CSV vocabulary to the stored one.
:func:`record_identifier` stores one idempotent
``(entity_id, scheme, country)`` row; :func:`identifiers_many` reads rows for many entities in one
query. The declarative base is ``core.runs.Base``, so ``core.runs.create_all`` creates the table.
Producer: ``app.cli.run_identifiers_load``. Consumer: ``core.claim_check.verify_claims`` (legal
name matching and the ``not_found`` gate).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column

from core.runs import Base

CONFIDENCES = ("high", "medium", "low", "name_matched_unconfirmed", "ambiguous")
_INPUT_CONFIDENCE = {
    "high": "high",
    "medium": "medium",
    "low": "low",
    "not found": "name_matched_unconfirmed",
    "name-only": "name_matched_unconfirmed",
    "name_matched_unconfirmed": "name_matched_unconfirmed",
    "ambiguous": "ambiguous",
}
_CHECKABLE = frozenset({"high", "medium"})
_COUNTRY = re.compile(r"[A-Z]{2}")


class EntityIdentifierRow(Base):
    """One register identifier of one entity in one country, with its confidence."""

    __tablename__ = "entity_identifier"
    __table_args__ = (sa.UniqueConstraint("entity_id", "scheme", "country"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[int] = mapped_column(sa.ForeignKey("entity.id"), index=True)
    country: Mapped[str] = mapped_column(sa.String(2))
    scheme: Mapped[str] = mapped_column(sa.String(32))
    value: Mapped[str] = mapped_column(sa.String(128))
    legal_name: Mapped[str | None] = mapped_column(sa.String(512))
    confidence: Mapped[str] = mapped_column(sa.String(32))
    method: Mapped[str] = mapped_column(sa.String(128))
    source: Mapped[str] = mapped_column(sa.String(2048))
    receipt_sha256: Mapped[str | None] = mapped_column(sa.String(64))
    checked_utc: Mapped[datetime] = mapped_column(sa.DateTime)


@dataclass(frozen=True)
class Identifier:
    """One identifier to record (validated by :func:`check_identifier`)."""

    entity_id: int
    country: str
    scheme: str
    value: str
    confidence: str
    method: str
    source: str
    checked_utc: datetime
    legal_name: str | None = None
    receipt_sha256: str | None = None


def checkable(confidence: str) -> bool:
    """True only for high/medium: the only confidences that allow "checked, not listed"."""
    return confidence in _CHECKABLE


def _validate_positive_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def _validate_entity_ids(entity_ids: object) -> list[int]:
    if isinstance(entity_ids, (str, bytes, bytearray)) or not isinstance(entity_ids, Iterable):
        raise ValueError("entity_ids must be an iterable of integers >= 1")
    return sorted({_validate_positive_int("entity_id", eid) for eid in entity_ids})


def normalise_confidence(text: str) -> str:
    """Map an input confidence (case-insensitive, outer space stripped) to a stored one.

    ``not found`` and ``name-only`` become ``name_matched_unconfirmed``; any value outside the
    vocabulary raises ``ValueError`` without echoing it.
    """
    if not isinstance(text, str):
        raise ValueError(
            "confidence must be one of high, medium, low, not found, name-only, ambiguous"
        )
    stored = _INPUT_CONFIDENCE.get(text.strip().casefold())
    if stored is None:
        raise ValueError(
            "confidence must be one of high, medium, low, not found, name-only, ambiguous"
        )
    return stored


def check_identifier(ident: Identifier) -> None:
    """Raise ``ValueError`` on a bad country, confidence, receipt or an empty required field."""
    if not isinstance(ident, Identifier):
        raise ValueError(f"ident must be an Identifier, got {type(ident).__name__}")
    _validate_positive_int("entity_id", ident.entity_id)
    if not isinstance(ident.country, str) or not _COUNTRY.fullmatch(ident.country):
        raise ValueError(f"country must be an uppercase alpha-2 code, got {ident.country!r}")
    if not isinstance(ident.confidence, str) or ident.confidence not in CONFIDENCES:
        raise ValueError(
            f"confidence must be one of {', '.join(CONFIDENCES)}, got {ident.confidence!r}"
        )
    for name in ("scheme", "method", "source"):
        val = getattr(ident, name)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"{name} must be a non-blank string")
        if "\r" in val or "\n" in val:
            raise ValueError(f"{name} must not contain CR/LF")
    if not isinstance(ident.value, str):
        raise ValueError(f"value must be a string, got {type(ident.value).__name__}")
    if "\r" in ident.value or "\n" in ident.value:
        raise ValueError("value must not contain CR/LF")
    # Not found in the register (or not told apart yet): possibly with no value.
    if not ident.value.strip() and ident.confidence not in (
        "name_matched_unconfirmed",
        "ambiguous",
    ):
        raise ValueError(
            "value must not be empty unless confidence is name_matched_unconfirmed or ambiguous"
        )
    if ident.legal_name is not None:
        if not isinstance(ident.legal_name, str):
            raise ValueError(
                f"legal_name must be a string or None, got {type(ident.legal_name).__name__}"
            )
        if "\r" in ident.legal_name or "\n" in ident.legal_name:
            raise ValueError("legal_name must not contain CR/LF")
    if not isinstance(ident.checked_utc, datetime):
        raise ValueError(f"checked_utc must be a datetime, got {type(ident.checked_utc).__name__}")
    if ident.receipt_sha256 is not None and (
        not isinstance(ident.receipt_sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", ident.receipt_sha256)
    ):
        raise ValueError("receipt_sha256 must be 64 lowercase hex characters")


def record_identifier(engine_or_session: Engine | Session, ident: Identifier) -> tuple[int, bool]:
    """Store one identifier (idempotent on entity, scheme, country); return ``(id, created)``.

    An existing row is overwritten with the new values. Validation runs first, so an invalid value
    writes nothing. Given a ``Session`` the caller owns the transaction; given an ``Engine`` it
    commits its own.
    """
    check_identifier(ident)
    if isinstance(engine_or_session, Session):
        return _record(engine_or_session, ident)
    with Session(engine_or_session) as session, session.begin():
        return _record(session, ident)


def _record(session: Session, ident: Identifier) -> tuple[int, bool]:
    row = session.scalar(
        sa.select(EntityIdentifierRow).where(
            EntityIdentifierRow.entity_id == ident.entity_id,
            EntityIdentifierRow.scheme == ident.scheme,
            EntityIdentifierRow.country == ident.country,
        )
    )
    created = row is None
    if row is None:
        row = EntityIdentifierRow(
            entity_id=ident.entity_id, scheme=ident.scheme, country=ident.country
        )
        session.add(row)
    row.value = ident.value
    row.legal_name = ident.legal_name
    row.confidence = ident.confidence
    row.method = ident.method
    row.source = ident.source
    row.receipt_sha256 = ident.receipt_sha256
    row.checked_utc = ident.checked_utc
    session.flush()
    return row.id, created


def identifiers_many(
    engine: Engine, entity_ids: Iterable[int]
) -> dict[int, Sequence[EntityIdentifierRow]]:
    """Return each requested entity's identifier rows (ordered by scheme, country) in one query."""
    ids = _validate_entity_ids(entity_ids)
    out: dict[int, list[EntityIdentifierRow]] = {i: [] for i in ids}
    if not ids:
        return dict(out)
    with Session(engine, expire_on_commit=False) as session:
        rows = session.scalars(
            sa.select(EntityIdentifierRow)
            .where(EntityIdentifierRow.entity_id.in_(ids))
            .order_by(
                EntityIdentifierRow.entity_id,
                EntityIdentifierRow.scheme,
                EntityIdentifierRow.country,
            )
        ).all()
        session.expunge_all()
    for row in rows:
        out[row.entity_id].append(row)
    return dict(out)
