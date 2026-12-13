"""Build and report a binary review page for the review server (BR-01).

``python3 -m app.binary_review build --db DB --pack PACK --cells FILE --root ROOT --page ID
[--min-id N] [--seed 0]`` reads the run database read-only, writes ``ROOT/pages/ID.html``, the
rows to ``ROOT/binary/ID.json`` and registers the page in ``ROOT/pages.json``. Serve ``ROOT`` with
``python3 -m app.review_server serve --root ROOT --port P``. ``report --root ROOT --page ID``
prints error counts and bounds (:func:`core.binary_review.report`) from the stored answers; the
server returns the same at ``/api/report/ID``.

Cells: ``entity_id criterion_id`` per line; each cell's latest assessment with id above
``--min-id``. Memory: one entity's current chunk text at a time. No model call. Keep ``ROOT`` under
the gitignored ``.agent-runs/``: rows hold page text (D-003).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy import Engine, create_engine

from core.assessment_store import AssessmentRow, EvidenceRow, not_merged
from core.binary_review import (
    Row,
    hint_present,
    load_report,
    norm,
    render_page,
    rows_to_json,
    sample_strata,
    silent_label,
)
from core.chunk_store import ChunkRow, present_chunk
from core.entity_store import Entity
from core.scope_pack import PRESENCE_NOT_STATED, load_scope_pack
from core.snapshot_store import SnapshotRow, latest_snapshot_ids

CONTEXT_CHARS = 1500
MAX_URLS = 5


def _cells(path: Path) -> list[tuple[int, str]]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 2:
            out.append((int(parts[0]), parts[1]))
    return out


def build_rows(
    engine: Engine,
    questions: dict[str, str],
    hints: dict[str, list[str]],
    cells: Sequence[tuple[int, str]],
    *,
    min_id: int = 0,
    seed: int = 0,
) -> list[Row]:
    """Support rows for every quote of a non-silent cell, then the sampled silent strata."""
    by_entity: dict[int, list[str]] = {}
    for e, k in cells:
        by_entity.setdefault(e, []).append(k)
    support: list[Row] = []
    present: list[Row] = []
    absent: list[Row] = []
    with engine.connect() as conn:
        for eid in sorted(by_entity):
            name = conn.execute(sa.select(Entity.name).where(Entity.id == eid)).scalar() or str(eid)
            sids = list(conn.execute(latest_snapshot_ids(eid)).scalars())
            pages: list[tuple[str, str]] = []  # (url, normed text) per current snapshot
            for sid in sids:
                url = conn.execute(
                    sa.select(SnapshotRow.final_url).where(SnapshotRow.id == sid)
                ).scalar_one()
                text = " ".join(
                    conn.execute(
                        sa.select(ChunkRow.text)
                        .where(ChunkRow.snapshot_id == sid, present_chunk())
                        .order_by(ChunkRow.seq)
                    ).scalars()
                )
                pages.append((url, norm(text)))
            for crit in by_entity[eid]:
                a = conn.execute(
                    # Named columns only: older run databases lack later additive columns.
                    sa.select(AssessmentRow.id, AssessmentRow.status, AssessmentRow.abstain_reason)
                    .where(
                        AssessmentRow.entity_id == eid,
                        AssessmentRow.criterion_id == crit,
                        AssessmentRow.id > min_id,
                        not_merged(AssessmentRow.entity_id),
                    )
                    .order_by(AssessmentRow.id.desc())
                    .limit(1)
                ).first()
                if a is None:
                    continue
                cell = f"{eid}:{crit}"
                common = {
                    "entity": name,
                    "criterion_id": crit,
                    "question": questions.get(crit, crit),
                    "status": a.status,
                    "cell": cell,
                }
                if a.status not in ("silent", PRESENCE_NOT_STATED):  # PA-01: no claim
                    ev = conn.execute(
                        sa.select(
                            EvidenceRow.id, EvidenceRow.quote, ChunkRow.text, SnapshotRow.final_url
                        )
                        .join(ChunkRow, ChunkRow.id == EvidenceRow.chunk_id, isouter=True)
                        .join(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id, isouter=True)
                        .where(EvidenceRow.assessment_id == a.id)
                        .order_by(EvidenceRow.id)
                    ).all()
                    for evid, quote, ctx, url in ev:
                        support.append(
                            Row(
                                id=f"s{evid}",
                                stratum="support",
                                quote=quote,
                                context=(ctx or "")[:CONTEXT_CHARS],
                                url=url,
                                **common,
                            )
                        )
                    continue
                found: list[str] = []
                urls: list[str] = []
                for url, normed in pages:
                    got = hint_present(hints.get(crit, []), normed)
                    if got:
                        found.extend(h for h in got if h not in found)
                        if len(urls) < MAX_URLS:
                            urls.append(url)
                row = Row(
                    id=f"c{a.id}",
                    stratum="present" if found else "absent",
                    abstain_reason=a.abstain_reason,
                    label=silent_label(a.abstain_reason),
                    hints=found,
                    urls=urls,
                    **common,
                )
                (present if found else absent).append(row)
    return support + sample_strata(present, absent, seed)


def _build(args: argparse.Namespace) -> int:
    pack = load_scope_pack(args.pack)
    crits = [c for t in pack.rubric.topics for c in t.criteria]
    questions = {c.id: c.question for c in crits}
    hints = {c.id: list(c.retrieval_hints) for c in crits}
    engine = create_engine(f"sqlite:///file:{args.db.resolve()}?mode=ro&uri=true")
    try:
        rows = build_rows(
            engine, questions, hints, _cells(args.cells), min_id=args.min_id, seed=args.seed
        )
    finally:
        engine.dispose()
    root: Path = args.root
    (root / "pages").mkdir(parents=True, exist_ok=True)
    (root / "binary").mkdir(exist_ok=True)
    title = args.title or f"Binary review {args.page}"
    (root / "pages" / f"{args.page}.html").write_text(
        render_page(args.page, title, rows), encoding="utf-8"
    )
    (root / "binary" / f"{args.page}.json").write_text(rows_to_json(rows), encoding="utf-8")
    reg_path = root / "pages.json"
    reg = json.loads(reg_path.read_text(encoding="utf-8")) if reg_path.is_file() else {}
    reg[args.page] = title
    reg_path.write_text(json.dumps(reg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    counts = {s: sum(1 for r in rows if r.stratum == s) for s in ("support", "present", "absent")}
    print(json.dumps({"page": args.page, "rows": counts}))  # counts only
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m app.binary_review", description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build")
    b.add_argument("--db", type=Path, required=True)
    b.add_argument("--pack", type=Path, required=True)
    b.add_argument("--cells", type=Path, required=True)
    b.add_argument("--root", type=Path, required=True)
    b.add_argument("--page", required=True)
    b.add_argument("--min-id", type=int, default=0)
    b.add_argument("--seed", type=int, default=0)
    b.add_argument("--title")
    r = sub.add_parser("report")
    r.add_argument("--root", type=Path, required=True)
    r.add_argument("--page", required=True)
    args = ap.parse_args(argv)
    if args.command == "build":
        return _build(args)
    got = load_report(args.root, args.page)
    if got is None:
        print(f"error: no rows for page {args.page}", file=sys.stderr)
        return 1
    print(json.dumps(got, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
