"""Deterministic market presence extraction from stored chunks (MP-03).

A scope pack's optional ``presence_terms`` maps an uppercase alpha-2 country to literal terms.
:func:`compile_terms` builds one case-insensitive, word-boundary regex per scope;
:func:`extract_presence` streams each entity's chunks (``chunk.snapshot_id`` ->
``snapshot.entity_id``) in id order and returns one :class:`PresenceMatch` per matched
(entity, country) citing the lowest matching chunk id. No LLM, no type inference.
UK01-INCID-663: by default a match whose sentence (split on ``.!?`` or newline, bounded to
300 chars around the match) contains an :data:`INCIDENTAL_MARKERS` term does not count.
UK01-PRIM-664: a match on a list item line (``-``, ``*``, ``•`` or ``N.``) also checks the
nearest preceding non-list line (the list's lead-in, e.g. "our shipping hubs:").
Production caller: ``app.cli.run_presence_extract``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.chunk_store import ChunkRow, present_chunk
from core.snapshot_store import SnapshotRow

_STREAM_BATCH = 500
_SENTENCE_WINDOW = 300

# MP-749: bound regex alternation size and per-term length across pack validation and CLI runs.
MAX_PRESENCE_TERMS: Final = 500
MAX_PRESENCE_TERM_CHARS: Final = 120

INCIDENTAL_MARKERS: tuple[str, ...] = (
    "privacy",
    "personal data",
    "personal information",
    "European Economic Area",
    "data protection",
    "GDPR",
    "cookie",
    "cookies",
    "transfer of data",
    "transfers of data",
    "transferred of data",
    "adequacy",
    "regulation",
    "regulations",
    "regulatory",
    "certified",
    "certification",
    "accredited",
    "accreditation",
    "scheme",
    "shipping",
    "delivery",
    "delivered",
    "deliveries",
    "courier",
)
_INCIDENTAL = re.compile(
    rf"(?<!\w)(?:{'|'.join(re.escape(m) for m in INCIDENTAL_MARKERS)})(?!\w)", re.IGNORECASE
)
_BOUNDARY = re.compile(r"[.!?\n]")
_LIST_ITEM = re.compile(r"\s*(?:[-*\u2022]|\d+[.)])\s")


def _sentence(text: str, start: int, end: int) -> str:
    """The sentence containing ``text[start:end]``, bounded to 300 chars either side."""
    lo = max(0, start - _SENTENCE_WINDOW)
    hi = min(len(text), end + _SENTENCE_WINDOW)
    before = [m.end() for m in _BOUNDARY.finditer(text, lo, start)]
    after = _BOUNDARY.search(text, end, hi)
    return text[before[-1] if before else lo : after.start() if after else hi]


def _lead_in(text: str, start: int) -> str:
    """For a match on a list item line, the nearest preceding non-blank, non-item line."""
    line_start = text.rfind("\n", 0, start) + 1
    if not _LIST_ITEM.match(text, line_start):
        return ""
    lo = max(0, line_start - _SENTENCE_WINDOW)
    for line in reversed(text[lo:line_start].splitlines()):
        if line.strip() and not _LIST_ITEM.match(line):
            return line
    return ""


def is_incidental(text: str, start: int, end: int) -> bool:
    context = _sentence(text, start, end) + "\n" + _lead_in(text, start)
    return _INCIDENTAL.search(context) is not None


@dataclass(frozen=True)
class PresenceMatch:
    entity_id: int
    country: str
    chunk_id: int


@dataclass(frozen=True)
class CompiledTerms:
    pattern: re.Pattern[str]
    countries: Mapping[str, tuple[str, ...]]  # casefolded term -> countries


def compile_terms(presence_terms: Mapping[str, Sequence[str]]) -> CompiledTerms:
    """Compile all terms into one regex; a term shared by countries maps to each of them."""
    by_term: dict[str, set[str]] = {}
    for country, terms in presence_terms.items():
        for term in terms:
            stripped = term.strip()
            if not stripped:
                raise ValueError(f"presence_terms {country} has an empty or blank term")
            if len(stripped) > MAX_PRESENCE_TERM_CHARS:
                raise ValueError(
                    f"presence_terms {country} term exceeds {MAX_PRESENCE_TERM_CHARS} "
                    f"characters (got {len(stripped)})"
                )
            by_term.setdefault(stripped.casefold(), set()).add(country)
    if not by_term:
        raise ValueError("presence_terms must contain at least one term")
    if len(by_term) > MAX_PRESENCE_TERMS:
        raise ValueError(
            f"presence_terms has {len(by_term)} distinct terms, "
            f"exceeding maximum of {MAX_PRESENCE_TERMS}"
        )
    ordered = sorted(by_term, key=lambda t: (-len(t), t))  # longest first
    alternation = "|".join(re.escape(t) for t in ordered)
    pattern = re.compile(rf"(?<!\w)(?:{alternation})(?!\w)", re.IGNORECASE)
    return CompiledTerms(pattern, {t: tuple(sorted(c)) for t, c in by_term.items()})


def extract_presence(
    session: Session,
    compiled: CompiledTerms,
    entity_ids: Iterable[int],
    *,
    skip_incidental: bool = True,
    stats: dict[str, int] | None = None,
) -> list[PresenceMatch]:
    """Return matches sorted by (entity, country); one streamed chunk query per entity.

    With ``skip_incidental`` an incidental-context match is skipped and counted in
    ``stats["incidental_skipped"]`` when ``stats`` is given.
    """
    skipped = 0
    every = set().union(*compiled.countries.values()) if compiled.countries else set()
    found: list[PresenceMatch] = []
    for entity_id in entity_ids:
        first: dict[str, int] = {}
        stmt = (
            sa.select(ChunkRow.id, ChunkRow.text)
            .join(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
            .where(SnapshotRow.entity_id == entity_id, present_chunk())
            .order_by(ChunkRow.id)
            .execution_options(yield_per=_STREAM_BATCH)
        )
        result = session.execute(stmt)
        try:
            for chunk_id, text in result:
                for match in compiled.pattern.finditer(text):
                    countries = compiled.countries.get(match.group(0).casefold(), ())
                    if all(c in first for c in countries):
                        continue
                    if skip_incidental and is_incidental(text, match.start(), match.end()):
                        skipped += 1
                        continue
                    for country in compiled.countries.get(match.group(0).casefold(), ()):
                        first.setdefault(country, chunk_id)
                if len(first) == len(every):
                    break
        finally:
            result.close()
        found.extend(PresenceMatch(entity_id, c, first[c]) for c in sorted(first))
    if stats is not None:
        stats["incidental_skipped"] = stats.get("incidental_skipped", 0) + skipped
    return found
