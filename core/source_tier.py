"""Evidence source tier, own-site page kind and the tier ceilings of design §7 (CV-08).

``docs/reviews/convergence-design-236.md`` §7 and ``ARCHITECTURE.md`` "Source ceilings": each
evidence tier limits the confidence it can establish; there are no numeric weights and no
averaging. :func:`derive_source` labels an evidence chunk from its snapshot ``source_kind``, URL
path and ``heading_path`` with conservative defaults (an own-site page is ``marketing_page``; an
unrecognised page kind is ``None``). :func:`tier_ceiling` is the pure cap.

Connections: :func:`derive_source` / :func:`chunk_sources` are called by ``landscape assess``
(:func:`app.cli.run_assess`, through ``record_assessment``). :func:`tier_ceiling` is called by the
CV-05 inventory confidence rule (``core.understand``, via ``landscape understand``); the staged
confidence gate (CV-07) will call it too.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Final, Literal
from urllib.parse import urlsplit

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from core.chunk_store import ChunkRow
from core.snapshot_store import SnapshotRow

SOURCE_TIERS: Final = (
    "registry",
    "formal_document",
    "marketing_page",
    "third_party",
    "expert_note",
)
PAGE_KINDS: Final = ("dedicated", "about", "homepage", "navigation", "news")
OWN_SITE_SOURCE_KINDS: Final = frozenset({"web"})
"""Snapshot ``source_kind`` values that are the entity's own site (``app.cli._SOURCE_KIND``)."""

Ceiling = Literal["low", "medium", "high"]

_ABOUT: Final = frozenset({"about", "about-us", "aboutus", "company", "who-we-are", "team"})
_NEWS: Final = frozenset(
    {
        "news",
        "blog",
        "press",
        "media",
        "events",
        "jobs",
        "careers",
        "career",
        "references",
        "cases",
        "case-studies",
        "customers",
        "stories",
    }
)
_DEDICATED: Final = frozenset(
    {"services", "service", "products", "product", "solutions", "offering", "offerings"}
)
_NAV_HEADINGS: Final = frozenset({"menu", "main menu", "navigation", "footer", "sitemap"})
_IN_CHUNK: Final = 500


def derive_source(
    url: str | None, heading_path: Sequence[str] | None, source_kind: str | None
) -> tuple[str | None, str | None]:
    """``(source_tier, page_kind)`` for one evidence chunk; ``(None, None)`` if not own site.

    Only own-site snapshots are labelled (``marketing_page``); registry, PDF and third-party
    sources are not stored yet, so their tiers are never guessed. Page kind: a navigation/footer
    heading wins; then the URL path (root → ``homepage``; first non-language segment in a small
    neutral word list → ``about``/``news``/``dedicated``); anything else is ``None``.
    """
    if source_kind not in OWN_SITE_SOURCE_KINDS:
        return None, None
    tier = "marketing_page"
    if any(h.strip().lower() in _NAV_HEADINGS for h in heading_path or ()):
        return tier, "navigation"
    if not url:
        return tier, None
    path = urlsplit(url).path
    segments = [s.lower() for s in path.split("/") if s]
    if segments and len(segments[0]) == 2:  # language prefix such as /en/
        segments = segments[1:]
    if not segments:
        return tier, "homepage"
    head = segments[0]
    if head in _ABOUT:
        return tier, "about"
    if head in _NEWS:
        return tier, "news"
    if head in _DEDICATED:
        return tier, "dedicated"
    return tier, None


def chunk_sources(
    engine: Engine, chunk_ids: Iterable[int]
) -> dict[int, tuple[str | None, str | None]]:
    """:func:`derive_source` for each chunk id that exists (snapshot by join), in ``IN`` batches."""
    ids = sorted(set(chunk_ids))
    out: dict[int, tuple[str | None, str | None]] = {}
    with Session(engine) as session:
        for start in range(0, len(ids), _IN_CHUNK):
            stmt = (
                sa.select(
                    ChunkRow.id,
                    ChunkRow.heading_path,
                    SnapshotRow.final_url,
                    SnapshotRow.url,
                    SnapshotRow.source_kind,
                )
                .join(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
                .where(ChunkRow.id.in_(ids[start : start + _IN_CHUNK]))
            )
            for chunk_id, headings, final_url, url, kind in session.execute(stmt):
                out[chunk_id] = derive_source(final_url or url, headings, kind)
    return out


def chunk_pages(engine: Engine, chunk_ids: Iterable[int]) -> dict[int, tuple[str, datetime]]:
    """Snapshot ``(url, fetched_at)`` per chunk id, in ``IN`` batches (FE-09); read-only.

    ``url`` is ``final_url``, else ``url``. A chunk that is absent or has no snapshot is left out.
    Production caller: ``app.cli.run_offerings_export``.
    """
    ids = sorted(set(chunk_ids))
    out: dict[int, tuple[str, datetime]] = {}
    with Session(engine) as session:
        for start in range(0, len(ids), _IN_CHUNK):
            stmt = (
                sa.select(
                    ChunkRow.id, SnapshotRow.final_url, SnapshotRow.url, SnapshotRow.fetched_at
                )
                .join(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
                .where(ChunkRow.id.in_(ids[start : start + _IN_CHUNK]))
            )
            for chunk_id, final_url, url, fetched_at in session.execute(stmt):
                out[chunk_id] = (final_url or url, fetched_at)
    return out


def tier_ceiling(
    tier: str,
    page_kind: str | None,
    *,
    independent_quotes: int = 1,
    non_section_marker: bool = False,
    entity_is_actor: bool = False,
    formal_track_record: bool = False,
) -> Ceiling | None:
    """The highest confidence evidence of ``tier``/``page_kind`` can establish (design §7.2).

    ``independent_quotes`` counts quotes independent in the §7.3 sense (the caller decides
    independence). ``None`` means no ceiling (``expert_note``: as the expert states). An own-site
    page of unknown kind is capped ``low``. Called by ``core.understand``.
    """
    if tier not in SOURCE_TIERS:
        raise ValueError(f"unknown source tier {tier!r}")
    if page_kind is not None and page_kind not in PAGE_KINDS:
        raise ValueError(f"unknown page kind {page_kind!r}")
    if independent_quotes < 1:
        raise ValueError(f"independent_quotes must be >= 1, got {independent_quotes}")
    if tier in ("registry", "formal_document"):
        return "high"
    if tier == "expert_note":
        return None
    if tier == "third_party":
        return "medium" if formal_track_record else "low"
    if page_kind == "dedicated":
        return "high" if independent_quotes >= 2 else "medium"
    if page_kind in ("about", "homepage"):
        return "medium" if non_section_marker else "low"
    if page_kind == "news":
        return "medium" if entity_is_actor else "low"
    return "low"
