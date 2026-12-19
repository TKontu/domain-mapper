"""Deterministic per-entity site digest (CV-01).

The digest is the entity's latest snapshot per page (``latest_snapshot_ids``), each page's
stored chunks (boilerplate already stripped at chunking) in ``seq`` order, pages ordered
homepage first, then by path depth, then path, with PDFs (content type or ``.pdf`` path)
last. Each page opens with ``[page P] <final_url>`` and each chunk with the assessment
``chunk_header``. Over the character cap whole pages are dropped from the end of the order;
a chunk is never cut. ``content_sha256`` hashes the same text with each chunk id replaced by
the chunk's place in the page, so it survives an identical re-crawl (SD-04). ``pages`` holds the
same for each page without its number (SD-06, the map step's note key). No model call; no
neutralisation or untrusted-block wrapping, which the later caller (CV-05 convergence) applies.

Production callers: ``landscape digest``; the CV-05 convergence step later.

Memory bound: ``build_digest`` holds one entity's pages and chunks plus the digest text twice,
whole and by page (at most ``cap`` characters each); ``iter_digests`` reads entity ids in batches of
``batch_size`` and yields one digest at a time, so at most one digest is held.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

import sqlalchemy as sa
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.assess import ChunkLabel, chunk_header
from core.chunk_store import ChunkRow, present_chunk
from core.entity_store import entity_ids_with_status
from core.snapshot_store import SnapshotRow, latest_snapshot_ids

DEFAULT_CAP = 240_000
DEFAULT_BATCH = 500


@dataclass(frozen=True)
class DigestPage:
    """One included page: its block of the digest text, the hash of that block with chunk places
    for chunk ids and without the page number, and its chunk ids by place."""

    text: str
    content_sha256: str
    chunk_ids: tuple[int, ...]


@dataclass(frozen=True)
class SiteDigest:
    """One entity's digest text, its sha256 and page/character counts."""

    entity_id: int
    text: str
    sha256: str
    pages_included: int
    pages_omitted: int
    chars: int
    content_sha256: str
    pages: tuple[DigestPage, ...]


def _page_key(final_url: str, content_type: str) -> tuple[bool, bool, int, str, str]:
    parts = urlsplit(final_url)
    path = parts.path or "/"
    is_pdf = "pdf" in content_type.lower() or path.lower().endswith(".pdf")
    is_home = path == "/" and not parts.query
    depth = len([s for s in path.split("/") if s])
    return (is_pdf, not is_home, depth, path, final_url)


def build_digest(
    engine: Engine, entity_id: int, *, cap: int = DEFAULT_CAP, as_of: datetime | None = None
) -> SiteDigest:
    """Build the capped digest of ``entity_id`` from store reads (rules in module doc).

    With ``as_of``, from the snapshots that were current at that time (SD-04)."""
    with Session(engine) as session:
        snaps = session.execute(
            sa.select(SnapshotRow.id, SnapshotRow.final_url, SnapshotRow.content_type).where(
                SnapshotRow.id.in_(latest_snapshot_ids(entity_id, as_of=as_of).scalar_subquery())
            )
        ).all()
        chunks = session.execute(
            sa.select(ChunkRow.snapshot_id, ChunkRow.id, ChunkRow.heading_path, ChunkRow.text)
            .where(ChunkRow.snapshot_id.in_([s.id for s in snaps]), present_chunk())
            .order_by(ChunkRow.snapshot_id, ChunkRow.seq, ChunkRow.id)
        ).all()
    by_snap: dict[int, list[tuple[int, list[str], str]]] = {}
    for sid, cid, heading, text in chunks:
        by_snap.setdefault(sid, []).append((cid, heading or [], text))
    ordered = sorted(snaps, key=lambda s: (*_page_key(s.final_url, s.content_type), s.id))
    pages: list[DigestPage] = []
    content = hashlib.sha256()
    used = 0
    for n, snap in enumerate(ordered, start=1):
        parts = [f"[page {n}] {snap.final_url}\n"]
        by_place = parts[:]
        for place, (cid, heading, text) in enumerate(by_snap.get(snap.id, [])):
            label = ChunkLabel(tuple(heading), snap.final_url)
            parts.append(chunk_header(cid, {cid: label}) + text + "\n")
            by_place.append(chunk_header(place, {place: label}) + text + "\n")
        block = "".join(parts)
        if used + len(block) > cap:
            break
        placed = "".join(by_place)
        content.update(placed.encode())
        unnumbered = placed.removeprefix(f"[page {n}] ")
        pages.append(
            DigestPage(
                text=block,
                content_sha256=hashlib.sha256(unnumbered.encode()).hexdigest(),
                chunk_ids=tuple(cid for cid, _, _ in by_snap.get(snap.id, [])),
            )
        )
        used += len(block)
    text = "".join(p.text for p in pages)
    return SiteDigest(
        entity_id=entity_id,
        text=text,
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        pages_included=len(pages),
        pages_omitted=len(ordered) - len(pages),
        chars=len(text),
        content_sha256=content.hexdigest(),
        pages=tuple(pages),
    )


def same_content_as_built(
    engine: Engine, digest: SiteDigest, sha256: str, built_at: datetime, *, cap: int = DEFAULT_CAP
) -> bool:
    """Whether the digest stored as ``sha256`` at ``built_at`` had ``digest``'s content (SD-04).

    A re-crawl gives every chunk a new id and so another ``sha256``. The stored digest is rebuilt
    from the snapshots current at ``built_at``. When that does not give ``sha256`` (a text edited
    in place, a re-chunk), its content is unknown and the answer is False. Callers: the brief
    staleness check of ``landscape assess --staged`` and the skip of ``landscape understand``.
    """
    if digest.sha256 == sha256:
        return True
    built = build_digest(engine, digest.entity_id, cap=cap, as_of=built_at)
    return built.sha256 == sha256 and built.content_sha256 == digest.content_sha256


def iter_digests(
    engine: Engine,
    *,
    cap: int = DEFAULT_CAP,
    batch_size: int = DEFAULT_BATCH,
    status: str | None = None,
) -> Iterator[SiteDigest]:
    """Yield the digest of every entity with snapshots, by id, one at a time.

    Entity ids are read by keyset in batches of ``batch_size``. With ``status``, only unmerged
    entities with that screening status (STATUS-778)."""
    after = None
    while True:
        stmt = sa.select(SnapshotRow.entity_id).where(SnapshotRow.entity_id.is_not(None))
        if status is not None:
            stmt = stmt.where(SnapshotRow.entity_id.in_(entity_ids_with_status(status)))
        if after is not None:
            stmt = stmt.where(SnapshotRow.entity_id > after)
        stmt = stmt.distinct().order_by(SnapshotRow.entity_id).limit(batch_size)
        with Session(engine) as session:
            ids = [i for i in session.scalars(stmt).all() if i is not None]
        if not ids:
            return
        for eid in ids:
            yield build_digest(engine, eid, cap=cap)
        after = ids[-1]
