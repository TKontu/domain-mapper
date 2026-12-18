"""DEDUPE-778: entities of one scope whose stored page text is the same (read-only).

One organisation resolved under two primary domains becomes two entities, and every paid step then
runs on both. :func:`find_duplicates` lists such pairs for a person to look at; it merges nothing
(:mod:`core.entity_merge` folds one named pair).

A text is one chunk of a current page as the other readers see it
(:func:`core.snapshot_store.latest_snapshot_ids`, :func:`core.chunk_store.present_chunk`), with
whitespace runs collapsed; blank ones are ignored. For a pair, ``shared`` is the number of distinct
texts both have and ``share`` is ``shared`` over the distinct texts of the entity with fewer.

A text held by more than :data:`MAX_HOLDERS` entities is boilerplate (a cookie notice, a platform's
legal page). It counts nowhere: not as shared and not in the distinct texts. So one text adds
at most ``MAX_HOLDERS * (MAX_HOLDERS - 1) / 2`` pairs, however many entities carry it.

Scale: entities and chunks are read by keyset, ``batch`` rows at a time. Memory holds one fixed-size
digest per distinct text with at most :data:`MAX_HOLDERS` entity ids, never the texts.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import combinations
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from core.chunk_store import ChunkRow, present_chunk
from core.entity_store import DEFAULT_BATCH, iter_entities
from core.snapshot_store import latest_snapshot_ids

MAX_HOLDERS: Final = 20
"""A text held by more entities than this is ignored as boilerplate."""

DEFAULT_MIN_SHARED: Final = 3
DEFAULT_MIN_SHARE: Final = 0.8
_DIGEST_BYTES: Final = 16


@dataclass(frozen=True, slots=True)
class DuplicatePair:
    """Two entities with the same stored text; ``first`` is the lower id."""

    first: int
    second: int
    first_status: str
    second_status: str
    shared: int
    first_texts: int
    second_texts: int

    @property
    def share(self) -> float:
        return self.shared / min(self.first_texts, self.second_texts)

    @property
    def into(self) -> int:
        """The suggested entity to keep: the one with more distinct texts, else the lower id."""
        return self.second if self.second_texts > self.first_texts else self.first

    @property
    def source(self) -> int:
        """The suggested entity to fold away."""
        return self.first if self.into == self.second else self.second


def check_options(min_shared: object, min_share: object, status: object) -> None:
    """Raise ``ValueError`` for a threshold or status that :func:`find_duplicates` refuses."""
    if isinstance(min_shared, bool) or not isinstance(min_shared, int) or min_shared < 1:
        raise ValueError(f"min-shared must be an integer >= 1, got {min_shared!r}")
    if (
        isinstance(min_share, bool)
        or not isinstance(min_share, int | float)
        or not math.isfinite(min_share)
        or not 0 <= min_share <= 1
    ):
        raise ValueError(f"min-share must be a number from 0 to 1, got {min_share!r}")
    if status is not None and (not isinstance(status, str) or not status.strip()):
        raise ValueError("status must be a non-blank string")


def _entity_digests(engine: Engine, entity_id: int, batch: int) -> Iterator[bytes]:
    """Digest of each non-blank current chunk of one entity, repeats included."""
    stmt = (
        sa.select(ChunkRow.id, ChunkRow.text)
        .where(ChunkRow.snapshot_id.in_(latest_snapshot_ids(entity_id)), present_chunk())
        .order_by(ChunkRow.id)
        .limit(batch)
    )
    last_id = 0
    while True:
        with Session(engine) as session:
            rows = session.execute(stmt.where(ChunkRow.id > last_id)).all()
        if not rows:
            return
        for _, text in rows:
            if normal := " ".join(text.split()):
                yield hashlib.blake2b(normal.encode(), digest_size=_DIGEST_BYTES).digest()
        last_id = rows[-1][0]


def find_duplicates(
    engine: Engine,
    scope_id: str,
    *,
    min_shared: int = DEFAULT_MIN_SHARED,
    min_share: float = DEFAULT_MIN_SHARE,
    status: str | None = None,
    batch: int = DEFAULT_BATCH,
) -> list[DuplicatePair]:
    """Pairs of unmerged entities of ``scope_id`` that reach both thresholds; see the module doc.

    Strongest first: greatest share, then most shared texts, then lowest ids. ``status`` keeps the
    pairs where at least one side has it; the other side may have any. Reads only.
    Caller: ``landscape entity-duplicates`` (:func:`app.cli.entity_duplicates`).
    """
    check_options(min_shared, min_share, status)
    statuses: dict[int, str] = {}
    # Entities come in id order, so each tuple is ascending; None marks an ignored text.
    holders: dict[bytes, tuple[int, ...] | None] = {}
    for entity in iter_entities(engine, scope_id, batch=batch):
        statuses[entity.id] = entity.status
        for digest in _entity_digests(engine, entity.id, batch):
            held = holders.get(digest, ())
            if held is None or (held and held[-1] == entity.id):
                continue
            holders[digest] = (*held, entity.id) if len(held) < MAX_HOLDERS else None

    texts: Counter[int] = Counter()
    shared: Counter[tuple[int, int]] = Counter()
    for held in holders.values():
        if held is not None:
            texts.update(held)
            shared.update(combinations(held, 2))

    pairs = [
        DuplicatePair(a, b, statuses[a], statuses[b], count, texts[a], texts[b])
        for (a, b), count in shared.items()
        if count >= min_shared and (status is None or status in (statuses[a], statuses[b]))
    ]
    return sorted(
        (p for p in pairs if p.share >= min_share),
        key=lambda p: (-p.share, -p.shared, p.first, p.second),
    )
