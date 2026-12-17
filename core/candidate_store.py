"""``candidate`` rows: one per discovered name/URL observation (DS-02).

ARCHITECTURE.md §1 (Discover) outputs ``candidate(name, url, country_hint, segment_hint, channel,
query, found_at)``; §5 lists the table columns. :func:`record_candidates` inserts a batch in one
transaction and returns the row count.

Semantics:

* Append-only, no dedup: each search is a distinct observation; Resolve merges later.
* ``url`` or ``channel`` blank on any row raises :class:`ValueError` before a session opens, so
  nothing is written. Empty input returns 0 without opening a session.
* ``found_at`` must be timezone-aware; stored and read back as aware UTC (``UtcDateTime``).
* ``source_id`` (no FK to ``source`` yet) and ``resolved_entity_id`` (indexed, no FK) are
  nullable; country/segment hints are NULL for the search channel.

Production caller: ``landscape web-search --save`` (results bounded by ``--limit`` <= 100, so one
transaction is bounded). Consumer: the future Phase 1 Resolve row (unwired by design).
Migrations remain a separate item; ``core.runs.create_all`` creates the table.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column

from core.runs import Base
from core.snapshot_store import UtcDateTime

_BATCH = 500


class Candidate(Base):
    """One discovered candidate observation."""

    __tablename__ = "candidate"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(sa.Text)
    url: Mapped[str] = mapped_column(sa.Text)
    country_hint: Mapped[str | None] = mapped_column(sa.String(16))
    segment_hint: Mapped[str | None] = mapped_column(sa.String(255))
    channel: Mapped[str] = mapped_column(sa.String(64))
    # No foreign key yet: linking to the ``source`` catalogue is a later item.
    source_id: Mapped[int | None] = mapped_column()
    query: Mapped[str | None] = mapped_column(sa.Text)
    found_at: Mapped[datetime] = mapped_column(UtcDateTime())
    # Indexed without a foreign key: the entity table lands with Resolve.
    resolved_entity_id: Mapped[int | None] = mapped_column(index=True)
    # SA-03: per-query search counts, e.g. {"returned": 20, "kept": 10}; null for other channels.
    search_meta: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON)


@dataclass(frozen=True, slots=True)
class NewCandidate:
    """Input for one ``candidate`` row."""

    name: str
    url: str
    channel: str
    query: str | None
    found_at: datetime
    country_hint: str | None = None
    segment_hint: str | None = None
    source_id: int | None = None
    search_meta: dict[str, Any] | None = None


def _validate_candidate_row(i: int, row: object) -> None:
    if not isinstance(row, NewCandidate):
        raise ValueError(f"row {i}: expected NewCandidate, got {type(row).__name__}")
    if not isinstance(row.name, str):
        raise ValueError(f"row {i}: name must be a string, got {type(row.name).__name__}")
    for field_name, val in (("url", row.url), ("channel", row.channel)):
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"row {i}: {field_name} must not be blank")
        if "\r" in val or "\n" in val:
            raise ValueError(f"row {i}: {field_name} must not contain CR/LF")
    if (
        not isinstance(row.found_at, datetime)
        or row.found_at.tzinfo is None
        or row.found_at.utcoffset() is None
    ):
        raise ValueError(f"row {i}: found_at must be a timezone-aware datetime")
    if row.query is not None and not isinstance(row.query, str):
        raise ValueError(f"row {i}: query must be a string or None, got {type(row.query).__name__}")
    for field_name, hint in (
        ("country_hint", row.country_hint),
        ("segment_hint", row.segment_hint),
    ):
        if hint is not None:
            if not isinstance(hint, str) or not hint.strip():
                raise ValueError(f"row {i}: {field_name} must be a non-blank string or None")
            if "\r" in hint or "\n" in hint:
                raise ValueError(f"row {i}: {field_name} must not contain CR/LF")
    if row.source_id is not None and (
        isinstance(row.source_id, bool) or not isinstance(row.source_id, int) or row.source_id < 1
    ):
        raise ValueError(
            f"row {i}: source_id must be an integer >= 1 or None, got {row.source_id!r}"
        )
    if row.search_meta is not None and not isinstance(row.search_meta, dict):
        raise ValueError(
            f"row {i}: search_meta must be a dict or None, got {type(row.search_meta).__name__}"
        )


def record_candidates(engine: Engine, rows: Sequence[NewCandidate]) -> int:
    """Insert ``rows`` in order, in one transaction; return the number written."""
    if isinstance(rows, (str, bytes, bytearray)) or not isinstance(rows, Sequence):
        raise ValueError("rows must be a sequence of NewCandidate")
    for i, row in enumerate(rows):
        _validate_candidate_row(i, row)
    if not rows:
        return 0
    with Session(engine) as session, session.begin():
        for start in range(0, len(rows), _BATCH):
            session.add_all(
                Candidate(
                    name=r.name,
                    url=r.url,
                    country_hint=r.country_hint,
                    segment_hint=r.segment_hint,
                    channel=r.channel,
                    source_id=r.source_id,
                    query=r.query,
                    found_at=r.found_at,
                    resolved_entity_id=None,
                    search_meta=r.search_meta,
                )
                for r in rows[start : start + _BATCH]
            )
            session.flush()
    return len(rows)
