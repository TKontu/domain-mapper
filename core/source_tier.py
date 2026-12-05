"""Evidence source tier, own-site page kind and the tier ceilings of design §7 (CV-08).

``docs/reviews/convergence-design-236.md`` §7 and ``ARCHITECTURE.md`` "Source ceilings": each
evidence tier limits the confidence it can establish; there are no numeric weights and no
averaging. :func:`derive_source` labels an evidence chunk from its snapshot ``source_kind``, URL
path and ``heading_path`` with conservative defaults (an own-site page is ``marketing_page``; an
unrecognised page kind is ``None``). :func:`tier_ceiling` is the pure cap.

Formal documents (SO-06): an own-site PDF is a ``formal_document`` when a term of the pack's
``formal_documents`` is in its file name or in its title, else a ``marketing_page``. A term matches
as in ``core.links.fold_link_term``. That tier lifts the confidence ceiling to ``high``, so whatever
is in doubt does not count: directory names, body text, and any heading not known to be the first of
the document (:func:`_title`). With an empty list nothing is looked up.

Connections: :func:`derive_source` / :func:`chunk_sources` are called by ``landscape assess``
(:func:`app.cli.run_assess`, through ``record_assessment``) and ``landscape understand``
(``core.understand``). :func:`formal_documents` and :func:`labels_changed` decide which units of
both commands a changed label reopens (``app.cli``). :func:`tier_ceiling` is called by the
CV-05 inventory confidence rule (``core.understand``, via ``landscape understand``); the staged
confidence gate (CV-07) will call it too.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Final, Literal
from urllib.parse import unquote, urlsplit

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from core.chunk_store import ChunkRow
from core.links import fold_link_term, matches_link_terms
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

FORMAL_DOCUMENT: Final = "formal_document"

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
_Snapshot = tuple[int, str, str, str, str]
_SNAPSHOT: Final = (
    SnapshotRow.id,
    SnapshotRow.final_url,
    SnapshotRow.url,
    SnapshotRow.content_type,
    SnapshotRow.source_kind,
)


def derive_source(
    url: str | None,
    heading_path: Sequence[str] | None,
    source_kind: str | None,
    *,
    formal: bool = False,
) -> tuple[str | None, str | None]:
    """``(source_tier, page_kind)`` for one evidence chunk; ``(None, None)`` if not own site.

    Only own-site snapshots are labelled: ``formal_document`` without a page kind when ``formal``
    (the caller applied the rule of the module doc), else ``marketing_page``. Registry and
    third-party sources are not stored yet, so their tiers are never guessed. Page kind: a
    navigation/footer
    heading wins; then the URL path (root → ``homepage``; first non-language segment in a small
    neutral word list → ``about``/``news``/``dedicated``); anything else is ``None``.
    """
    if source_kind not in OWN_SITE_SOURCE_KINDS:
        return None, None
    if formal:
        return FORMAL_DOCUMENT, None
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


def _file_name(url: str) -> str:
    """Last path segment of ``url``, percent-decoded; an encoded ``/`` ends a directory name too."""
    return unquote(urlsplit(url).path.rsplit("/", 1)[-1]).rsplit("/", 1)[-1]


def _title(heading_path: Sequence[str] | None, char_start: int) -> str:
    """The first heading of a page whose first chunk is this one; empty when that is unknown.

    ``heading_path`` alone does not tell: a heading followed at once by one of the same level is
    in no path, and a merged chunk keeps only the headings its sections share. So the headings of
    the path (``# A``, ``## B``, a blank line after each, as ``adapters.mineru`` writes them) must
    fill all of the page before the chunk's text; one more heading never fits.
    """
    headings = heading_path or ()
    room = sum(len(text) + level + 3 for level, text in enumerate(headings, start=1))
    return headings[0] if headings and char_start <= room else ""


def _formal_snapshots(
    session: Session,
    snapshots: Iterable[_Snapshot],
    formal_terms: Sequence[str],
) -> dict[int, str]:
    """``id -> URL`` of the formal documents among ``snapshots``, rows of :data:`_SNAPSHOT`.

    The first chunk is read in ``IN`` batches, for PDFs whose file name does not decide.
    """
    folded = tuple(filter(None, map(fold_link_term, formal_terms)))
    if not folded:
        return {}
    formal: dict[int, str] = {}
    unnamed: dict[int, str] = {}
    for sid, final_url, url, content_type, kind in snapshots:
        media = content_type.split(";")[0].strip().lower()
        if kind in OWN_SITE_SOURCE_KINDS and media == "application/pdf":
            page = final_url or url
            named = matches_link_terms("", _file_name(page), folded)
            (formal if named else unnamed)[sid] = page
    ids = sorted(unnamed)
    for start in range(0, len(ids), _IN_CHUNK):
        stmt = sa.select(ChunkRow.snapshot_id, ChunkRow.heading_path, ChunkRow.char_start).where(
            ChunkRow.snapshot_id.in_(ids[start : start + _IN_CHUNK]),
            ChunkRow.seq == 0,
            ChunkRow.page == 1,
        )
        for sid, headings, char_start in session.execute(stmt):
            if matches_link_terms("", _title(headings, char_start), folded):
                formal[sid] = unnamed[sid]
    return formal


def chunk_sources(
    engine: Engine, chunk_ids: Iterable[int], formal_terms: Sequence[str]
) -> dict[int, tuple[str | None, str | None]]:
    """:func:`derive_source` for each chunk id that exists (snapshot by join), in ``IN`` batches.

    ``formal_terms`` is the pack's ``formal_documents``."""
    ids = sorted(set(chunk_ids))
    out: dict[int, tuple[str | None, str | None]] = {}
    with Session(engine) as session:
        for start in range(0, len(ids), _IN_CHUNK):
            stmt = (
                sa.select(ChunkRow.id, ChunkRow.heading_path, *_SNAPSHOT)
                .join(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
                .where(ChunkRow.id.in_(ids[start : start + _IN_CHUNK]))
            )
            rows = session.execute(stmt).all()
            formal = _formal_snapshots(session, {r[2]: r[2:] for r in rows}.values(), formal_terms)
            for chunk_id, headings, sid, final_url, url, _, kind in rows:
                out[chunk_id] = derive_source(
                    final_url or url, headings, kind, formal=sid in formal
                )
    return out


def formal_documents(
    engine: Engine, chunk_ids: Iterable[int], formal_terms: Sequence[str]
) -> list[str]:
    """Sorted URLs of the formal documents that hold ``chunk_ids``, in ``IN`` batches (SO-06).

    Part of the unit hashes of ``landscape assess`` and ``landscape understand`` (``app.cli``) when
    not empty: URLs, not ids, so that an identical re-crawl keeps the hash.
    """
    ids = sorted(set(chunk_ids)) if formal_terms else []
    found: set[str] = set()
    with Session(engine) as session:
        for start in range(0, len(ids), _IN_CHUNK):
            stmt = (
                sa.select(*_SNAPSHOT)
                .join(ChunkRow, ChunkRow.snapshot_id == SnapshotRow.id)
                .where(ChunkRow.id.in_(ids[start : start + _IN_CHUNK]))
                .distinct()
            )
            rows = session.execute(stmt).all()
            found.update(_formal_snapshots(session, rows, formal_terms).values())
    return sorted(found)


def labels_changed(
    engine: Engine, stored: Mapping[int, str | None], formal_terms: Sequence[str]
) -> bool:
    """Whether a quoted chunk was stored as a formal document and is none today, or the reverse.

    ``stored`` is ``chunk id -> source_tier`` of one stored result. Other tiers are not compared,
    so rows from before CV-08 do not count as changed. Production callers: the skip decisions of
    ``landscape assess`` and ``landscape understand`` (``app.cli``, SO-06).
    """
    today = chunk_sources(engine, stored, formal_terms) if formal_terms else {}
    return any(
        (tier == FORMAL_DOCUMENT) != (today.get(chunk_id, (None, None))[0] == FORMAL_DOCUMENT)
        for chunk_id, tier in stored.items()
    )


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
