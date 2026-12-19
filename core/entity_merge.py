"""RD-00: fold one entity (the source) into another (the target) of the same scope.

Used when one organisation was resolved twice, under two primary domains. Dry run by default:
:func:`merge_entities` computes the plan; with ``apply=True`` it writes it in one transaction.

What moves to the target (``entity_id`` re-pointed, row ids and origin kept):
candidates (``resolved_entity_id``), snapshots (the sources; their chunks follow), page notes,
briefs and offerings, cell flags, and assessments as below. Evidence, retrieval, claim and
support-check rows hang off assessment ids, so each value keeps its own origin.

Assessments, per (criterion, rubric version):

* only the source has cells: all of them move;
* both have a current cell: the stronger one (:func:`cell_rank`: published first, then any
  non-silent, then not refuted, then status strength; a tie keeps the target) ends up current
  on the target. When
  the source wins, its rows move and the target's rows for that key move to the source. The
  losing cell is listed in :attr:`MergePlan.conflicts`, never dropped silently.

Attribute values and market presences move unless the target already has one for the same
attribute or (country, type); those stay on the source and are counted in ``kept_on_source``.
Screen results stay on the source (the target keeps its own screen history).

The source is then marked ``status = "merged"``, ``merged_into = target``; its leftover cells
leave the current view (:func:`core.assessment_store.iter_current_assessments`). Nothing is
deleted. Caller: ``landscape entity-merge`` (:func:`app.cli.entity_merge`).
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Connection, Engine

from core import support_check as sc
from core.assess import NA, SILENT
from core.assessment_store import CurrentAssessment, iter_current_assessments
from core.entity_store import STATUS_MERGED
from core.scope_pack import PRESENCE_NOT_STATED

__all__ = ["STATUS_MERGED", "Conflict", "MergeError", "MergePlan", "cell_rank", "merge_entities"]

STATUS_STRENGTH = {"strong": 3, "standard": 2, "weak": 1}
SIMPLE_TABLES: tuple[tuple[str, str], ...] = (
    ("candidate", "resolved_entity_id"),
    ("snapshot", "entity_id"),
    ("page_note", "entity_id"),
    ("entity_brief", "entity_id"),
    ("offering", "entity_id"),
    ("cell_flag", "entity_id"),
)
KEYED_TABLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("attribute_value", ("attribute_id",)),
    ("market_presence", ("country", "presence_type")),
)


class MergeError(ValueError):
    """The merge is refused (unknown, same, merged or out-of-scope entity)."""


@dataclass(frozen=True)
class Conflict:
    """One (criterion, rubric version) where both entities had a current cell."""

    criterion_id: str
    rubric_version: str
    kept: str  # "target" or "source"
    kept_id: int
    kept_status: str
    kept_publish: str
    dropped_id: int
    dropped_status: str
    dropped_publish: str

    def line(self) -> str:
        return (
            f"conflict {self.criterion_id} kept {self.kept} #{self.kept_id} "
            f"{self.kept_status}/{self.kept_publish}, other #{self.dropped_id} "
            f"{self.dropped_status}/{self.dropped_publish}"
        )


@dataclass
class MergePlan:
    source: int
    target: int
    applied: bool = False
    moved: dict[str, int] = field(default_factory=dict)
    kept_on_source: dict[str, int] = field(default_factory=dict)
    conflicts: list[Conflict] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "applied": self.applied,
            "moved": self.moved,
            "kept_on_source": self.kept_on_source,
            "conflicts": [c.__dict__ for c in self.conflicts],
        }


def _validate_scope_id(scope_id: object) -> str:
    if not isinstance(scope_id, str) or not scope_id.strip():
        raise MergeError("scope_id must be a non-blank string")
    if "\r" in scope_id or "\n" in scope_id:
        raise MergeError("scope_id must not contain CR or LF characters")
    return scope_id


def _validate_entity_id(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise MergeError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def cell_rank(publish: str, status: str, reason: str | None = None) -> tuple[int, int, int, int]:
    """Order of two cells under the publish gate.

    Published first, then non-silent, then not refuted by the judges, then status strength.
    """
    if not isinstance(publish, str):
        raise ValueError(f"publish must be a string, got {type(publish).__name__}")
    if not isinstance(status, str):
        raise ValueError(f"status must be a string, got {type(status).__name__}")
    if reason is not None and not isinstance(reason, str):
        raise ValueError(f"reason must be a string or None, got {type(reason).__name__}")
    non_silent = status not in (SILENT, NA, PRESENCE_NOT_STATED, "")  # PA-01
    return (
        publish == sc.PUBLISHED,
        non_silent,
        reason != sc.REFUTED,
        STATUS_STRENGTH.get(status, 0),
    )


def _gates(
    conn: Connection,
    rows: Sequence[CurrentAssessment],
    two_judge: Collection[str] = sc.TWO_JUDGE,
) -> dict[int, tuple[str, str | None]]:
    supports = sc.cell_supports(conn, [r.id for r in rows])
    out: dict[int, tuple[str, str | None]] = {}
    for row in rows:
        verdict, _, judges = supports.get(row.id) or (sc.UNCHECKED, "", ())
        grounded = any(ev.grounded for ev in row.evidence) if row.evidence else None
        out[row.id] = sc.publish_decision(
            row.status,
            row.basis,
            grounded,
            verdict,
            judges,
            row.extractor_model,
            two_judge=two_judge,
        )
    return out


def _label(gate: tuple[str, str | None]) -> str:
    return gate[0] if gate[1] is None else f"{gate[0]}:{gate[1]}"


def _check(conn: Connection, scope_id: str, source: int, target: int) -> None:
    found = {
        r.id: r
        for r in conn.execute(
            sa.text("SELECT id, scope_id, status FROM entity WHERE id IN (:s, :t)"),
            {"s": source, "t": target},
        )
    }
    for eid in (source, target):
        row = found.get(eid)
        if row is None:
            raise MergeError(f"entity {eid} not found")
        if row.scope_id != scope_id:
            raise MergeError(f"entity {eid} is not in scope {scope_id}")
        if row.status == STATUS_MERGED:
            raise MergeError(f"entity {eid} is already merged")


def _move(conn: Connection, table: str, col: str, ids: Sequence[int], to: int, apply: bool) -> int:
    if ids and apply:
        conn.execute(
            sa.text(f"UPDATE {table} SET {col} = :to WHERE id IN :ids").bindparams(
                sa.bindparam("ids", expanding=True)
            ),
            {"to": to, "ids": list(ids)},
        )
    return len(ids)


def _ids(conn: Connection, sql: str, **params: Any) -> list[int]:
    return [r[0] for r in conn.execute(sa.text(sql), params)]


def merge_entities(
    engine: Engine,
    scope_id: str,
    source: int,
    target: int,
    *,
    apply: bool = False,
    two_judge: Collection[str] = sc.TWO_JUDGE,
) -> MergePlan:
    """Plan (and with ``apply`` write) folding ``source`` into ``target``; see the module doc.

    ``two_judge``: the status ids that the publish gate wants two judges for
    (:func:`core.support_check.two_judge_ids`)."""
    _validate_scope_id(scope_id)
    _validate_entity_id(source, "source")
    _validate_entity_id(target, "target")
    if source == target:
        raise MergeError("source and target are the same entity")
    if not isinstance(apply, bool):
        raise MergeError(f"apply must be a bool, got {type(apply).__name__}")
    plan = MergePlan(source=source, target=target)
    with engine.begin() as conn:
        _check(conn, scope_id, source, target)
        for table, col in SIMPLE_TABLES:
            ids = _ids(conn, f"SELECT id FROM {table} WHERE {col} = :s", s=source)
            plan.moved[table] = _move(conn, table, col, ids, target, apply)
        for table, keys in KEYED_TABLES:
            cols = ", ".join(keys)
            have = {
                tuple(r)
                for r in conn.execute(
                    sa.text(f"SELECT {cols} FROM {table} WHERE entity_id = :t"), {"t": target}
                )
            }
            rows = list(
                conn.execute(
                    sa.text(f"SELECT id, {cols} FROM {table} WHERE entity_id = :s"), {"s": source}
                )
            )
            ids = [r[0] for r in rows if tuple(r[1:]) not in have]
            plan.moved[table] = _move(conn, table, "entity_id", ids, target, apply)
            plan.kept_on_source[table] = len(rows) - len(ids)
        plan.kept_on_source["screen_result"] = len(
            _ids(conn, "SELECT id FROM screen_result WHERE entity_id = :s", s=source)
        )
        plan.moved["assessment"] = _merge_assessments(conn, plan, apply, two_judge)
        if apply:
            conn.execute(
                sa.text("UPDATE entity SET status = :m, merged_into = :t WHERE id = :s"),
                {"m": STATUS_MERGED, "t": target, "s": source},
            )
            plan.applied = True
    return plan


def _merge_assessments(
    conn: Connection, plan: MergePlan, apply: bool, two_judge: Collection[str]
) -> int:
    source, target = plan.source, plan.target
    current = list(iter_current_assessments(conn, entity_ids=[source, target]))
    gates = _gates(conn, current, two_judge)
    by_key: dict[tuple[str, str], dict[int, CurrentAssessment]] = {}
    for row in current:
        by_key.setdefault((row.criterion_id, row.rubric_version), {})[row.entity_id] = row
    moved = 0
    for (criterion, version), cells in sorted(by_key.items()):

        def key_ids(eid: int, c: str = criterion, v: str = version) -> list[int]:
            return _ids(
                conn,
                "SELECT id FROM assessment WHERE entity_id = :e AND criterion_id = :c"
                " AND rubric_version = :v",
                e=eid,
                c=c,
                v=v,
            )

        s_cell, t_cell = cells.get(source), cells.get(target)
        if s_cell is None:
            continue
        if t_cell is None:
            moved += _move(conn, "assessment", "entity_id", key_ids(source), target, apply)
            continue
        s_rank = cell_rank(gates[s_cell.id][0], s_cell.status, gates[s_cell.id][1])
        t_rank = cell_rank(gates[t_cell.id][0], t_cell.status, gates[t_cell.id][1])
        source_wins = s_rank > t_rank
        kept, other = (s_cell, t_cell) if source_wins else (t_cell, s_cell)
        plan.conflicts.append(
            Conflict(
                criterion_id=criterion,
                rubric_version=version,
                kept="source" if source_wins else "target",
                kept_id=kept.id,
                kept_status=kept.status,
                kept_publish=_label(gates[kept.id]),
                dropped_id=other.id,
                dropped_status=other.status,
                dropped_publish=_label(gates[other.id]),
            )
        )
        if source_wins:
            s_ids, t_ids = key_ids(source), key_ids(target)
            moved += _move(conn, "assessment", "entity_id", s_ids, target, apply)
            _move(conn, "assessment", "entity_id", t_ids, source, apply)
    return moved
