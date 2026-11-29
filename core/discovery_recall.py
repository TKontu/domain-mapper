"""Discovery recall against a reference list (DR-01).

Measures how many organisations on an operator-supplied reference list the stored ``candidate``
rows (ARCHITECTURE.md §1 Discover, §5) found, overall and per channel. Domains are matched with
:func:`core.resolve.normalize_domain`.

Reference file: one URL or domain per line; ``#`` comments and blank lines are ignored; a
scheme-less line is read as ``http://<line>``; duplicates after normalisation count once; a line
that does not normalise raises :class:`ReferenceFileError` naming its 1-based line number.

Scale: :func:`iter_candidate_urls` streams ``(url, channel)`` in id-keyed batches (<= 1000 rows);
:func:`discovery_recall` keeps only the found reference domains per channel, bounded by the
reference size. Production caller: ``landscape discovery-recall``.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy import Engine

from core.candidate_store import Candidate
from core.resolve import normalize_domain

MAX_BATCH = 1000


class ReferenceFileError(ValueError):
    """The reference file has an unusable line."""


@dataclass(frozen=True, slots=True)
class RecallResult:
    """Outcome of :func:`discovery_recall`; ``recall`` is ``None`` for an empty reference."""

    reference: int
    found: int
    missed: int
    recall: float | None
    by_channel: Mapping[str, int]
    missed_domains: tuple[str, ...]


def _normalize_line(line: str) -> str | None:
    if "://" not in line:
        line = f"http://{line}"
    return normalize_domain(line)


def load_reference(path: Path) -> frozenset[str]:
    """Read the reference file at ``path`` into a set of normalised domains."""
    domains: set[str] = set()
    with path.open(encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, start=1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            domain = _normalize_line(line)
            if domain is None:
                raise ReferenceFileError(f"line {lineno}: not a URL or domain: {line!r}")
            domains.add(domain)
    return frozenset(domains)


def iter_candidate_urls(
    engine: Engine, channels: Sequence[str] = (), batch_size: int = MAX_BATCH
) -> Iterator[tuple[str, str]]:
    """Yield ``(url, channel)`` for stored candidates in id order, ``batch_size`` rows a query."""
    if not 1 <= batch_size <= MAX_BATCH:
        raise ValueError(f"batch_size must be in 1..{MAX_BATCH}")
    last_id = 0
    while True:
        stmt = (
            sa.select(Candidate.id, Candidate.url, Candidate.channel)
            .where(Candidate.id > last_id)
            .order_by(Candidate.id)
            .limit(batch_size)
        )
        if channels:
            stmt = stmt.where(Candidate.channel.in_(list(channels)))
        with engine.connect() as conn:
            batch = conn.execute(stmt).all()
        if not batch:
            return
        for _, url, channel in batch:
            yield url, channel
        last_id = batch[-1][0]


def discovery_recall(
    reference_domains: Iterable[str], candidate_rows: Iterable[tuple[str, str]]
) -> RecallResult:
    """Score ``(url, channel)`` candidate rows against normalised ``reference_domains``."""
    reference = frozenset(reference_domains)
    per_channel: dict[str, set[str]] = {}
    for url, channel in candidate_rows:
        domain = normalize_domain(url)
        if domain is not None and domain in reference:
            per_channel.setdefault(channel, set()).add(domain)
    found = set().union(*per_channel.values()) if per_channel else set()
    total = len(reference)
    return RecallResult(
        reference=total,
        found=len(found),
        missed=total - len(found),
        recall=len(found) / total if total else None,
        by_channel={ch: len(d) for ch, d in sorted(per_channel.items())},
        missed_domains=tuple(sorted(reference - found)),
    )
