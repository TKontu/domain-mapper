"""Practices implied by a confirmed register check (SO-02 follow-on, Op r546 fill step 3).

The scope pack's ``attributes.yaml`` ``implied_practices`` rules map a criterion with
``verify_with`` to attribute values the standard requires of every listed holder. For each
current assessment of that criterion (the pack's rubric version) whose newest ``claim_check`` is
``confirmed``, :func:`infer_practices` stores each mapped value through
:func:`core.inference_store.record_inferred` (basis ``inferred``, so never a stated/strong value),
with the register receipt on the value (tier ``registry``) and two premises: the confirming claim
check (``claim_check:<id>``) and the register file (``<registry>@sha256:<hash>``); the rule id is
the inference's ``rule_or_model``. ``not_found``, ``contradicted`` and ``not_checkable`` checks,
and cells without a check, imply nothing. A value whose current row already carries the same value
from the same rule and check is unchanged, so a rerun stores nothing.

Production caller: ``app.cli.run_infer_practices``. Entities are read in pages of :data:`BATCH`,
one transaction per page and rule.
"""

from __future__ import annotations

import functools
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from itertools import batched
from typing import Any, Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from core.assessment_store import BASIS_INFERRED, iter_current_assessments
from core.attribute_store import (
    current_attribute_value_rows_many,
    record_attribute_value,
)
from core.claim_check import CONFIRMED, ClaimCheckRow
from core.entity_store import iter_entities
from core.inference_store import Premise, inference_many, record_inferred
from core.scope_pack import Attribute, ScopePack

BATCH: Final = 500
STAGE: Final = "infer-practices"
VALUE_TABLE: Final = "attribute_value"


def newest_checks(session: Session, assessment_ids: Sequence[int]) -> dict[int, ClaimCheckRow]:
    """Newest ``claim_check`` row per assessment id (highest id); ids without one are absent."""
    out: dict[int, ClaimCheckRow] = {}
    if not assessment_ids:
        return out
    for row in session.scalars(
        sa.select(ClaimCheckRow)
        .where(ClaimCheckRow.assessment_id.in_(list(assessment_ids)))
        .order_by(ClaimCheckRow.id)
    ):
        out[row.assessment_id] = row
    return out


def _premises(check: ClaimCheckRow) -> list[Premise]:
    sha = str(check.details_json.get("register_sha256") or "")
    return [
        Premise("claim_check", "registry", source_ref=f"claim_check:{check.id}"),
        Premise("register_receipt", "registry", source_ref=f"{check.source_id}@sha256:{sha}"),
    ]


def infer_practices(engine: Engine, pack: ScopePack, run_id: int | None) -> Counter[str]:
    """Store implied practices; return the stored, unchanged and kept counts per run.

    ``confirmed``/``other`` count checked cells per rule; ``stored``/``unchanged`` count values.
    ``kept`` counts values left alone because the current value is not inferred: an inference
    never supersedes a stated, grounded or register value.
    """
    keys = ("confirmed", "other", "stored", "unchanged", "kept")
    counts: Counter[str] = Counter(dict.fromkeys(keys, 0))
    rules = pack.attributes.implied_practices
    if not rules:
        return counts
    attributes = {a.id: a for a in pack.attributes.attributes}
    version = pack.scope.version
    for page in batched(iter_entities(engine, pack.scope.id, batch=BATCH), BATCH):
        ids = [entity.id for entity in page]
        for rule in rules:
            cells = list(
                iter_current_assessments(
                    engine, entity_ids=ids, criterion_id=rule.criterion, rubric_version=version
                )
            )
            with Session(engine) as session, session.begin():
                checks = newest_checks(session, [c.id for c in cells])
                confirmed: list[tuple[int, ClaimCheckRow]] = []
                for cell in cells:
                    check = checks.get(cell.id)
                    if check is None:
                        continue
                    if check.outcome == CONFIRMED:
                        confirmed.append((cell.entity_id, check))
                    else:
                        counts["other"] += 1
                counts["confirmed"] += len(confirmed)
                if not confirmed:
                    continue
                current = current_attribute_value_rows_many(session, [e for e, _ in confirmed])
                row_ids = [r[0] for vals in current.values() for r in vals.values()]
                records = inference_many(session, VALUE_TABLE, row_ids)
                for entity_id, check in confirmed:
                    premises = _premises(check)
                    for attribute_id, value in rule.attributes.items():
                        now = current.get(entity_id, {}).get(attribute_id)
                        if now is not None and now[3] != BASIS_INFERRED:
                            counts["kept"] += 1
                            continue
                        if now is not None and _same(now, value, records, rule.id, premises):
                            counts["unchanged"] += 1
                            continue
                        receipt = (
                            check.source_id,
                            check.checked_at,
                            str(check.details_json.get("register_sha256") or ""),
                        )
                        record_inferred(
                            session,
                            VALUE_TABLE,
                            functools.partial(
                                _write,
                                session,
                                entity_id,
                                attributes[attribute_id],
                                value,
                                run_id,
                                receipt,
                            ),
                            rule_or_model=rule.id,
                            version=version or "unversioned",
                            premises=premises,
                            run_id=run_id,
                        )
                        counts["stored"] += 1
    return counts


def _write(
    session: Session,
    entity_id: int,
    attribute: Attribute,
    value: Any,
    run_id: int | None,
    receipt: tuple[str, datetime, str],
    basis: str,
) -> int:
    return record_attribute_value(
        session,
        entity_id,
        attribute,
        value,
        run_id=run_id,
        basis=basis,
        source_tier="registry",
        register_receipt=receipt,
    )


def _same(
    now: tuple[int, Any, str | None, str | None],
    value: Any,
    records: dict[int, list[Any]],
    rule_id: str,
    premises: list[Premise],
) -> bool:
    row_id, stored, _unit, basis = now
    if basis != BASIS_INFERRED or stored != value:
        return False
    refs = [p.source_ref for p in premises]
    return any(
        r.rule_or_model == rule_id and [p.source_ref for p in r.premises] == refs
        for r in records.get(row_id, [])
    )
