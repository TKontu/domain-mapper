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
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine

from core.candidate_store import Candidate
from core.resolve import normalize_domain

MAX_BATCH = 1000
MAX_REFERENCE_BYTES: Final = 16 * 1024 * 1024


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


def load_reference(path: Path, *, max_bytes: int = MAX_REFERENCE_BYTES) -> frozenset[str]:
    """Read the reference file at ``path`` into a set of normalised domains.

    Streams line-by-line in binary mode, raising :class:`ReferenceFileError` if the file
    exceeds ``max_bytes`` or contains invalid UTF-8 or an unnormalisable line.
    """
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise ValueError(f"max_bytes must be an integer >= 1, got {max_bytes!r}")
    domains: set[str] = set()
    total_bytes = 0
    lineno = 0
    with path.open("rb") as fh:
        while True:
            remaining = max_bytes - total_bytes
            raw_bytes = fh.readline(remaining + 1)
            if not raw_bytes:
                break
            total_bytes += len(raw_bytes)
            if total_bytes > max_bytes:
                raise ReferenceFileError(f"reference file exceeds {max_bytes} bytes limit")
            lineno += 1
            try:
                raw = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ReferenceFileError(f"line {lineno}: invalid UTF-8: {exc.reason}") from exc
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
    if (
        isinstance(batch_size, bool)
        or not isinstance(batch_size, int)
        or not 1 <= batch_size <= MAX_BATCH
    ):
        raise ValueError(f"batch_size must be an integer in 1..{MAX_BATCH}")
    if isinstance(channels, (str, bytes, bytearray)):
        raise ValueError("channels must be a sequence of channel names, not a bare string/bytes")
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
