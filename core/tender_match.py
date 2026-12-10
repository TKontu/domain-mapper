"""Tender awards matched to scope entities as a track record (TENDER-MATCH, r581).

Loop-manager ruling r581: an award winner is matched to an entity by a checkable business id
first, then by normalized name; only awards dated within the window (default five years) count;
the source tier is ``third_party``. :func:`match_award` is pure (no I/O): an exact identifier
match wins; otherwise the supplier name, folded by :func:`normalise_supplier` (case, punctuation,
legal-form suffixes such as oy/oyj/ab/ltd/gmbh), must equal exactly one entity's folded name. A
name shared by several entities is ``ambiguous`` and never guessed.

:class:`TenderAwardMatchRow` is an additive table (``core.runs.create_all`` adds it, no
destructive migration): one row per ``(entity_id, notice_id)``, so a rerun stores nothing new.
Producer: ``landscape tender-match`` (:func:`app.cli.run_tender_match`). Consumer:
``landscape export`` (``track_record`` per entity, :func:`track_records_many`).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final, Literal

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, Session, mapped_column

from core.runs import Base

SOURCE_TIER: Final = "third_party"
DEFAULT_YEARS: Final = 5
LEGAL_FORMS: Final = frozenset(
    {
        "oy", "oyj", "ab", "abp", "ky", "ay", "as", "asa", "aps", "ltd", "limited", "plc", "llc",
        "inc", "corp", "co", "gmbh", "ag", "kg", "bv", "nv", "sa", "sas", "sarl", "srl", "spa",
        "sp", "zoo", "oü", "uab", "sia", "ehf",
    }
)  # fmt: skip
_PUNCT = re.compile(r"[^\w]+")

Outcome = Literal["id", "name", "ambiguous", "unmatched"]


@dataclass(frozen=True)
class MatchEntity:
    """One entity as the matcher sees it: name and checkable identifier values."""

    id: int
    name: str
    identifiers: tuple[str, ...] = ()


@dataclass(frozen=True)
class Match:
    """A match outcome: matched entity ids (one for id/name, several for ambiguous)."""

    outcome: Outcome
    entity_ids: tuple[int, ...] = ()


def normalise_supplier(name: str) -> str:
    """Fold a company name: NFKC casefold, punctuation to space, trailing legal forms dropped."""
    text = unicodedata.normalize("NFKC", name).casefold()
    text = re.sub(r"\([^)]*\)", " ", text)  # "(fictional)", "(publ)"
    words = _PUNCT.sub(" ", text).split()
    while len(words) > 1 and words[-1] in LEGAL_FORMS:
        words.pop()
    while len(words) > 1 and words[0] in LEGAL_FORMS:
        words.pop(0)
    return " ".join(words)


_FI_VAT = re.compile(r"fi(\d{8})")


def normalise_identifier(value: str) -> str:
    """Compare identifiers without case, spaces, dashes or dots.

    A Finnish VAT form ``FI12345678`` folds to the business id digits, so it equals ``1234567-8``.
    """
    text = re.sub(r"[\s\-.]", "", value).casefold()
    match = _FI_VAT.fullmatch(text)
    return match.group(1) if match else text


def match_award(
    supplier: str | None, winner_ids: Sequence[str], entities: Sequence[MatchEntity]
) -> Match:
    """Match one award winner to entities: identifier first, then normalized name."""
    wanted = {normalise_identifier(v) for v in winner_ids if v.strip()}
    if wanted:
        by_id = sorted(
            {e.id for e in entities for i in e.identifiers if normalise_identifier(i) in wanted}
        )
        if len(by_id) == 1:
            return Match("id", (by_id[0],))
        if len(by_id) > 1:
            return Match("ambiguous", tuple(by_id))
    folded = normalise_supplier(supplier or "")
    if not folded:
        return Match("unmatched")
    by_name = sorted({e.id for e in entities if normalise_supplier(e.name) == folded})
    if len(by_name) == 1:
        return Match("name", (by_name[0],))
    if by_name:
        return Match("ambiguous", tuple(by_name))
    return Match("unmatched")


def window_start(today: date, years: int = DEFAULT_YEARS) -> date:
    """First day counted: the same calendar day ``years`` back (28 Feb for 29 Feb)."""
    try:
        return today.replace(year=today.year - years)
    except ValueError:
        return today.replace(year=today.year - years, day=28)


def in_window(award_date: date | None, today: date, years: int = DEFAULT_YEARS) -> bool:
    """True when the award is dated on/after :func:`window_start` and not in the future."""
    return award_date is not None and window_start(today, years) <= award_date <= today


class TenderAwardMatchRow(Base):
    """One TED award matched to one entity (third-party track record with receipt)."""

    __tablename__ = "tender_award_match"
    __table_args__ = (sa.UniqueConstraint("entity_id", "notice_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[int] = mapped_column(sa.ForeignKey("entity.id"), index=True)
    notice_id: Mapped[str] = mapped_column(sa.String(64))
    notice_url: Mapped[str] = mapped_column(sa.String(2048))
    supplier: Mapped[str | None] = mapped_column(sa.String(512))
    buyer: Mapped[str | None] = mapped_column(sa.String(512))
    award_date: Mapped[date | None] = mapped_column(sa.Date)
    matched_by: Mapped[str] = mapped_column(sa.String(16))
    source: Mapped[str] = mapped_column(sa.String(128))
    source_tier: Mapped[str] = mapped_column(sa.String(32))
    fetched_utc: Mapped[datetime] = mapped_column(sa.DateTime)
    run_id: Mapped[int | None] = mapped_column(sa.Integer)


@dataclass(frozen=True)
class AwardMatch:
    """One matched award to store."""

    entity_id: int
    notice_id: str
    notice_url: str
    supplier: str | None
    buyer: str | None
    award_date: date | None
    matched_by: str
    source: str
    fetched_utc: datetime


def record_award_match(session: Session, match: AwardMatch, run_id: int | None) -> bool:
    """Store one match unless ``(entity_id, notice_id)`` exists; return whether it was added."""
    if not match.notice_url.startswith("https://"):
        raise ValueError("notice_url must be https")
    exists = session.scalar(
        sa.select(TenderAwardMatchRow.id).where(
            TenderAwardMatchRow.entity_id == match.entity_id,
            TenderAwardMatchRow.notice_id == match.notice_id,
        )
    )
    if exists is not None:
        return False
    session.add(
        TenderAwardMatchRow(
            entity_id=match.entity_id,
            notice_id=match.notice_id,
            notice_url=match.notice_url,
            supplier=match.supplier,
            buyer=match.buyer,
            award_date=match.award_date,
            matched_by=match.matched_by,
            source=match.source,
            source_tier=SOURCE_TIER,
            fetched_utc=match.fetched_utc,
            run_id=run_id,
        )
    )
    session.flush()
    return True


def known_notices(session: Session, entity_ids: Iterable[int]) -> set[tuple[int, str]]:
    """``(entity_id, notice_id)`` pairs already stored for these entities."""
    ids = sorted(set(entity_ids))
    if not ids:
        return set()
    rows = session.execute(
        sa.select(TenderAwardMatchRow.entity_id, TenderAwardMatchRow.notice_id).where(
            TenderAwardMatchRow.entity_id.in_(ids)
        )
    )
    return {(e, n) for e, n in rows}


def track_records_many(
    session: Session, entity_ids: Iterable[int], today: date, years: int = DEFAULT_YEARS
) -> Mapping[int, dict[str, Any]]:
    """Per entity with awards in the window: count, newest award (id, date, URL) and tier."""
    ids = sorted(set(entity_ids))
    if not ids:
        return {}
    rows = session.scalars(
        sa.select(TenderAwardMatchRow)
        .where(
            TenderAwardMatchRow.entity_id.in_(ids),
            TenderAwardMatchRow.award_date >= window_start(today, years),
            TenderAwardMatchRow.award_date <= today,
        )
        .order_by(
            TenderAwardMatchRow.entity_id,
            TenderAwardMatchRow.award_date.desc(),
            TenderAwardMatchRow.notice_id,
        )
    ).all()
    out: dict[int, dict[str, Any]] = {}
    for row in rows:
        rec = out.get(row.entity_id)
        if rec is None:
            out[row.entity_id] = {
                "count": 1,
                "years": years,
                "source_tier": row.source_tier,
                "newest": {
                    "notice_id": row.notice_id,
                    "award_date": row.award_date.isoformat() if row.award_date else None,
                    "buyer": row.buyer,
                    "url": row.notice_url,
                },
            }
        else:
            rec["count"] += 1
    return out
