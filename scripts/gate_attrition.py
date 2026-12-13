#!/usr/bin/env python3
"""Per-gate attrition of phrase-present silent cells (GA-01, round 482).

Operator diagnostic, unwired by design (GA-01 records only; no pipeline change). For each assessed
cell (``entity criterion`` lines of a cells file, latest assessment above ``--min-id``) whose
stored status is ``silent``, a cell is *phrase-present* when one of its criterion's
``retrieval_hints`` occurs in the text of the entity's stored pages. Each phrase-present silent
cell is traced through the gates in series and labelled with the first gate that lost the phrase:

- ``g1_body_only``: the phrase is in a stored raw page body but in no stored chunk (lost at
  parse/chunk or the boilerplate strip); needs ``--raw``;
- ``g3_not_retrieved``: the phrase is in a chunk of a current snapshot, but in no chunk stored in
  ``assessment_retrieval`` for the cell;
- ``g4_not_packed``: retrieved, but every retrieved chunk holding the phrase fell outside the
  evidence pack (``core.assess.pack_chunks`` at ``--max-chars``, re-run on the stored rank order
  and chunk labels). The total ``repack_unconfirmed`` counts the g4 and g5 cells whose stored
  ``omitted_chunks`` is absent or differs from the re-run: answers from before PACK-717 were packed
  only up to the first chunk that did not fit, so for them g4 and g5 may be wrong;
- ``g5_model_silent``: packed, and the model still returned silent; split by ``abstain_reason``.

Matching (:func:`hint_found`): casefold, non-word runs become one space; a hint of at most
``SHORT_HINT`` characters must match whole tokens, a longer one must start at a token start
(so inflected endings still match). This is a word rule, not a reading: a match says the phrase
is on the page, not that it answers the criterion.

Per-cell rows go to ``<out>/cells.jsonl`` (keep ``out`` private, D-003); stdout carries counts
only, never page text, hints, entity names or criterion keys. Memory: one entity's current chunk
text at a time (and, with ``--raw``, one raw body at a time); the population is one run's cells.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SHORT_HINT = 4
WHOLE = {"value": False}  # --whole-words: every hint must match whole tokens (sensitivity check)
GATES = ("g1_body_only", "g3_not_retrieved", "g4_not_packed", "g5_model_silent")
_TAG = re.compile(r"<(script|style)\b.*?</\1\s*>|<[^>]+>", re.S | re.I)


def norm(text: str) -> str:
    """Casefold and collapse every non-word run to one space, padded with spaces."""
    return " " + " ".join(re.sub(r"[^\w]+", " ", text.casefold()).split()) + " "


def hint_found(hint: str, normed: str) -> bool:
    """True when ``hint`` occurs in ``normed`` (output of :func:`norm`) under the matching rule."""
    h = norm(hint).strip()
    if not h:
        return False
    whole = WHOLE["value"] or len(h) <= SHORT_HINT
    return f" {h} " in normed if whole else f" {h}" in normed


def any_hint(hints: Sequence[str], text: str) -> bool:
    normed = norm(text)
    return any(hint_found(h, normed) for h in hints)


def first_lost_gate(
    *,
    in_body_only: bool,
    in_chunks: bool,
    retrieved: Sequence[bool],
    packed: Sequence[bool],
) -> str | None:
    """The first gate that lost the phrase, or ``None`` when the cell is not phrase-present.

    ``retrieved`` holds, per stored retrieval rank, whether that chunk holds the phrase;
    ``packed`` the same per chunk the evidence pack kept (as cut), which need not be the leading
    ranks (PACK-717).
    """
    if not in_chunks:
        return "g1_body_only" if in_body_only else None
    if not any(retrieved):
        return "g3_not_retrieved"
    if not any(packed):
        return "g4_not_packed"
    return "g5_model_silent"


def body_text(body: bytes, content_type: str) -> str | None:
    """Visible text of an HTML/plain body (tags dropped, entities unescaped); None otherwise."""
    kind = content_type.split(";")[0].strip().lower()
    if kind not in ("text/html", "application/xhtml+xml", "text/plain"):
        return None
    text = body.decode("utf-8", errors="replace")
    return html.unescape(_TAG.sub(" ", text)) if kind != "text/plain" else text


def _cells(path: Path) -> Iterable[tuple[int, str]]:
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) == 2:
            yield int(parts[0]), parts[1]


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--db", type=Path, required=True, help="SQLite run DB (opened read-only)")
    ap.add_argument("--pack", type=Path, required=True, help="scope pack used by the run")
    ap.add_argument("--cells", type=Path, required=True, help="'entity criterion' per line")
    ap.add_argument("--min-id", type=int, default=0, help="only assessments with a greater id")
    ap.add_argument("--max-chars", type=int, default=12000, help="assess evidence pack cap")
    ap.add_argument("--raw", action="store_true", help="also check raw bodies (RAW_STORE_DIR)")
    ap.add_argument("--whole-words", action="store_true", help="whole-token match for all hints")
    ap.add_argument(
        "--env-file", type=Path, help="read RAW_STORE_DIR from this file (relative to its dir)"
    )
    ap.add_argument("--out", type=Path, required=True, help="private output directory")
    args = ap.parse_args(argv)
    WHOLE["value"] = args.whole_words

    from sqlalchemy import create_engine

    from core.assess import pack_chunks
    from core.retrieve import chunk_labels
    from core.scope_pack import load_scope_pack
    from core.snapshot_store import latest_snapshot_ids

    pack = load_scope_pack(args.pack)
    hints = {k.id: list(k.retrieval_hints) for t in pack.rubric.topics for k in t.criteria}
    engine = create_engine(f"sqlite:///file:{args.db}?mode=ro&uri=true")
    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    store = None
    if args.raw:
        from adapters.blob_store import BlobNotFound, FilesystemBlobStore, raw_store_root

        env: dict[str, str] = dict(os.environ)
        cwd = None
        if args.env_file is not None:  # values are read, never printed
            for line in args.env_file.read_text().splitlines():
                key, sep, value = line.partition("=")
                if sep and key.strip() == "RAW_STORE_DIR":
                    env["RAW_STORE_DIR"] = value.strip().strip("'\"")
            cwd = args.env_file.resolve().parent
        store = FilesystemBlobStore(raw_store_root(env, cwd))

    by_entity: dict[int, list[str]] = {}
    for e, k in _cells(args.cells):
        by_entity.setdefault(e, []).append(k)

    args.out.mkdir(parents=True, exist_ok=True)
    totals: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    ranks: list[int] = []
    with (args.out / "cells.jsonl").open("w") as fh:
        for entity_id in sorted(by_entity):
            with engine.connect() as conn:
                sids = [r[0] for r in conn.execute(latest_snapshot_ids(entity_id))]
            texts: dict[int, str] = {}
            for sid in sids:
                for cid, text in con.execute(
                    "select id, text from chunk where snapshot_id=?", (sid,)
                ):
                    texts[cid] = text
            bodies: list[str] = []
            if store is not None:
                for sid in sids:
                    digest, ctype = con.execute(
                        "select sha256, content_type from snapshot where id=?", (sid,)
                    ).fetchone()
                    try:
                        text = body_text(store.get(digest), ctype)
                    except BlobNotFound:
                        totals["raw_missing"] += 1
                        continue
                    if text is None:
                        totals["raw_not_text"] += 1
                    else:
                        bodies.append(norm(text))
            for crit in by_entity[entity_id]:
                row = con.execute(
                    "select id, status, abstain_reason, omitted_chunks from assessment "
                    "where entity_id=? and criterion_id=? and id>? order by id desc limit 1",
                    (entity_id, crit, args.min_id),
                ).fetchone()
                totals["cells"] += 1
                if row is None:
                    totals["unassessed"] += 1
                    continue
                aid, status, reason, stored_omitted = row
                if status != "silent":
                    continue
                totals["silent"] += 1
                hs = hints.get(crit, [])
                if not hs:
                    totals["silent_no_hints"] += 1
                    continue
                in_chunks = any(any_hint(hs, t) for t in texts.values())
                in_body = any(any(hint_found(h, b) for h in hs) for b in bodies)
                ranked = [
                    r[0]
                    for r in con.execute(
                        "select chunk_id from assessment_retrieval where assessment_id=? "
                        "order by rank",
                        (aid,),
                    )
                ]
                ranked_text = [
                    (
                        cid,
                        con.execute("select text from chunk where id=?", (cid,)).fetchone()[0],
                    )
                    for cid in ranked
                ]
                labels = chunk_labels(engine, ranked)
                used, omitted = pack_chunks(ranked_text, args.max_chars, labels)
                hit = [any_hint(hs, t) for _, t in ranked_text]
                # the top chunk may be cut to fit: judge packed ranks on their packed text
                packed_hit = [any_hint(hs, t) for _, t in used]
                gate = first_lost_gate(
                    in_body_only=in_body,
                    in_chunks=in_chunks,
                    retrieved=hit,
                    packed=packed_hit,
                )
                if gate is None:
                    totals["phrase_absent"] += 1
                    continue
                totals["phrase_present"] += 1
                totals[gate] += 1
                if gate in GATES[2:] and omitted != stored_omitted:
                    totals["repack_unconfirmed"] += 1
                if gate == "g5_model_silent":
                    reasons[str(reason)] += 1
                if any(hit):
                    ranks.append(hit.index(True) + 1)
                fh.write(
                    json.dumps(
                        {
                            "entity": entity_id,
                            "criterion": crit,
                            "assessment": aid,
                            "abstain_reason": reason,
                            "gate": gate,
                            "retrieved": len(ranked),
                            "packed": len(used),
                            "first_hit_rank": hit.index(True) + 1 if any(hit) else None,
                            "chunks_with_phrase": sum(any_hint(hs, t) for t in texts.values()),
                        }
                    )
                    + "\n"
                )
    print(json.dumps({"totals": dict(totals), "g5_by_reason": dict(reasons)}, sort_keys=True))
    if ranks:
        print(json.dumps({"first_hit_rank": dict(sorted(Counter(ranks).items()))}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
