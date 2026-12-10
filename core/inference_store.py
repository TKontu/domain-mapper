"""Inference record for ``inferred`` values (SO-04 option B step 2).

A value may carry basis ``inferred`` only together with one ``inference`` row and at least one
``inference_premise`` row. :func:`record_inferred` is the only path that lets
:func:`core.assessment_store.check_basis` accept ``inferred``: it validates the premises, calls the
caller's value writer with ``basis="inferred"``, then writes the record and premises in the same
session (the caller owns the transaction). The stored ceiling follows ruling Q1 A: one step below
the lowest premise ceiling from :func:`core.source_tier.tier_ceiling`, floored at ``low``; a
premise without a ceiling (``expert_note``) counts as ``high``.

No production writer infers values yet (unwired by design); :func:`inference_many` reads the
records back in batches, in the style of ``core.attribute_store.attribute_evidence_many``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.assessment_store import (
    _INFERENCE_WRITE,
    BASIS_INFERRED,
    InferencePremiseRow,
    InferenceRow,
)
from core.source_tier import Ceiling, tier_ceiling

CEILINGS: Final = ("low", "medium", "high")
INFERENCE_BATCH: Final = 500


@dataclass(frozen=True)
class Premise:
    """One premise: an ``evidence_id`` or a ``source_ref`` (or both), with its tier."""

    kind: str
    source_tier: str
    evidence_id: int | None = None
    source_ref: str | None = None
    page_kind: str | None = None


@dataclass(frozen=True)
class InferenceRecord:
    """One stored inference with its premises in premise id order."""

    id: int
    value_table: str
    value_id: int
    rule_or_model: str
    version: str
    run_id: int | None
    ceiling: str
    check_outcome: str | None
    premises: tuple[Premise, ...]


def inferred_ceiling(premises: Sequence[Premise]) -> Ceiling:
    """Ruling Q1 A: one step below the lowest premise ceiling, floored at ``low``."""
    if not premises:
        raise ValueError("an inferred value needs at least one premise")
    lowest = min(
        CEILINGS.index(tier_ceiling(p.source_tier, p.page_kind) or "high") for p in premises
    )
    return CEILINGS[max(lowest - 1, 0)]


def _check_premise(premise: Premise) -> None:
    if not premise.kind:
        raise ValueError("premise kind must be non-empty")
    if premise.evidence_id is None and not premise.source_ref:
        raise ValueError("a premise needs an evidence_id or a source_ref")


def record_inferred(
    session: Session,
    value_table: str,
    write_value: Callable[[str], int],
    *,
    rule_or_model: str,
    version: str,
    premises: Sequence[Premise],
    run_id: int | None = None,
) -> tuple[int, int]:
    """Write an ``inferred`` value with its inference record; return ``(value_id, inference_id)``.

    ``write_value`` receives the basis (``"inferred"``) and must write the value row in
    ``session`` and return its id, e.g. ``lambda b: record_attribute_value(session, ..., basis=b)``.
    Premises and the ceiling are checked before anything is written, so a refused call writes
    nothing. Flushes, does not commit.
    """
    if not rule_or_model or not version:
        raise ValueError("rule_or_model and version must be non-empty")
    for premise in premises:
        _check_premise(premise)
    ceiling = inferred_ceiling(premises)
    token = _INFERENCE_WRITE.set(True)
    try:
        value_id = write_value(BASIS_INFERRED)
    finally:
        _INFERENCE_WRITE.reset(token)
    row = InferenceRow(
        value_table=value_table,
        value_id=value_id,
        rule_or_model=rule_or_model,
        version=version,
        run_id=run_id,
        ceiling=ceiling,
    )
    session.add(row)
    session.flush()
    session.add_all(
        InferencePremiseRow(
            inference_id=row.id,
            kind=p.kind,
            evidence_id=p.evidence_id,
            source_ref=p.source_ref,
            source_tier=p.source_tier,
            page_kind=p.page_kind,
        )
        for p in premises
    )
    session.flush()
    return value_id, row.id


def inference_many(
    session: Session, value_table: str, value_ids: Sequence[int]
) -> dict[int, list[InferenceRecord]]:
    """Return inference records per value id of ``value_table``, in inference id order.

    One query pair per <=500 ids; values without a record are absent; empty input returns ``{}``
    without querying. Read-only.
    """
    ids = list(value_ids)
    found: dict[int, list[InferenceRecord]] = {}
    for start in range(0, len(ids), INFERENCE_BATCH):
        rows = list(
            session.scalars(
                sa.select(InferenceRow)
                .where(
                    InferenceRow.value_table == value_table,
                    InferenceRow.value_id.in_(ids[start : start + INFERENCE_BATCH]),
                )
                .order_by(InferenceRow.value_id, InferenceRow.id)
            )
        )
        if not rows:
            continue
        premises: dict[int, list[Premise]] = {}
        for p in session.scalars(
            sa.select(InferencePremiseRow)
            .where(InferencePremiseRow.inference_id.in_([r.id for r in rows]))
            .order_by(InferencePremiseRow.id)
        ):
            premises.setdefault(p.inference_id, []).append(
                Premise(p.kind, p.source_tier, p.evidence_id, p.source_ref, p.page_kind)
            )
        for r in rows:
            found.setdefault(r.value_id, []).append(
                InferenceRecord(
                    r.id,
                    r.value_table,
                    r.value_id,
                    r.rule_or_model,
                    r.version,
                    r.run_id,
                    r.ceiling,
                    r.check_outcome,
                    tuple(premises.get(r.id, ())),
                )
            )
    return found
