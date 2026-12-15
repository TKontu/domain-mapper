"""Tender awards matched to scope entities as a track record (TENDER-MATCH, r581).

Loop-manager ruling r581: an award winner is matched to an entity by a checkable business id
first, then by normalized name; only awards dated within the window (default five years) count;
the source tier is ``third_party``. :func:`match_award` is pure (no I/O): an exact identifier
match wins; otherwise the supplier name without its legal form must equal exactly one entity's
stored name or a legal name stored with its checkable identifiers (TENDER-717), and the legal forms
must agree (TENDER-716, :func:`same_company`): two different forms are two
companies, and a form only one side states is ``ambiguous``, as is a name of several entities, or
one that only equals a legal name without a legal form. An ambiguous name is never guessed.

:class:`TenderAwardMatchRow` is an additive table (``core.runs.create_all`` adds it, no
destructive migration): one row per ``(entity_id, notice_id)``, so a rerun stores nothing new.
A match is not yet a won award: the search field it uses also lists losing bidders. The notice
file decides (:func:`award_outcome`, TENDER-714) and only ``won`` rows reach the track record.
Producer: ``landscape tender-match`` (:func:`app.cli.run_tender_match`). Consumer:
``landscape export`` (``track_record`` per entity, :func:`track_records_many`).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import cached_property
from typing import Any, Final, Literal, Protocol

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
_SPELLED_FORMS: Final[Mapping[str, str]] = {
    "osakeyhtiö": "oy", "julkinen osakeyhtiö": "oyj", "kommandiittiyhtiö": "ky",
    "avoin yhtiö": "ay", "aktiebolag": "ab", "aktiebolaget": "ab", "aksjeselskap": "as",
    "aktieselskab": "as", "allmennaksjeselskap": "asa", "anpartsselskab": "aps",
    "limited": "ltd", "public limited company": "plc", "incorporated": "inc",
    "corporation": "corp", "company": "co", "gesellschaft mit beschränkter haftung": "gmbh",
    "aktiengesellschaft": "ag", "kommanditgesellschaft": "kg", "sp z o o": "sp zoo",
}  # fmt: skip
"""Legal forms in full, as folded words, and the :data:`LEGAL_FORMS` words they stand for."""
_PUNCT = re.compile(r"[^\w]+")

NameAgreement = Literal["same", "unclear", "different"]
Outcome = Literal["id", "name", "ambiguous", "unmatched"]
AwardOutcome = Literal["won", "lost", "not_known"]


@dataclass(frozen=True)
class MatchEntity:
    """One entity as the matcher sees it: its names and checkable identifier values.

    ``name`` is the stored name, often a page title; ``legal_names`` come with the identifiers.
    """

    id: int
    name: str
    identifiers: tuple[str, ...] = ()
    legal_names: tuple[str, ...] = ()

    @cached_property
    def _split_names(self) -> tuple[tuple[str, frozenset[str]], ...]:
        return tuple(split_legal_form(n) for n in (self.name, *self.legal_names))

    def agreement(self, name: tuple[str, frozenset[str]]) -> NameAgreement:
        """The best :func:`same_company` answer for a split name over all names of the entity.

        A legal name that states no legal form is at most ``unclear``: it can be a group's name.
        """
        stored, *legal = self._split_names
        found = {same_company(name, stored)}
        for own in legal:
            answer = same_company(name, own)
            found.add("unclear" if answer == "same" and not own[1] else answer)
        return "same" if "same" in found else "unclear" if "unclear" in found else "different"


@dataclass(frozen=True)
class Match:
    """A match outcome: matched entity ids (one for id/name, several for ambiguous)."""

    outcome: Outcome
    entity_ids: tuple[int, ...] = ()


def _words(name: str) -> list[str]:
    text = unicodedata.normalize("NFKC", name).casefold()
    text = re.sub(r"\([^)]*\)", " ", text)  # "(fictional)", "(publ)"
    return _PUNCT.sub(" ", text).split()


def normalise_supplier(name: str) -> str:
    """Fold a company name: NFKC casefold, punctuation to space, outer legal forms dropped.

    Two names with one fold can be two companies; :func:`same_company` compares the forms too.
    """
    words = _words(name)
    while len(words) > 1 and words[-1] in LEGAL_FORMS:
        words.pop()
    while len(words) > 1 and words[0] in LEGAL_FORMS:
        words.pop(0)
    return " ".join(words)


def _form(words: Sequence[str]) -> str | None:
    """The legal form these words are: in full, abbreviated, or as single letters ("b.v.")."""
    text = " ".join(words)
    if text in _SPELLED_FORMS:
        return _SPELLED_FORMS[text]
    if len(words) > 1:
        text = "".join(words) if all(len(w) == 1 for w in words) else ""
    return text if text in LEGAL_FORMS else None


def split_legal_form(name: str) -> tuple[str, frozenset[str]]:
    """The folded name without its outer legal forms, and those forms abbreviated.

    Before the name only one word counts as a form: "A.B. Gadget" starts with initials.
    """
    words = _words(name)
    forms: set[str] = set()
    size = 4  # words of the longest form
    while size:
        form = _form(words[-size:]) if len(words) > size else None
        if form is None:
            size -= 1
            continue
        forms.update(form.split())
        del words[-size:]
        size = 4
    while len(words) > 1 and (form := _form(words[:1])):
        forms.update(form.split())
        words.pop(0)
    return " ".join(words), frozenset(forms)


def same_company(a: tuple[str, frozenset[str]], b: tuple[str, frozenset[str]]) -> NameAgreement:
    """Compare two names split by :func:`split_legal_form`.

    ``unclear``: one name, but only one side states a form, or the forms agree only in part.
    """
    if not a[0] or a[0] != b[0] or (a[1] and b[1] and not a[1] & b[1]):
        return "different"
    return "same" if a[1] == b[1] else "unclear"


_FI_VAT = re.compile(r"fi(\d{8})")


def normalise_identifier(value: str) -> str:
    """Compare identifiers without case, spaces, dashes or dots.

    A Finnish VAT form ``FI12345678`` folds to the business id digits, so it equals ``1234567-8``.
    """
    text = re.sub(r"[\s\-.]", "", value).casefold()
    match = _FI_VAT.fullmatch(text)
    return match.group(1) if match else text


def match_award(
    supplier: str | None,
    winner_ids: Sequence[str],
    entities: Sequence[MatchEntity],
    *,
    winner_names: Sequence[str] = (),
) -> Match:
    """Match one award winner to entities: identifier first, then name and legal form.

    Every non-empty name in ``winner_names`` (plus ``supplier`` if present) is compared with every
    name of an entity (:meth:`MatchEntity.agreement`).
    """
    wanted = {normalise_identifier(v) for v in winner_ids if v.strip()}
    if wanted:
        by_id = sorted(
            {e.id for e in entities for i in e.identifiers if normalise_identifier(i) in wanted}
        )
        if len(by_id) == 1:
            return Match("id", (by_id[0],))
        if len(by_id) > 1:
            return Match("ambiguous", tuple(by_id))
    raw_names = (*winner_names, *([supplier] if supplier else ()))
    candidates = tuple(dict.fromkeys(n.strip() for n in raw_names if n and n.strip()))
    if not candidates:
        return Match("unmatched")
    split_candidates = tuple(split_legal_form(n) for n in candidates)
    compared = [(e.id, e.agreement(name)) for name in split_candidates for e in entities]
    by_name = sorted({i for i, agreement in compared if agreement != "different"})
    if not by_name:
        return Match("unmatched")
    if len(by_name) == 1 and (by_name[0], "same") in compared:
        return Match("name", (by_name[0],))
    return Match("ambiguous", tuple(by_name))


class Bidder(Protocol):
    """One organisation behind a tender, as the notice file names it."""

    @property
    def names(self) -> Sequence[str]: ...
    @property
    def identifiers(self) -> Sequence[str]: ...


class Tender(Protocol):
    """One lot tender: its lots, every member of the tendering party, and whether it is signed."""

    @property
    def lots(self) -> Sequence[str]: ...
    @property
    def bidders(self) -> Sequence[Bidder]: ...
    @property
    def signed(self) -> bool: ...


class NoticeTenders(Protocol):
    """What :func:`award_outcome` needs of a notice (:mod:`adapters.ted_notice` provides it).

    ``complete`` is true when every signed contract names its parties.
    """

    @property
    def tenders(self) -> Sequence[Tender]: ...
    @property
    def complete(self) -> bool: ...


def award_outcome(
    notice: NoticeTenders | None, entity: MatchEntity, matched_by: str
) -> AwardOutcome:
    """Say whether ``entity`` won: its tender, alone or in a consortium, is in a signed contract.

    Bidders are compared by identifier, or, when the match itself was by name, by the same names and
    legal forms as in :func:`match_award`.
    ``lost`` needs proof: every signed contract resolves to its parties and one covers a lot the
    entity tendered for. Anything else is ``not_known``.
    """
    if notice is None:
        return "not_known"
    ids = {normalise_identifier(i) for i in entity.identifiers} - {""}

    def same(bidder: Bidder) -> bool:
        if matched_by == "name":
            return any(entity.agreement(split_legal_form(n)) == "same" for n in bidder.names)
        return any(normalise_identifier(i) in ids for i in bidder.identifiers)

    mine = [t for t in notice.tenders if any(same(b) for b in t.bidders)]
    if any(t.signed for t in mine):
        return "won"
    signed_lots = {lot for t in notice.tenders if t.signed for lot in t.lots}
    if notice.complete and any(lot in signed_lots for t in mine for lot in t.lots):
        return "lost"
    return "not_known"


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
    """One TED award matched to one entity (third-party track record with receipt).

    ``outcome`` is ``won`` or ``lost``; NULL is not known, also for rows from before TENDER-714.
    """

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
    outcome: Mapped[str | None] = mapped_column(sa.String(16))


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
    outcome: AwardOutcome = "not_known"


def record_award_match(session: Session, match: AwardMatch, run_id: int | None) -> bool:
    """Store one match unless ``(entity_id, notice_id)`` exists; return whether it was added.

    An existing row only gains a won or lost outcome (with the match kind it was judged by); a
    not known outcome never replaces a known one.
    """
    if not match.notice_url.startswith("https://"):
        raise ValueError("notice_url must be https")
    outcome = None if match.outcome == "not_known" else match.outcome
    row = session.scalar(
        sa.select(TenderAwardMatchRow).where(
            TenderAwardMatchRow.entity_id == match.entity_id,
            TenderAwardMatchRow.notice_id == match.notice_id,
        )
    )
    if row is not None:
        if outcome is not None:
            row.outcome, row.matched_by = outcome, match.matched_by
            session.flush()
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
            outcome=outcome,
        )
    )
    session.flush()
    return True


def known_notices(
    session: Session, entity_ids: Iterable[int]
) -> dict[tuple[int, str], AwardOutcome]:
    """Outcome per ``(entity_id, notice_id)`` pair already stored for these entities."""
    ids = sorted(set(entity_ids))
    if not ids:
        return {}
    rows = session.execute(
        sa.select(
            TenderAwardMatchRow.entity_id,
            TenderAwardMatchRow.notice_id,
            TenderAwardMatchRow.outcome,
        ).where(TenderAwardMatchRow.entity_id.in_(ids))
    )
    known: dict[str | None, AwardOutcome] = {"won": "won", "lost": "lost"}
    return {(e, n): known.get(outcome, "not_known") for e, n, outcome in rows}


def track_records_many(
    session: Session, entity_ids: Iterable[int], today: date, years: int = DEFAULT_YEARS
) -> Mapping[int, dict[str, Any]]:
    """Per entity with won awards in the window: count, newest award (id, date, URL) and tier."""
    ids = sorted(set(entity_ids))
    if not ids:
        return {}
    rows = session.scalars(
        sa.select(TenderAwardMatchRow)
        .where(
            TenderAwardMatchRow.entity_id.in_(ids),
            TenderAwardMatchRow.outcome == "won",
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
