#!/usr/bin/env python3
"""SA-05 offline probe: floor-confidence offerings recomputed with a forced page kind.

Operator diagnostic, unwired by design (no production behaviour change, no LLM call). For each
stored ``offering`` row, the stored quotes (``markers_json``, filtered by stored verifier verdicts
as :func:`core.inventory_verify.apply_verdicts` does) are rebuilt as
:class:`core.understand.GroundedQuote` (``snapshot_id`` from the ``chunk`` table) and
:func:`core.understand._confidence` is recomputed: once as stored (fidelity check), then with the
``page_kind`` of every own-site quote whose stored kind is ``None`` forced to each known kind in
:data:`core.source_tier.PAGE_KINDS` (``all_quotes`` mode forces every own-site quote instead).
The map-reduce cap (``CONFIDENCE_CAP``) applies to ``map_reduce`` briefs. ``formal_notice`` is
not stored and is taken as ``False`` (it only affects ``third_party``).

Run on a copy of a store; stdout carries counts only (D-003), never labels or quotes.

    uv run python scripts/sa05_probe.py STORE.sqlite
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.source_tier import PAGE_KINDS  # noqa: E402
from core.understand import GroundedQuote, _confidence  # noqa: E402
from core.understand_mapreduce import _RANK, CONFIDENCE_CAP  # noqa: E402


def _quotes(raw: str, snapshots: dict[int, int], verdicts: str = "[]") -> list[GroundedQuote]:
    quotes = [
        GroundedQuote(
            chunk_id=int(q["chunk_id"]),
            text=str(q.get("quote", "")),
            method=str(q.get("method", "")),
            markers=tuple(q.get("markers") or ()),
            snapshot_id=snapshots.get(int(q["chunk_id"]), -int(q["chunk_id"])),
            source_tier=q.get("source_tier"),
            page_kind=q.get("page_kind"),
        )
        for q in json.loads(raw)
    ]
    vs = json.loads(verdicts)
    if not vs:
        return quotes
    # As inventory_verify.apply_verdicts: ``self`` quotes only, confirmed markers only.
    return [
        replace(q, markers=tuple(m for m in q.markers if m in v["markers"]))
        for q, v in zip(quotes, vs, strict=True)
        if v["verdict"] == "self"
    ]


def _conf(quotes: list[GroundedQuote], path: str) -> str:
    level = _confidence(quotes) if quotes else "low"
    if path == "map_reduce" and _RANK[level] > _RANK[CONFIDENCE_CAP]:
        return CONFIDENCE_CAP
    return level


def _force(quotes: list[GroundedQuote], kind: str, *, all_quotes: bool) -> list[GroundedQuote]:
    return [
        replace(q, page_kind=kind)
        if q.source_tier == "marketing_page" and (all_quotes or q.page_kind is None)
        else q
        for q in quotes
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("store", type=Path)
    args = ap.parse_args(argv)
    con = sqlite3.connect(f"file:{args.store}?mode=ro", uri=True)
    snapshots = dict(con.execute("SELECT id, snapshot_id FROM chunk"))
    rows = con.execute(
        "SELECT o.confidence, o.markers_json, o.verifier_json, b.path FROM offering o"
        " JOIN entity_brief b ON b.id = o.entity_brief_id"
    ).fetchall()
    stored = Counter(r[0] for r in rows)
    floor = [(_quotes(m, snapshots, v), p) for c, m, v, p in rows if c == "low"]
    fidelity = sum(1 for c, m, v, p in rows if _conf(_quotes(m, snapshots, v), p) == c)
    unknown = sum(1 for qs, _ in floor if any(q.page_kind is None for q in qs))
    kinds = Counter(q.page_kind for qs, _ in floor for q in qs)
    print(f"offerings={len(rows)} stored={dict(sorted(stored.items()))}")
    print(f"recompute_matches_stored={fidelity}/{len(rows)}")
    print(f"floor={len(floor)} floor_with_unknown_kind_quote={unknown}")
    print(f"floor_quote_page_kinds={dict(sorted(kinds.items(), key=lambda kv: str(kv[0])))}")
    for mode in ("unknown_only", "all_quotes"):
        for kind in PAGE_KINDS:
            after = Counter(
                _conf(_force(qs, kind, all_quotes=mode == "all_quotes"), p) for qs, p in floor
            )
            changed = len(floor) - after["low"]
            print(
                f"mode={mode} forced={kind} changed={changed} after={dict(sorted(after.items()))}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
