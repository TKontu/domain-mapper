"""Why gold pairs end ``silent``: a per-variant cause breakdown from stored state (BO-05).

Read-only. A silent assessment is classified from its own row only:

- ``no_evidence``: a pre-extraction abstention (``abstain_reason`` in :data:`NO_EVIDENCE_REASONS`:
  no pages, not a provider, gate reasons) or a recorded pipeline (``flat``/``staged``) that handed
  the extractor zero chunks (no ``assessment_retrieval`` rows).
- ``no_claim``: staged extraction ran on retrieved chunks and returned silent (``not_addressed``).
- ``verifier``: a claim was produced and then rejected (``verifier_downgrade``, or the subject
  check ``subject_not_direct``).
- ``unknown``: anything else, notably flat-pipeline silents with chunks (the flat chain stores no
  abstain reason, so extractor-silent and verifier-silent cannot be told apart) and pre-CV-07 rows
  (``pipeline`` NULL: retrieval may not have been recorded).

Each count is split by gold label: a positive gold status is a ``miss``; gold ``silent``/``na`` is
a correct ``abstain``.

Production caller: ``landscape bakeoff --why-silent`` (:func:`app.cli.run_bakeoff`).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine

from core.assess_staged import (
    NO_PAGES,
    NOT_A_PROVIDER,
    NOT_ADDRESSED,
    NOT_IN_INVENTORY,
    NOT_SELF_DELIVERED,
    SUBJECT_NOT_DIRECT,
    VERIFIER_DOWNGRADE,
    WEAK_DELIVERY_EVIDENCE,
)
from core.eval_metrics import NA_STATUS

CAUSES: Final = ("no_evidence", "no_claim", "verifier", "unknown")
NO_EVIDENCE_REASONS: Final = frozenset(
    {NO_PAGES, NOT_A_PROVIDER, NOT_IN_INVENTORY, NOT_SELF_DELIVERED, WEAK_DELIVERY_EVIDENCE}
)
VERIFIER_REASONS: Final = frozenset({VERIFIER_DOWNGRADE, SUBJECT_NOT_DIRECT})
BATCH: Final = 500


def classify(pipeline: str | None, abstain_reason: str | None, retrieved: int) -> str:
    """Cause of one silent assessment from its pipeline, abstain reason and retrieved chunks."""
    if abstain_reason in NO_EVIDENCE_REASONS:
        return "no_evidence"
    if pipeline is not None and retrieved == 0:
        return "no_evidence"
    if abstain_reason == NOT_ADDRESSED:
        return "no_claim"
    if abstain_reason in VERIFIER_REASONS:
        return "verifier"
    return "unknown"


@dataclass
class Breakdown:
    """Silent gold pairs of one variant: ``cells[cause] = [miss, abstain]``."""

    cells: dict[str, list[int]] = field(default_factory=lambda: {c: [0, 0] for c in CAUSES})

    @property
    def miss(self) -> int:
        return sum(v[0] for v in self.cells.values())

    @property
    def abstain(self) -> int:
        return sum(v[1] for v in self.cells.values())


def _rows(engine: Engine, ids: Sequence[int]) -> Iterator[tuple[int, str | None, str | None, int]]:
    a = sa.table("assessment", sa.column("id"), sa.column("pipeline"), sa.column("abstain_reason"))
    r = sa.table("assessment_retrieval", sa.column("assessment_id"))
    n = (
        sa.select(sa.func.count())
        .select_from(r)
        .where(r.c.assessment_id == a.c.id)
        .scalar_subquery()
    )
    with engine.connect() as conn:
        for start in range(0, len(ids), BATCH):
            chunk = ids[start : start + BATCH]
            stmt = sa.select(a.c.id, a.c.pipeline, a.c.abstain_reason, n).where(a.c.id.in_(chunk))
            for row in conn.execute(stmt):
                yield int(row[0]), row[1], row[2], int(row[3])


def silent_breakdown(
    engine: Engine, pairs: Iterable[tuple[int, str]], silent_status: str = "silent"
) -> Breakdown:
    """Breakdown over ``pairs`` of (silent assessment id, gold status); reads only those rows."""
    gold = dict(pairs)
    out = Breakdown()
    for aid, pipeline, reason, retrieved in _rows(engine, sorted(gold)):
        abstains = gold[aid] in (silent_status, NA_STATUS)
        out.cells[classify(pipeline, reason, retrieved)][1 if abstains else 0] += 1
    return out
