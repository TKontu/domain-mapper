"""Knowable-only column rule ('Op r545 knowable only').

A criterion (graded or presence) or a fact attribute is *knowable* when at least one in-scope
entity has evidence for it: a criterion cell in an evidenced, inferred or register-receipted
state (:mod:`core.cell_state`), or a fact with at least one grounded evidence item or a
``registry``-tier value with a receipt (REGTIER-569). Columns with no such entity are left out
of the published review. Computed at render time from export rows,
never stored, so a column returns as soon as any entity discloses.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from core.cell_state import DISCLOSED, REGISTER_NOT_LISTED, row_cell_state

KNOWN_STATES: Final = DISCLOSED | {REGISTER_NOT_LISTED}


@dataclass(frozen=True)
class Knowable:
    """Ids of shown and excluded columns, each in pack order."""

    shown_criteria: tuple[str, ...] = ()
    excluded_criteria: tuple[str, ...] = ()
    shown_attributes: tuple[str, ...] = ()
    excluded_attributes: tuple[str, ...] = ()
    entities: int = 0

    def report(self) -> dict[str, Any]:
        """Neutral sidecar: entity count, column counts and excluded ids."""
        return {
            "rule": "knowable_only",
            "entities": self.entities,
            "criteria_shown": len(self.shown_criteria),
            "criteria_excluded": len(self.excluded_criteria),
            "attributes_shown": len(self.shown_attributes),
            "attributes_excluded": len(self.excluded_attributes),
            "excluded_criteria": list(self.excluded_criteria),
            "excluded_attributes": list(self.excluded_attributes),
        }


def _grounded_fact(fact: object) -> bool:
    if not isinstance(fact, Mapping) or fact.get("value") is None:
        return False
    if any(isinstance(e, Mapping) and e.get("grounded") for e in fact.get("evidence") or []):
        return True
    # REGTIER-569: a register value has no chunk; its receipt names the run that read it.
    return fact.get("source_tier") == "registry" and isinstance(fact.get("receipt"), Mapping)


def knowable_columns(
    criterion_ids: Iterable[str],
    attribute_ids: Iterable[str],
    export_rows: Iterable[Mapping[str, Any]],
    entities: Collection[str],
) -> Knowable:
    """Split criterion and attribute ids into shown/excluded for the in-scope ``entities``."""
    known_c: set[str] = set()
    known_a: set[str] = set()
    for row in export_rows:
        if str(row.get("entity_id")) not in entities:
            continue
        if row_cell_state(row) in KNOWN_STATES:
            known_c.add(str(row.get("criterion_id")))
        facts = row.get("facts")
        if isinstance(facts, Mapping):
            known_a.update(str(a) for a, f in facts.items() if _grounded_fact(f))
    crit = list(criterion_ids)
    attr = list(attribute_ids)
    return Knowable(
        shown_criteria=tuple(c for c in crit if c in known_c),
        excluded_criteria=tuple(c for c in crit if c not in known_c),
        shown_attributes=tuple(a for a in attr if a in known_a),
        excluded_attributes=tuple(a for a in attr if a not in known_a),
        entities=len(entities),
    )
