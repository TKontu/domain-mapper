#!/usr/bin/env python3
"""Per-cell recall diagnosis of staged-chain misses against a reference (CV-10 round 272).

Operator diagnostic, unwired by design (CV-10 records only; no pipeline change). A *miss* is a
gold cell whose latest assessment is ``silent`` while the reference status is not (the
``eval --abstention`` miss definition). Each miss gets one cause label:

- ``a``: the reference quote is not in any chunk of the entity's latest snapshots (evidence
  absent from the crawled pages as stored);
- ``b``: the quote is in those chunks but not in the capped site digest (cut by the cap);
- ``c``: the brief listed the required offering but the gate or the criterion verifier lowered
  it (``not_self_delivered``, ``weak_delivery_evidence``, ``verifier_downgrade``);
- ``d``: other; the reason names the step (a reference with no quote, e.g. a not-applicable
  status; understand did not list an offering whose evidence
  was in the digest, or the extractor/routing returned silent with the evidence in reach).

Inputs: a SQLite run DB (read-only), the private scope pack, its gold ``cells.key.jsonl`` and the
reference ``answers.json`` (``{cell_id: {status, quote, ...}}``). Per-cell rows go to
``<out>/cells.jsonl`` (keep ``out`` private, D-003); stdout carries cell ids, entity ids,
criterion keys, labels and counts only, never page or quote text. Memory: one entity's chunk
text and one digest at a time; the population is the gold set (tens of cells).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import sqlalchemy as sa  # noqa: E402

LOWERED = ("not_self_delivered", "weak_delivery_evidence", "verifier_downgrade")
LABELS = ("a", "b", "c", "d")
_ELLIPSIS = re.compile(r"\.\.\.|…|\[\.\.\.\]")
_MIN_FRAGMENT = 12


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", text.casefold()).split())


def quote_found(quote: str, text: str) -> bool:
    """True when every ellipsis-separated fragment of ``quote`` (normalised) occurs in ``text``."""
    hay = _norm(text)
    frags = [f for f in (_norm(p) for p in _ELLIPSIS.split(quote)) if f]
    long = [f for f in frags if len(f) >= _MIN_FRAGMENT] or frags
    return bool(long) and all(f in hay for f in long)


def is_miss(auto_status: str, reference_status: str) -> bool:
    return auto_status == "silent" and reference_status != "silent"


def classify(
    *, abstain_reason: str | None, in_pages: bool, in_digest: bool, has_quote: bool = True
) -> tuple[str, str]:
    """One cause label and a public-safe reason (rules in the module doc)."""
    if not has_quote:
        return "d", "reference has no quote (not-applicable status); not an evidence miss"
    if abstain_reason in LOWERED:
        return "c", f"offering listed, lowered ({abstain_reason})"
    if not in_pages:
        return "a", "reference quote not in the entity's stored pages"
    if not in_digest:
        return "b", "quote in stored pages, page dropped by the digest cap"
    if abstain_reason == "not_in_inventory":
        return "d", "evidence in digest; understand did not list the required offering"
    return "d", f"evidence in digest; extractor/routing silent ({abstain_reason or 'no reason'})"


def _entity_text(conn: sa.Connection, entity_id: int) -> str:
    from core.snapshot_store import latest_snapshot_ids

    ids = [r[0] for r in conn.execute(latest_snapshot_ids(entity_id))]
    if not ids:
        return ""
    rows = conn.execute(
        sa.text("SELECT text FROM chunk WHERE snapshot_id IN :ids").bindparams(
            sa.bindparam("ids", expanding=True)
        ),
        {"ids": ids},
    )
    return "\n".join(r[0] for r in rows)


def main(argv: list[str] | None = None) -> int:
    from core.digest import DEFAULT_CAP, build_digest

    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--db", required=True, type=Path)
    p.add_argument("--cells-key", required=True, type=Path)
    p.add_argument("--answers", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--cap", type=int, default=DEFAULT_CAP)
    a = p.parse_args(argv)

    engine = sa.create_engine(f"sqlite:///file:{a.db}?mode=ro&uri=true")
    answers = json.loads(a.answers.read_text())
    keys = [json.loads(line) for line in a.cells_key.read_text().splitlines() if line.strip()]
    a.out.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, object]] = []
    cache: dict[int, tuple[str, str]] = {}
    with engine.connect() as conn:
        for key in keys:
            cid = key["cell_id"]
            ent, crit = conn.execute(
                sa.text("SELECT entity_id, criterion_id FROM assessment WHERE id = :i"),
                {"i": key["assessment_id"]},
            ).one()
            status, reason = conn.execute(
                sa.text(
                    "SELECT status, abstain_reason FROM assessment WHERE entity_id = :e AND "
                    "criterion_id = :c ORDER BY id DESC LIMIT 1"
                ),
                {"e": ent, "c": crit},
            ).one()
            ref = answers[cid]
            if not is_miss(status, ref["status"]):
                continue
            if ent not in cache:
                cache[ent] = (_entity_text(conn, ent), build_digest(engine, ent, cap=a.cap).text)
            pages, digest = cache[ent]
            quote = ref.get("quote") or ""
            label, why = classify(
                abstain_reason=reason,
                in_pages=quote_found(quote, pages),
                in_digest=quote_found(quote, digest),
                has_quote=bool(quote.strip()),
            )
            rows.append(
                {
                    "cell_id": cid,
                    "entity_id": ent,
                    "criterion_id": crit,
                    "reference": ref["status"],
                    "abstain_reason": reason,
                    "label": label,
                    "reason": why,
                }
            )
    with (a.out / "cells.jsonl").open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r, sort_keys=True) + "\n")
    for r in rows:
        print(r["cell_id"], r["entity_id"], r["criterion_id"], r["label"], r["reason"], sep="\t")
    totals = Counter(str(r["label"]) for r in rows)
    print("misses", len(rows), " ".join(f"{k} {totals[k]}" for k in LABELS))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
