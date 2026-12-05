#!/usr/bin/env python3
"""SO-01 Step 3 level 1 ("reachable") counts on one store; offline, no model, no network.

Definitions: ``docs/items/SO-01.md`` "Step 3". For each cell of a list fixed before the PDF crawl,
the criterion is loaded from ``--pack`` and :func:`core.retrieve.retrieve_evidence` is called as
``app.cli._assess_retrieve`` calls it on the keyword path (no embedder, no reranker), once with
``n=6`` (headline) and once with ``n=24`` (the top-``k=24`` pool). A cell is reachable at a figure
when a returned chunk is a PDF chunk: snapshot ``entity_id`` = the cell's entity, ``source_kind``
``web``, media type ``application/pdf`` (parameters and case ignored), text not blank. Tiers of the
reaching PDF chunks come from :func:`core.source_tier.chunk_sources` with the pack's
``formal_documents``. Cells are processed one at a time.

Cells: ``--cells FILE`` (JSON list of ``{entity_id, criterion_id}``) or ``--cells-from-db URL``,
the latest assessment row per entity x criterion of a pre-crawl store with status ``silent`` and
``abstain_reason`` ``not_addressed``. Per-cell detail (ids and pages only) goes to
``--out DIR/cells.json``; stdout is one JSON line of aggregates, no names, URLs or text.

Usage: ``uv run python scripts/so01_reach.py --db URL-or-path --pack DIR (--cells FILE |
--cells-from-db URL-or-path) [--keep ID ...] --out DIR``
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import sqlalchemy as sa  # noqa: E402
from sqlalchemy import Engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from core.assess import SILENT  # noqa: E402
from core.assess_staged import NOT_ADDRESSED  # noqa: E402
from core.assessment_store import AssessmentRow  # noqa: E402
from core.chunk_store import ChunkRow  # noqa: E402
from core.retrieve import retrieve_evidence  # noqa: E402
from core.runs import create_db_engine  # noqa: E402
from core.scope_pack import load_scope_pack  # noqa: E402
from core.snapshot_store import SnapshotRow  # noqa: E402
from core.source_tier import OWN_SITE_SOURCE_KINDS, chunk_sources  # noqa: E402

N: int = 6
K: int = 24
FIGURES: dict[str, int] = {"n6": N, "k24": K}
TIERS: tuple[str, str] = ("formal_document", "marketing_page")

Cell = tuple[int, str]


def is_pdf(content_type: str | None) -> bool:
    """Whether a snapshot ``content_type`` is ``application/pdf``, parameters and case ignored."""
    return (content_type or "").split(";")[0].strip().lower() == "application/pdf"


def _engine(target: str) -> Engine:
    return create_db_engine(target if "://" in target else f"sqlite:///{target}")


def cells_from_db(engine: Engine) -> list[Cell]:
    """Latest assessment row per (entity, criterion) that is ``silent`` / ``not_addressed``."""
    latest = (
        sa.select(sa.func.max(AssessmentRow.id))
        .group_by(AssessmentRow.entity_id, AssessmentRow.criterion_id)
        .scalar_subquery()
    )
    stmt = (
        sa.select(AssessmentRow.entity_id, AssessmentRow.criterion_id)
        .where(
            AssessmentRow.id.in_(latest),
            AssessmentRow.status == SILENT,
            AssessmentRow.abstain_reason == NOT_ADDRESSED,
        )
        .order_by(AssessmentRow.entity_id, AssessmentRow.criterion_id)
    )
    with Session(engine) as session:
        return [(int(e), str(c)) for e, c in session.execute(stmt)]


def _pdf_chunks(engine: Engine, chunk_ids: Iterable[int], entity_id: int) -> dict[int, int | None]:
    """``chunk id -> page`` of the given chunks that are PDF chunks of ``entity_id``."""
    ids = sorted(set(chunk_ids))
    if not ids:
        return {}
    stmt = (
        sa.select(ChunkRow.id, ChunkRow.page, ChunkRow.text, SnapshotRow.content_type)
        .join(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
        .where(
            ChunkRow.id.in_(ids),
            SnapshotRow.entity_id == entity_id,
            SnapshotRow.source_kind.in_(OWN_SITE_SOURCE_KINDS),
        )
    )
    with Session(engine) as session:
        return {
            cid: page
            for cid, page, text, ctype in session.execute(stmt)
            if is_pdf(ctype) and (text or "").strip()
        }


def entities_with_pdf_chunk(engine: Engine) -> set[int]:
    """Entities holding at least one PDF chunk (any snapshot), streamed per snapshot."""
    found: set[int] = set()
    snaps = sa.select(SnapshotRow.id, SnapshotRow.entity_id, SnapshotRow.content_type).where(
        SnapshotRow.entity_id.is_not(None),
        SnapshotRow.source_kind.in_(OWN_SITE_SOURCE_KINDS),
    )
    with Session(engine) as session:
        pdf_snaps = [
            (sid, eid) for sid, eid, ct in session.execute(snaps) if eid is not None and is_pdf(ct)
        ]
        for sid, eid in pdf_snaps:
            if eid in found:
                continue
            texts = session.execute(
                sa.select(ChunkRow.text).where(ChunkRow.snapshot_id == sid)
            ).scalars()
            if any((t or "").strip() for t in texts):
                found.add(int(eid))
    return found


def _aggregate(
    detail: Sequence[dict[str, Any]],
    with_pdf: set[int],
    tiers: dict[int, str | None],
) -> dict[str, Any]:
    entities = {d["entity_id"] for d in detail}
    out: dict[str, Any] = {
        "cells": len(detail),
        "cells_criterion_missing": sum(1 for d in detail if d.get("criterion_missing")),
        "cell_entities": len(entities),
        "cell_entities_with_pdf_chunk": len(entities & with_pdf),
    }
    for fig in FIGURES:
        hit = [d for d in detail if d[f"pdf_chunks_{fig}"]]
        out[f"reachable_{fig}"] = len(hit)
        out[f"entities_reachable_{fig}"] = len({d["entity_id"] for d in hit})
        chunks = {c["chunk_id"] for d in hit for c in d[f"pdf_chunks_{fig}"]}
        counts = dict.fromkeys(TIERS, 0)
        for cid in chunks:
            tier = tiers.get(cid) or "none"
            counts[tier] = counts.get(tier, 0) + 1
        out[f"tiers_{fig}"] = counts
    return out


def run(
    engine: Engine,
    criteria: dict[str, Any],
    cells: Sequence[Cell],
    formal_terms: Sequence[str],
    keep: Sequence[int] | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Aggregates and per-cell detail for ``cells`` on ``engine``."""
    detail: list[dict[str, Any]] = []
    for entity_id, criterion_id in cells:
        row: dict[str, Any] = {"entity_id": entity_id, "criterion_id": criterion_id}
        criterion = criteria.get(criterion_id)
        row["criterion_missing"] = criterion is None
        for fig, n in FIGURES.items():
            found = (
                []
                if criterion is None
                else retrieve_evidence(engine, criterion, entity_id=entity_id, n=n, k=K)
            )
            order = [cid for cid, _ in found]
            pdf = _pdf_chunks(engine, order, entity_id)
            row[f"pdf_chunks_{fig}"] = [
                {"chunk_id": cid, "rank": rank, "page": pdf[cid]}
                for rank, cid in enumerate(order, start=1)
                if cid in pdf
            ]
        detail.append(row)
    reaching = {c["chunk_id"] for d in detail for c in d["pdf_chunks_k24"]}
    tiers = {cid: src[0] for cid, src in chunk_sources(engine, reaching, formal_terms).items()}
    with_pdf = entities_with_pdf_chunk(engine)
    agg = _aggregate(detail, with_pdf, tiers)
    agg["entities_with_pdf_chunk"] = len(with_pdf)
    if keep is not None:
        kept = set(keep)
        agg["keep"] = _aggregate([d for d in detail if d["entity_id"] in kept], with_pdf, tiers)
        agg["keep"]["entities_with_pdf_chunk"] = len(with_pdf & kept)
        agg["keep"]["keep_entities"] = len(kept)
    for d in detail:
        for c in d["pdf_chunks_k24"]:
            c["source_tier"] = tiers.get(c["chunk_id"])
    return agg, detail


def main(argv: Sequence[str] | None = None) -> dict[str, Any]:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--db", required=True, help="store after the PDF crawl (URL or path)")
    parser.add_argument("--pack", required=True, help="scope pack directory")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--cells", help="JSON list of {entity_id, criterion_id}")
    src.add_argument("--cells-from-db", help="pre-crawl store (URL or path)")
    parser.add_argument("--keep", nargs="*", type=int, default=None, help="entity ids kept")
    parser.add_argument("--out", required=True, help="directory for per-cell detail")
    args = parser.parse_args(argv)

    pack = load_scope_pack(args.pack)
    criteria = {c.id: c for t in pack.rubric.topics for c in t.criteria}
    if args.cells:
        raw = json.loads(Path(args.cells).read_text(encoding="utf-8"))
        cells: list[Cell] = [(int(c["entity_id"]), str(c["criterion_id"])) for c in raw]
    else:
        cells = cells_from_db(_engine(args.cells_from_db))
    agg, detail = run(
        _engine(args.db), criteria, cells, list(pack.scope.formal_documents), args.keep
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "cells.json").write_text(json.dumps(detail, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(agg, sort_keys=True))
    return agg


if __name__ == "__main__":
    main()
