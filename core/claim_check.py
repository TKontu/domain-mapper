"""Claim verification against a register file (SO-02): matching, outcome rule and store.

ARCHITECTURE.md §4 stage 9 and §5 ``claim_check``. :func:`verify_claims` checks the current
assessments of every criterion with ``verify_with`` against the register the pack names and
appends one ``claim_check`` row per check. Assessments are not changed.

SO-07 ruling G: every current assessment is checked, including those whose status makes no claim
(silent cells); their row is a receipt only ("checked, not listed" is ``not_found``). For a claimed
cell the row's ``details_json`` also holds the derived ``adjusted_status`` (:func:`adjust_status`);
the assessment row itself keeps its status. No consumer reads ``adjusted_status`` yet.

The rule (:func:`check_claim`) prefers ``not_checkable`` when in doubt. Only a name that is equal
after :func:`normalise_name` matches; legal-form suffixes are kept, so ``X`` and ``X Ltd`` differ.
Where an entity is comes from ``market_presence``: ``hq`` and ``site`` rows place it in a country,
the other presence types only say that it works there. A checkable (high or medium) identifier
places it in the identifier's country too, exactly as an ``hq`` row would (SO-10, round 554);
low, ``name_matched_unconfirmed`` and ``ambiguous`` identifiers place nothing. Details record
``located_from`` (``presence``, ``identifier``, both or neither).

SO-10 (operator ruling "LM identifiers"): the ``entity_identifier`` store is read once per entity
page. An entity also matches by the ``legal_name`` of any identifier that is not ``ambiguous``,
and ``not_found`` ("checked, not listed") is kept only when the entity has a checkable (high or
medium) identifier; otherwise it becomes ``not_checkable`` with reason ``identifier_unconfirmed``
(:func:`gate_not_found`). Rule G sees the gated outcome.

Registers come in through :class:`Register`, a structural subset of the accreditation register
adapter, because core does not import adapters (D-006); ``app.cli.run_verify_claims`` is the
production caller and opens them.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from itertools import batched
from pathlib import Path, PurePosixPath
from typing import Any, Final, Protocol

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column

from core.assessment_store import UtcDateTime, iter_current_assessments
from core.entity_identifier_store import checkable, identifiers_many
from core.entity_store import iter_entities
from core.presence_store import presences_many
from core.runs import Base
from core.scope_pack import ScopePack, ScopePackError, Source

CONFIRMED: Final = "confirmed"
NOT_FOUND: Final = "not_found"
CONTRADICTED: Final = "contradicted"
NOT_CHECKABLE: Final = "not_checkable"
OUTCOMES: Final = (CONFIRMED, NOT_FOUND, CONTRADICTED, NOT_CHECKABLE)

RED_FLAG_ENTRY_STATUSES: Final = frozenset({"withdrawn", "suspended"})
"""Register entry statuses (adapter ``status`` values) that alone may lead to a red flag."""
OWN_PAGE_TIERS: Final = frozenset({"marketing_page", "formal_document"})
"""Evidence ``source_tier`` values from the entity's own site (CV-08); unknown does not count."""

BATCH: Final = 500
"""Entities per page; a page holds at most as many assessments of one criterion."""

_LOCATED = frozenset({"hq", "site"})
_CONFIDENCE_RANK: Final = ("high", "medium", "low", "name_matched_unconfirmed", "ambiguous")
_FIRST_LIMIT = 500


class ClaimCheckRow(Base):
    """One check of one assessment against one register; append-only."""

    __tablename__ = "claim_check"
    __table_args__ = (
        sa.CheckConstraint(
            "outcome IN (" + ", ".join(f"'{o}'" for o in OUTCOMES) + ")",
            name="ck_claim_check_outcome",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(sa.ForeignKey("assessment.id"), index=True)
    # Column ``registry`` of ARCHITECTURE.md §5; SQLAlchemy reserves that attribute name.
    source_id: Mapped[str] = mapped_column("registry", sa.String(128))
    outcome: Mapped[str] = mapped_column(sa.String(16))
    details_json: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    checked_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=lambda: datetime.now(UTC))


class Entry(Protocol):
    """What the rule reads of one register entry."""

    @property
    def register(self) -> str: ...
    @property
    def register_id(self) -> str: ...
    @property
    def organisation(self) -> str: ...
    @property
    def country(self) -> str | None: ...
    @property
    def status(self) -> str: ...
    @property
    def valid_from(self) -> date | None: ...
    @property
    def valid_until(self) -> date | None: ...
    @property
    def source_url(self) -> str: ...
    @property
    def scope_text(self) -> str: ...


class Register(Protocol):
    """A register searched by name; returns entries whose name contains ``organisation``."""

    def entries_for(self, organisation: str, *, limit: int) -> Sequence[Entry]: ...


@dataclass(frozen=True)
class RegisterCheck:
    """One ``verify_with`` source, opened, or the reason it was ``refused``.

    ``complete_for``: countries whose entries the pack declares complete; ``*`` is every country.
    ``scope_filter``: criterion id -> text an entry's scope must contain (case-folded) to count for
    that criterion; a criterion without a term takes any entry.
    """

    register: Register | None = None
    sha256: str | None = None
    complete_for: frozenset[str] = frozenset()
    scope_filter: Mapping[str, str] = field(default_factory=dict)
    refused: str | None = None


# --- validation -----------------------------------------------------------------


def _validate_date(name: str, value: object) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError(f"{name} must be a date (not datetime), got {value!r}")
    return value


def _validate_str_iterable(name: str, values: object) -> list[str]:
    if isinstance(values, (str, bytes, bytearray, Mapping)) or not isinstance(values, Iterable):
        raise ValueError(f"{name} must be an iterable of strings")
    items: list[str] = []
    for item in values:
        if not isinstance(item, str):
            raise ValueError(f"{name} items must be str, got {type(item).__name__}")
        items.append(item)
    return items


def _validate_outcome(outcome: object) -> str:
    if not isinstance(outcome, str) or outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of {', '.join(OUTCOMES)}, got {outcome!r}")
    return outcome


def _validate_positive_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def _validate_non_blank_line(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{name} must not contain CR or LF characters")
    return value


def _validate_id_sequence(name: str, item_name: str, values: object) -> list[int]:
    if isinstance(values, (str, bytes, bytearray, Mapping)) or not isinstance(values, Iterable):
        raise ValueError(f"{name} must be a sequence of integers >= 1")
    return [_validate_positive_int(item_name, item) for item in values]


# --- names ----------------------------------------------------------------------

_DROPPED = frozenset(".'’‘`´")


def normalise_name(name: str) -> str:
    """Fold case, Unicode forms, Latin accents, punctuation and whitespace of a full name.

    Dots, apostrophes, invisible characters and marks such as ® vanish (``A.B.`` is ``ab``); other
    punctuation separates words. ``+`` and other mathematical signs stay: they tell names apart.
    Letters without a decomposition (``ø``, ``ł``) stay too.
    """
    if not isinstance(name, str):
        raise ValueError(f"name must be a str, got {type(name).__name__}")
    kept = "".join(
        c for c in name if c not in _DROPPED and unicodedata.category(c) not in ("Cf", "So")
    )
    folded = unicodedata.normalize("NFKD", unicodedata.normalize("NFKD", kept).casefold())
    return " ".join(
        "".join(
            " " if unicodedata.category(c)[0] in "PZC" else c for c in folded if not "̀" <= c <= "ͯ"
        ).split()
    )


def exact_entries(register: Register, name: str) -> list[Entry]:
    """Return every entry whose full name equals ``name`` after :func:`normalise_name`.

    ``entries_for`` cuts its substring matches at ``limit``, so the search is repeated with a
    higher one until nothing was cut.
    """
    wanted = normalise_name(name)
    if not wanted:
        return []
    limit = _FIRST_LIMIT
    while len(found := register.entries_for(name, limit=limit)) >= limit:
        limit *= 4
    return [entry for entry in found if normalise_name(entry.organisation) == wanted]


# --- the rule -------------------------------------------------------------------


def check_claim(
    check: RegisterCheck,
    name: str,
    presences: Iterable[tuple[str, str]],
    check_date: date,
    *,
    criterion_id: str | None = None,
    other_names: Iterable[str] = (),
    identifier_countries: Iterable[str] = (),
) -> tuple[str, dict[str, Any]]:
    """Return ``(outcome, details)`` for one entity; ``presences`` are ``(country, type)`` pairs.

    ``other_names`` (identifier legal names) are matched as well as ``name``; an entry found under
    several names counts once. ``identifier_countries`` (of checkable identifiers) count as ``hq``
    presences.

    An entry in another country than every known presence is not a match, but only when the
    entity's own location is known. An entry whose scope lacks the criterion's ``scope_filter``
    text is not a match either (``other_scope_ids``).
    """
    if not isinstance(check, RegisterCheck):
        raise ValueError(f"check must be a RegisterCheck, got {type(check).__name__}")
    if not isinstance(name, str):
        raise ValueError(f"name must be a str, got {type(name).__name__}")
    _validate_date("check_date", check_date)
    if criterion_id is not None and not isinstance(criterion_id, str):
        raise ValueError(f"criterion_id must be a str or None, got {type(criterion_id).__name__}")
    extra_names = _validate_str_iterable("other_names", other_names)
    id_countries = _validate_str_iterable("identifier_countries", identifier_countries)

    matches: list[Entry] = []
    elsewhere: list[Entry] = []
    other_scope: list[Entry] = []
    term = check.scope_filter.get(criterion_id or "", "").casefold()

    def result(outcome: str, reason: str) -> tuple[str, dict[str, Any]]:
        return outcome, {
            "reason": reason,
            "check_date": check_date.isoformat(),
            "register_sha256": check.sha256,
            "matches": [_entry_details(entry) for entry in matches],
            "other_country_ids": [entry.register_id for entry in elsewhere],
            "located_from": located_from,
        } | ({"other_scope_ids": [entry.register_id for entry in other_scope]} if term else {})

    located_from: list[str] = []
    if check.register is None:
        return result(NOT_CHECKABLE, check.refused or "no_source")
    names: dict[str, str] = {}
    for candidate in (name, *extra_names):
        names.setdefault(normalise_name(candidate), candidate)
    names.pop("", None)
    if not names:
        return result(NOT_CHECKABLE, "name_unusable")
    known = list(presences)
    by_presence = any(kind in _LOCATED for _, kind in known)
    from_ids = [c.upper() for c in id_countries if c]
    known += [(c, "hq") for c in from_ids]
    located_from = (["presence"] if by_presence else []) + (["identifier"] if from_ids else [])
    anywhere = {country for country, _ in known}
    located = {country for country, kind in known if kind in _LOCATED}
    seen: set[tuple[str, str]] = set()
    entries: list[Entry] = []
    for candidate in names.values():
        for entry in exact_entries(check.register, candidate):
            if (key := (entry.register, entry.register_id)) not in seen:
                seen.add(key)
                entries.append(entry)
    for entry in entries:
        if term and term not in entry.scope_text.casefold():
            other_scope.append(entry)
            continue
        foreign = located and entry.country and entry.country.upper() not in anywhere
        (elsewhere if foreign else matches).append(entry)

    if matches:
        active = [
            e
            for e in matches
            if e.status == "active" and (e.valid_until is None or e.valid_until >= check_date)
        ]
        if any(e.valid_from is None or e.valid_from <= check_date for e in active):
            return result(CONFIRMED, "active_entry")
        if active:
            return result(NOT_CHECKABLE, "entry_not_valid_yet")
        return result(CONTRADICTED, "no_active_entry")
    if not check.complete_for:
        return result(NOT_CHECKABLE, "register_not_complete")
    if not located:
        return result(NOT_CHECKABLE, "country_unknown")
    if "*" not in check.complete_for and not located & check.complete_for:
        return result(NOT_CHECKABLE, "country_not_covered")
    return result(NOT_FOUND, "not_in_complete_register")


def check_entity(
    check: RegisterCheck,
    name: str,
    presences: Iterable[tuple[str, str]],
    identifiers: Iterable[Any],
    check_date: date,
    *,
    criterion_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Check one entity with its identifier rows: names, located countries, then the gate."""
    held = list(identifiers)
    return gate_not_found(
        *check_claim(
            check,
            name,
            presences,
            check_date,
            criterion_id=criterion_id,
            other_names=[
                i.legal_name for i in held if i.legal_name and i.confidence != "ambiguous"
            ],
            identifier_countries=[i.country for i in held if checkable(i.confidence)],
        ),
        [i.confidence for i in held],
    )


def gate_not_found(
    outcome: str, details: dict[str, Any], confidences: Iterable[str]
) -> tuple[str, dict[str, Any]]:
    """Keep ``not_found`` only with a checkable (high/medium) identifier confidence.

    Otherwise ``not_found`` becomes ``not_checkable`` with reason ``identifier_unconfirmed`` and
    ``identifier_confidence`` (the best one held, or ``none``). Other outcomes pass unchanged.
    """
    _validate_outcome(outcome)
    if not isinstance(details, dict):
        raise ValueError(f"details must be a dict, got {type(details).__name__}")
    held = set(_validate_str_iterable("confidences", confidences))
    if outcome != NOT_FOUND or any(checkable(c) for c in held):
        return outcome, details
    best = next((c for c in _CONFIDENCE_RANK if c in held), "none")
    return NOT_CHECKABLE, details | {
        "reason": "identifier_unconfirmed",
        "identifier_confidence": best,
    }


def _entry_details(entry: Entry) -> dict[str, str | None]:
    return {
        "register": entry.register,
        "register_id": entry.register_id,
        "status": entry.status,
        "country": entry.country,
        "valid_from": entry.valid_from.isoformat() if entry.valid_from else None,
        "valid_until": entry.valid_until.isoformat() if entry.valid_until else None,
        "source_url": entry.source_url,
        "scope": entry.scope_text or None,
    }


# --- rule G: register-adjusted status ------------------------------------------


def adjust_status(
    pack: ScopePack, status: str, outcome: str, details: Mapping[str, Any], *, own_page: bool
) -> tuple[str, str]:
    """Return ``(adjusted_status, reason)`` for one claimed status under SO-07 rule G.

    The register may only cap or lower. The top status of the scale (``strong``) needs
    ``confirmed`` and a claim from the entity's own pages (``own_page``); otherwise a top status is
    capped one step. The lowest status (``red_flag``) is reached only through ``contradicted`` with
    a matching entry whose status is in :data:`RED_FLAG_ENTRY_STATUSES`. ``contradicted`` without
    such an entry and ``not_found`` lower by ``rubric.register_step`` but stop above the lowest
    status. An original status at or below a target is kept, and an original lowest status is never
    lifted.
    """
    scale = sorted(
        (s for s in pack.rubric.status_scale if s.value is not None),
        key=lambda s: s.value or 0.0,
        reverse=True,
    )
    ids = [s.id for s in scale]
    if status not in ids or len(ids) < 2:
        return status, "not_on_scale"
    at = ids.index(status)
    bottom = len(ids) - 1
    if outcome == CONFIRMED:
        if own_page and at < bottom:
            return ids[0], "confirmed_own_page"
        return (ids[1], "capped_no_own_page") if at == 0 else (status, "confirmed")
    if outcome == CONTRADICTED and any(
        str(m.get("status", "")).lower() in RED_FLAG_ENTRY_STATUSES for m in details["matches"]
    ):
        return ids[bottom], "entry_withdrawn_or_suspended"
    if outcome in (CONTRADICTED, NOT_FOUND):
        if at >= bottom - 1:
            return status, outcome
        return ids[min(at + pack.rubric.register_step, bottom - 1)], outcome
    return (ids[1], "capped_not_confirmed") if at == 0 else (status, outcome)


def _own_page(evidence: Iterable[Any]) -> bool:
    return any(e.grounded and e.source_tier in OWN_PAGE_TIERS for e in evidence)


# --- the pack's source entry ----------------------------------------------------


def find_source(sources: Iterable[Source], source_id: str, *, adapter: str) -> Source | str:
    """Return the usable source ``source_id``, or the ``not_checkable`` reason it is refused.

    ``access`` and ``licence`` must both be recorded before a register is opened.
    """
    source = next((s for s in sources if s.id == source_id), None)
    if source is None:
        return "no_source"
    if source.role != "verification":
        return "source_role"
    if source.adapter != adapter:
        return "adapter_unsupported"
    if not (source.access or "").strip() or not (source.licence or "").strip():
        return "terms_missing"
    return source


def register_params(pack_dir: Path, source: Source) -> tuple[Path, frozenset[str]]:
    """Return the register file and the countries it is complete for, from ``source.params``.

    ``path`` is relative to the pack directory and stays in it, symbolic links included;
    ``complete`` (default false) speaks for the source's ``countries``. Raises
    :class:`~core.scope_pack.ScopePackError` otherwise.
    """
    where = f"sources.{source.id}.params"
    text = source.params.get("path")
    if not isinstance(text, str) or not text.strip():
        raise ScopePackError("sources.yaml", f"{where}.path must name the register file")
    relative = PurePosixPath(text)
    root = pack_dir.resolve()
    path = (root / relative).resolve()
    if relative.is_absolute() or ".." in relative.parts or not path.is_relative_to(root):
        raise ScopePackError("sources.yaml", f"{where}.path must stay inside the pack directory")
    complete = source.params.get("complete", False)
    if not isinstance(complete, bool):
        raise ScopePackError("sources.yaml", f"{where}.complete must be true or false")
    return path, frozenset(c.upper() for c in source.countries) if complete else frozenset()


def scope_filter(source: Source) -> dict[str, str]:
    """Return ``source.params.scope_filter`` (criterion id -> required scope text), default empty.

    Raises :class:`~core.scope_pack.ScopePackError` unless it maps ids to nonblank strings.
    """
    wanted = source.params.get("scope_filter", {})
    ok = isinstance(wanted, dict) and all(
        isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in wanted.items()
    )
    if not ok:
        raise ScopePackError(
            "sources.yaml",
            f"sources.{source.id}.params.scope_filter must map criterion ids to nonblank text",
        )
    return dict(wanted)


# --- store and loop -------------------------------------------------------------


def record_checks(
    session: Session, registry: str, found: Mapping[int, tuple[str, dict[str, Any]]]
) -> int:
    """Append one row per assessment id in ``found`` and return how many were new.

    All of ``found`` has one check date. A check equal to the newest stored one of the same
    assessment, registry, register content and check date is not repeated. Callers bound ``found``
    (at most :data:`BATCH`) and own the transaction.
    """
    _validate_non_blank_line("registry", registry)
    if not isinstance(found, Mapping):
        raise ValueError(f"found must be a mapping, got {type(found).__name__}")
    for aid, entry in found.items():
        _validate_positive_int("assessment_id", aid)
        if not isinstance(entry, tuple) or len(entry) != 2:
            raise ValueError(f"found[{aid!r}] must be a (outcome, details) 2-tuple")
        outcome, details = entry
        _validate_outcome(outcome)
        if not isinstance(details, dict):
            raise ValueError(f"details for assessment {aid} must be a dict")
        if "check_date" not in details or not isinstance(details["check_date"], str):
            raise ValueError(f"details for assessment {aid} must contain a str 'check_date'")
        if "register_sha256" not in details:
            raise ValueError(f"details for assessment {aid} must contain 'register_sha256'")
    if not found:
        return 0
    row = ClaimCheckRow
    check_date = next(iter(found.values()))[1]["check_date"]
    stored = {
        (r.assessment_id, r.details_json["register_sha256"]): (r.outcome, r.details_json)
        for r in session.execute(
            sa.select(row.assessment_id, row.outcome, row.details_json)
            .where(
                row.assessment_id.in_(list(found)),
                row.source_id == registry,
                row.details_json["check_date"].as_string() == check_date,
            )
            .order_by(row.id)
        )
    }
    new = [
        row(assessment_id=aid, source_id=registry, outcome=outcome, details_json=details)
        for aid, (outcome, details) in found.items()
        if stored.get((aid, details["register_sha256"])) != (outcome, details)
    ]
    session.add_all(new)
    return len(new)


def latest_checks(conn: sa.Connection, assessment_ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    """Newest ``claim_check`` per assessment id as one export ``register`` object; read-only.

    The object is the stored ``details_json`` plus ``registry`` and ``outcome``. Ids without a
    check are absent. Production caller: ``app.cli.run_export`` (one query per batch).
    """
    ids = _validate_id_sequence("assessment_ids", "assessment_id", assessment_ids)
    if not ids:
        return {}
    row = ClaimCheckRow
    out: dict[int, dict[str, Any]] = {}
    for aid, registry, outcome, details in conn.execute(
        sa.select(row.assessment_id, row.source_id, row.outcome, row.details_json)
        .where(row.assessment_id.in_(ids))
        .order_by(row.id)
    ):
        out[aid] = {"registry": registry, "outcome": outcome, **details}
    return out


def verify_claims(
    engine: Engine, pack: ScopePack, registers: Mapping[str, RegisterCheck], check_date: date
) -> Counter[str]:
    """Check the scope's current assessments; return counts per outcome, ``receipts``, ``stored``.

    ``registers`` has one entry per ``verify_with`` id of the pack. Entities are read in pages of
    :data:`BATCH`; per page and criterion the assessments of the pack's rubric version are read,
    checked and stored in one transaction. A status without a value on the pack's scale makes no
    claim: it is checked and stored as a receipt (``claim: false``, counted in ``receipts``, not
    per outcome) and keeps its status. A claimed status also gets ``original_status``,
    ``adjusted_status`` and ``adjust_reason`` (rule G, :func:`adjust_status`).
    """
    if not isinstance(pack, ScopePack):
        raise ValueError(f"pack must be a ScopePack, got {type(pack).__name__}")
    if not isinstance(registers, Mapping):
        raise ValueError(f"registers must be a mapping, got {type(registers).__name__}")
    _validate_date("check_date", check_date)
    criteria = [
        (c.id, c.verify_with) for t in pack.rubric.topics for c in t.criteria if c.verify_with
    ]
    for _, registry in criteria:
        if registry not in registers or not isinstance(registers[registry], RegisterCheck):
            raise ValueError(f"registers must map {registry!r} to a RegisterCheck")
    no_claim: Collection[str] = {s.id for s in pack.rubric.status_scale if s.value is None}
    counts: Counter[str] = Counter()
    if not criteria:
        return counts
    for page in batched(iter_entities(engine, pack.scope.id, batch=BATCH), BATCH):
        names = {entity.id: entity.name for entity in page}
        presences = presences_many(engine, list(names))
        identifiers = identifiers_many(engine, list(names))
        for criterion_id, registry in criteria:
            found: dict[int, tuple[str, dict[str, Any]]] = {}
            for row in iter_current_assessments(
                engine,
                entity_ids=list(names),
                criterion_id=criterion_id,
                rubric_version=pack.scope.version,
            ):
                outcome, details = check_entity(
                    registers[registry],
                    names[row.entity_id],
                    presences.get(row.entity_id, ()),
                    identifiers.get(row.entity_id, ()),
                    check_date,
                    criterion_id=criterion_id,
                )
                if row.status in no_claim:
                    details |= {"claim": False, "original_status": row.status}
                    counts["receipts"] += 1
                else:
                    adjusted, reason = adjust_status(
                        pack, row.status, outcome, details, own_page=_own_page(row.evidence)
                    )
                    details |= {
                        "claim": True,
                        "original_status": row.status,
                        "adjusted_status": adjusted,
                        "adjust_reason": reason,
                    }
                    counts[outcome] += 1
                found[row.id] = (outcome, details)
            with Session(engine) as session, session.begin():
                counts["stored"] += record_checks(session, registry, found)
    return counts
