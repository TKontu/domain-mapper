"""``landscape site-purge``: list, then remove, what is held from an excluded domain (SITE-707).

Input: SQLite stores, raw stores and run files, all named by the caller; nothing else is read or
changed. :func:`build_list` opens everything read-only and returns the target list.
:func:`apply_list` runs only while that list still describes the inputs (file digests included).

What goes from a store, in one transaction:

* snapshots whose ``url`` or ``final_url`` is on an excluded domain, and their chunks;
* evidence and retrieval rows on those chunks. For the entities of those snapshots (and the
  entities merged with them) also rows on a chunk that no longer exists, whose page is unknown;
* what summarises all pages of such an entity without naming them: briefs with their offerings,
  page notes and screen results;
* an assessment or attribute value that used such rows and has no grounded evidence left. One with
  evidence left stays, but its rationale, written from all pages, is replaced by
  :data:`REMOVED_NOTE`. An assessment without evidence that carries a public-register check stays as
  the holder of that check: ``silent``, ``no_pages``. An assessment of such an entity that records
  neither evidence nor retrieval goes too, because its pages are unknown;
* work units of such an entity except ``crawl``: later runs then work from the pages that are left.
  ``crawl`` units stay done, so that a pack without the exclusion does not fetch the pages again.

A current entity name that ``entity-names`` took from such a page is replaced by the old name its
``entity_name_origin`` row records, and the row goes; what becomes of chains of renames and of
names changed since is in :meth:`_Planner._names`. Text that a model wrote from other pages and the
run files are not searched for the name.

Kept: the entity with its other names and domain, candidates, identifiers, register facts and
checks, and ``run`` and ``llm_call`` rows, which hold no page text. A table unknown to this module
that refers to one of these rows is an error. Foreign keys are checked before the commit; ``VACUUM``
then rewrites the file, so deleted text is not left in free pages.

Run files are JSON or JSON Lines. Rows, list entries and label ids of items read from an excluded
page are removed; an ``export`` row follows the rules for assessments above. Files without such
content are not written. Raw bytes go when no remaining snapshot of a given store has their sha256.
A reference store is only read: its excluded snapshots name more raw bytes to remove from a shared
raw store, and its other snapshots protect theirs.

Order of a run: files, raw bytes, stores. The stores say what the rest must lose, so after an
interruption a new list finds what is left. Memory: ids and digests of one store, one JSON line or
one JSON document. Production caller: :func:`app.cli.site_purge_cmd`.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import shutil
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from adapters.crawl_policy import ExcludedDomains
from core.assess_staged import NO_PAGES
from core.capability_map import item_id
from core.cell_state import row_cell_state

REMOVED_NOTE: Final = "Text removed: it described pages of a domain that is now excluded."
LIST_VERSION: Final = 1

#: Register outcomes that are evidence of their own; the others say nothing without a page.
_REGISTER_OUTCOMES: Final = frozenset({"confirmed", "not_found"})

#: Every column that refers to a removable row, by table. Others are refused.
_REFERENCES: Final = frozenset(
    {
        ("chunk", "snapshot_id"),
        ("entity_name_origin", "snapshot_id"),
        ("evidence", "chunk_id"),
        ("evidence", "assessment_id"),
        ("evidence", "attribute_value_id"),
        ("evidence", "offering_row_id"),
        ("assessment", "entity_brief_id"),
        ("assessment_retrieval", "assessment_id"),
        ("assessment_retrieval", "chunk_id"),
        ("assessment_vote", "assessment_id"),
        ("claim_check", "assessment_id"),
        ("offering", "entity_brief_id"),
        ("support_check", "evidence_id"),
        ("market_presence", "evidence_id"),
        ("inference_premise", "inference_id"),
        ("inference_premise", "evidence_id"),
    }
)
_REFERENCE_NAMES: Final = frozenset(c for _, c in _REFERENCES)

#: Referring rows first, so that a store with enforced foreign keys accepts the order.
DELETE_ORDER: tuple[str, ...] = (
    "support_check",
    "market_presence",
    "inference_premise",
    "inference",
    "claim_check",
    "assessment_vote",
    "assessment_retrieval",
    "evidence",
    "assessment",
    "attribute_value",
    "offering",
    "entity_brief",
    "page_note",
    "screen_result",
    "entity_name_origin",
    "work_unit",
    "chunk",
    "snapshot",
)

#: ``assessment`` columns cleared when only the register check is left.
_CLEARED: Final = (
    "confidence",
    "route_confidence",
    "omitted_chunks",
    "precap_status",
    "cap_reason",
    "own_abstain_reason",
)


class PurgeError(ValueError):
    """The inputs cannot be judged or no longer match the reviewed list; nothing is changed."""


AssessmentKey = tuple[int, int, str, str]


@dataclass
class _Plan:
    """What one store loses; the row ids are in the connection's ``temp.gone`` table."""

    delete: dict[str, int]
    rewrite: dict[str, int]
    snapshots: list[int]
    digests: set[str]
    entities: set[int]
    names: dict[str, Any] = field(
        default_factory=dict
    )  # ids and counts; empty if none is concerned
    touched: set[AssessmentKey] = field(default_factory=set)
    untouched: set[AssessmentKey] = field(default_factory=set)


def _moment(value: object) -> str:
    """A stored or exported UTC time in one spelling."""
    when = datetime.fromisoformat(str(value))
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).astimezone(UTC).isoformat()


def _open(path: Path, *, write: bool = False) -> sqlite3.Connection:
    if not path.is_file():
        raise PurgeError(f"store not found: {path}")
    mode = "rw" if write else "ro"
    uri = f"{path.resolve().as_uri()}?mode={mode}"
    return sqlite3.connect(uri, uri=True, isolation_level=None)


def _name_before(name: str, rows: Sequence[tuple[Any, ...]]) -> str:
    """``name`` without the renames that came from removed pages. ``rows``: the renames before it,
    oldest first, as :meth:`_Planner._names` reads them."""
    for _, _, _, old, new, removed, _ in reversed(rows):
        if new == name:
            if not removed:
                break
            name = old
    return name


class _Planner:
    """Fills ``temp.gone`` (table name, rowid) and ``temp.redo`` (assessment id, action)."""

    def __init__(self, db: sqlite3.Connection, excluded: ExcludedDomains) -> None:
        self.db = db
        db.create_function(
            "is_excluded", 1, lambda u: int(excluded.matches(u or "")), deterministic=True
        )
        names = [
            str(n)
            for (n,) in db.execute("SELECT name FROM main.sqlite_master WHERE type = 'table'")
        ]
        self.columns = {
            n: {str(r[1]) for r in db.execute(f'PRAGMA main.table_info("{n}")')} for n in names
        }
        for table, columns in self.columns.items():
            for column in sorted(columns & _REFERENCE_NAMES):
                if (table, column) not in _REFERENCES:
                    raise PurgeError(f"unknown reference {table}.{column}: extend site_purge first")
        if not {"url", "final_url", "sha256", "entity_id"} <= self.columns.get("snapshot", set()):
            raise PurgeError("not a landscape store: no snapshot table")
        db.execute("CREATE TEMP TABLE gone (t TEXT, id INTEGER, PRIMARY KEY (t, id))")
        db.execute("CREATE TEMP TABLE redo (id INTEGER PRIMARY KEY, action TEXT)")
        db.execute("CREATE TEMP TABLE own (id INTEGER PRIMARY KEY)")
        self.put_back: list[tuple[str, int]] = []  # (name, entity)
        self.old_names: list[tuple[str, int]] = []  # (old name, entity_name_origin row)

    def has(self, table: str, *columns: str) -> bool:
        return table in self.columns and set(columns) <= self.columns[table]

    def gone(self, table: str) -> str:
        return f"(SELECT id FROM temp.gone WHERE t = '{table}')"

    def mark(self, table: str, where: str, *needs: str) -> None:
        """Mark the matching rows of ``table``; one that an old store lacks is skipped."""
        if self.has(table, *needs):
            self.db.execute(
                f"INSERT OR IGNORE INTO temp.gone SELECT '{table}', rowid FROM {table}"
                f" WHERE {where}"
            )

    def _entities(self) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO temp.own SELECT entity_id FROM snapshot"
            f" WHERE entity_id IS NOT NULL AND id IN {self.gone('snapshot')}"
        )
        if not self.has("entity", "merged_into"):
            return
        before = -1
        while (now := self.db.execute("SELECT count(*) FROM temp.own").fetchone()[0]) != before:
            before = now
            self.db.execute(
                "INSERT OR IGNORE INTO temp.own SELECT id FROM entity"
                " WHERE merged_into IN (SELECT id FROM temp.own) UNION SELECT merged_into"
                " FROM entity WHERE merged_into IS NOT NULL AND id IN (SELECT id FROM temp.own)"
            )

    def _unsafe_chunk(self, row: str, entity: str) -> str:
        """SQL: ``row`` refers to a removed chunk, or is ``entity``'s and refers to none."""
        return (
            f"({row}.chunk_id IN {self.gone('chunk')} OR ({entity} IN (SELECT id FROM temp.own)"
            f" AND {row}.chunk_id NOT IN (SELECT id FROM chunk)))"
        )

    def _evidence(self) -> None:
        if not self.has("evidence"):
            return
        owners = [
            f"(SELECT o.entity_id FROM {table} o WHERE o.id = evidence.{column})"
            for table, column in (
                ("assessment", "assessment_id"),
                ("attribute_value", "attribute_value_id"),
                ("offering", "offering_row_id"),
            )
            if self.has(table) and self.has("evidence", column)
        ]
        self.mark("evidence", self._unsafe_chunk("evidence", f"coalesce({', '.join(owners)}, 0)"))

    def _premises(self, table: str) -> str:
        """SQL: an inference of ``table``'s row ``v`` has a premise that stays."""
        if not (self.has("inference") and self.has("inference_premise")):
            return "0"
        return (
            "EXISTS (SELECT 1 FROM inference i JOIN inference_premise p ON p.inference_id = i.id"
            f" WHERE i.value_table = '{table}' AND i.value_id = v.id AND (p.evidence_id IS NULL"
            f" OR p.evidence_id NOT IN {self.gone('evidence')}))"
        )

    def _support(self, column: str) -> tuple[str, str, str]:
        """SQL for row ``v``: lost evidence, has grounded evidence left, has any evidence."""
        if not self.has("evidence", column):
            return "0", "0", "0"
        own = f"FROM evidence e WHERE e.{column} = v.id"
        gone = self.gone("evidence")
        return (
            f"EXISTS (SELECT 1 {own} AND e.id IN {gone})",
            f"EXISTS (SELECT 1 {own} AND e.grounded AND e.id NOT IN {gone})",
            f"EXISTS (SELECT 1 {own})",
        )

    def _assessments(self, plan: _Plan) -> None:
        if not self.has("assessment"):
            return
        lost, left, some = self._support("assessment_id")
        read_lost = read = "0"
        if self.has("assessment_retrieval"):
            own_rows = "FROM assessment_retrieval r WHERE r.assessment_id = v.id"
            read_lost = f"EXISTS (SELECT 1 {own_rows} AND {self._unsafe_chunk('r', 'v.entity_id')})"
            read = f"EXISTS (SELECT 1 {own_rows})"
        brief = "0"
        if self.has("assessment", "entity_brief_id"):
            brief = f"coalesce(v.entity_brief_id IN {self.gone('entity_brief')}, 0)"
        check = "0"
        if self.has("claim_check"):
            outcomes = ", ".join(f"'{o}'" for o in sorted(_REGISTER_OUTCOMES))
            check = (
                "EXISTS (SELECT 1 FROM claim_check k WHERE k.assessment_id = v.id"
                f" AND k.outcome IN ({outcomes}))"
            )
        rows = self.db.execute(
            f"SELECT v.id, v.entity_id, v.criterion_id, v.created_at,"
            f" v.entity_id IN (SELECT id FROM temp.own), {lost} OR {read_lost} OR {brief},"
            f" {left}, {some} OR {read}, {check}, {self._premises('assessment')}"
            " FROM assessment v ORDER BY v.id"
        ).fetchall()
        for i, entity, criterion, created, own, used, kept, known, register, premise in rows:
            key = (int(i), int(entity), str(criterion), _moment(created))
            if not used and (not own or known or premise):
                if own:
                    plan.untouched.add(key)
                continue
            plan.touched.add(key)
            if kept or premise:
                self.db.execute("INSERT INTO temp.redo VALUES (?, 'kept')", (i,))
            elif register:
                self.db.execute("INSERT INTO temp.redo VALUES (?, 'register')", (i,))
            else:
                self.db.execute("INSERT INTO temp.gone VALUES ('assessment', ?)", (i,))

    def _attribute_values(self) -> None:
        if not self.has("attribute_value"):
            return
        lost, left, some = self._support("attribute_value_id")
        register = " OR ".join(
            ["0"]
            + (
                ["v.register_source IS NOT NULL"]
                if self.has("attribute_value", "register_source")
                else []
            )
            + (["v.source_tier = 'registry'"] if self.has("attribute_value", "source_tier") else [])
        )
        self.db.execute(
            "INSERT OR IGNORE INTO temp.gone SELECT 'attribute_value', v.id FROM attribute_value v"
            f" WHERE ({lost} OR (v.entity_id IN (SELECT id FROM temp.own) AND NOT {some}))"
            f" AND NOT {left} AND NOT coalesce({register}, 0)"
            f" AND NOT {self._premises('attribute_value')}"
        )

    def _names(self, plan: _Plan) -> None:
        """Undo the renames that ``entity-names`` made from removed pages (SITE-710).

        Such a row goes. If its new name is the entity's current one, the old name is put back; a
        name changed since stays. An old name, put back or in a row that stays, may itself come
        from a removed page: then the one before it is used. A snapshot that is no longer stored
        counts as removed for an entity with excluded pages, whose page it may have been; for any
        other entity the name stays and the entity is listed under ``unknown_page``.
        """
        if not (
            self.has("entity_name_origin", "entity_id", "old_name", "new_name", "snapshot_id")
            and self.has("entity", "name")
        ):
            return
        lost = "o.snapshot_id NOT IN (SELECT id FROM snapshot)"
        own = "o.entity_id IN (SELECT id FROM temp.own)"
        cursor = self.db.execute(
            "SELECT o.entity_id, e.name, o.id, o.old_name, o.new_name,"
            f" o.snapshot_id IN {self.gone('snapshot')} OR ({lost} AND {own}), {lost}"
            " FROM entity_name_origin o LEFT JOIN entity e ON e.id = o.entity_id"
            " WHERE o.entity_id IN (SELECT o.entity_id FROM entity_name_origin o WHERE"
            f" o.snapshot_id IN {self.gone('snapshot')} OR {lost}) ORDER BY o.entity_id, o.id"
        )
        removed: list[tuple[int]] = []
        found: dict[str, list[int]] = {"put_back": [], "changed_since": [], "unknown_page": []}
        for entity, group in itertools.groupby(cursor, key=lambda row: row[0]):
            rows = list(group)
            current = rows[0][1]
            if not any(bad for *_, bad, _ in rows):
                found["unknown_page"].append(int(entity))
                continue
            removed += [(int(i),) for _, _, i, _, _, bad, _ in rows if bad]
            if current is not None:
                name = _name_before(current, rows)
                found["changed_since" if name == current else "put_back"].append(int(entity))
                if name != current:
                    self.put_back.append((name, int(entity)))
            for n, (_, _, i, old, _, bad, _) in enumerate(rows):
                if not bad and (name := _name_before(old, rows[:n])) != old:
                    self.old_names.append((name, int(i)))
        self.db.executemany(
            "INSERT OR IGNORE INTO temp.gone VALUES ('entity_name_origin', ?)", removed
        )
        plan.names = {k: ids for k, ids in found.items() if ids}
        if self.old_names:
            plan.names["old_names"] = len(self.old_names)

    def run(self) -> _Plan:
        db, gone = self.db, self.gone
        self.mark("snapshot", "is_excluded(url) OR is_excluded(final_url)")
        plan = _Plan(
            delete={},
            rewrite={},
            snapshots=[
                int(i) for (i,) in db.execute(f"{gone('snapshot').strip('()')} ORDER BY id")
            ],
            digests={
                str(d)
                for (d,) in db.execute(
                    f"SELECT DISTINCT sha256 FROM snapshot WHERE id IN {gone('snapshot')}"
                )
            },
            entities=set(),
        )
        self._entities()
        plan.entities = {int(i) for (i,) in db.execute("SELECT id FROM temp.own")}
        own = "entity_id IN (SELECT id FROM temp.own)"
        redo = "(SELECT id FROM temp.redo WHERE action = 'register')"
        self.mark("chunk", f"snapshot_id IN {gone('snapshot')}")
        for table in ("entity_brief", "page_note", "screen_result"):
            self.mark(table, own)
        self.mark("offering", f"entity_brief_id IN {gone('entity_brief')}")
        self._evidence()
        self._assessments(plan)
        self._attribute_values()
        for table, column in (
            ("assessment", "assessment_id"),
            ("attribute_value", "attribute_value_id"),
            ("offering", "offering_row_id"),
        ):
            self.mark("evidence", f"{column} IN {gone(table)}", column)
        self.mark("evidence", f"assessment_id IN {redo}")
        for table in ("assessment_retrieval", "assessment_vote"):
            self.mark(table, f"assessment_id IN {gone('assessment')} OR assessment_id IN {redo}")
        if self.has("assessment_retrieval") and self.has("assessment"):
            entity = "(SELECT a.entity_id FROM assessment a WHERE a.id = assessment_id)"
            unsafe = self._unsafe_chunk("assessment_retrieval", entity)
            self.mark("assessment_retrieval", unsafe)
        self.mark("claim_check", f"assessment_id IN {gone('assessment')}")
        for table in ("support_check", "market_presence", "inference_premise"):
            self.mark(table, f"evidence_id IN {gone('evidence')}")
        for table in ("support_check", "inference"):
            for owner in ("assessment", "attribute_value"):
                self.mark(table, f"value_table = '{owner}' AND value_id IN {gone(owner)}")
            self.mark(table, f"value_table = 'assessment' AND value_id IN {redo}")
        self.mark(
            "support_check",
            "value_table = 'assessment' AND evidence_id IS NULL"
            " AND value_id IN (SELECT id FROM temp.redo)",
        )
        self.mark("inference_premise", f"inference_id IN {gone('inference')}")
        self.mark("entity_name_origin", f"snapshot_id IN {gone('snapshot')}")
        self._names(plan)
        self.mark(
            "work_unit",
            "stage != 'crawl' AND (unit_key IN (SELECT CAST(id AS TEXT) FROM temp.own) OR"
            " (instr(unit_key, ':') > 0 AND substr(unit_key, 1, instr(unit_key, ':') - 1)"
            " IN (SELECT CAST(id AS TEXT) FROM temp.own)))",
        )
        if self.has("work_unit"):  # units of other entities' assessments that used a removed page
            keys = sorted({(f"{entity}:{criterion}",) for _, entity, criterion, _ in plan.touched})
            for key in keys:
                db.execute(
                    "INSERT OR IGNORE INTO temp.gone SELECT 'work_unit', id FROM work_unit"
                    " WHERE stage = 'assess' AND unit_key = ?",
                    key,
                )
        plan.delete = {
            str(t): int(n)
            for t, n in db.execute("SELECT t, count(*) FROM temp.gone GROUP BY t ORDER BY t")
        }
        plan.rewrite = {
            str(a): int(n)
            for a, n in db.execute(
                "SELECT action, count(*) FROM temp.redo GROUP BY action ORDER BY action"
            )
        }
        return plan

    def apply(self) -> None:
        for table in DELETE_ORDER:
            if self.has(table):
                self.db.execute(f"DELETE FROM {table} WHERE rowid IN {self.gone(table)}")
        for name, entity in self.put_back:
            self.db.execute("UPDATE entity SET name = ? WHERE id = ?", (name, entity))
        for name, row in self.old_names:
            self.db.execute("UPDATE entity_name_origin SET old_name = ? WHERE id = ?", (name, row))
        if not self.has("assessment"):
            return
        brief = ", entity_brief_id = NULL" if self.has("assessment", "entity_brief_id") else ""
        self.db.execute(
            f"UPDATE assessment SET rationale = ?{brief} WHERE id IN (SELECT id FROM temp.redo)",
            (REMOVED_NOTE,),
        )
        cleared = "".join(f", {c} = NULL" for c in _CLEARED if self.has("assessment", c))
        if self.has("assessment", "abstain_reason"):
            cleared += f", abstain_reason = '{NO_PAGES}'"
        self.db.execute(
            f"UPDATE assessment SET status = 'silent', route_kind = 'silent'{cleared}"
            " WHERE id IN (SELECT id FROM temp.redo WHERE action = 'register')"
        )


# --- run files --------------------------------------------------------------------------------


def _walk(value: object) -> Iterator[Mapping[str, Any]]:
    """Every mapping in a JSON value."""
    if isinstance(value, dict):
        yield value
        value = list(value.values())
    if isinstance(value, list):
        for part in value:
            yield from _walk(part)


class _Files:
    """Removes excluded pages, and the label ids of their items, from JSON values."""

    def __init__(self, excluded: ExcludedDomains, plans: Sequence[_Plan]) -> None:
        self._excluded = excluded
        self._items: set[str] = set()
        self._entities = {e for p in plans for e in p.entities}
        self._touched = {k for p in plans for k in p.touched}
        self._untouched = {k for p in plans for k in p.untouched}
        self.removed = 0
        self.rewritten = 0

    def _page(self, value: object) -> bool:
        """Whether ``value`` is a record of an excluded page."""
        return isinstance(value, dict) and any(
            isinstance(value.get(k), str) and self._excluded.matches(value[k])
            for k in ("url", "final_url")
        )

    def collect(self, path: Path) -> None:
        """Remember the ids of the dossier items in ``path`` that were read from excluded pages."""
        for _, value in _documents(path):
            for row in _walk(value):
                if {"entity_id", "kind", "text"} <= row.keys() and self._page(row):
                    self._items.add(item_id(row))

    def _drop(self, value: object) -> bool:
        if isinstance(value, str):
            return value in self._items or (
                value.startswith(("http://", "https://")) and self._excluded.matches(value)
            )
        if isinstance(value, list):  # a verdict: [group, label, item id, answer]
            return any(isinstance(v, str) and v in self._items for v in value) and not all(
                isinstance(v, str) and v in self._items for v in value
            )
        return self._page(value)

    def _prune(self, value: Any) -> Any:
        if isinstance(value, dict):
            out = {}
            for key, part in value.items():
                if key in self._items or (isinstance(part, dict) and self._page(part)):
                    self.removed += 1
                else:
                    out[key] = self._prune(part)
            return out
        if isinstance(value, list):
            kept = []
            for part in value:
                if self._drop(part):
                    self.removed += 1
                else:
                    kept.append(self._prune(part))
            return kept
        return value

    def clean(self, value: Any) -> Any | None:
        """``value`` without excluded content; None if nothing of it stays."""
        if self._page(value):
            self.removed += 1
            return None
        if isinstance(value, dict) and {"criterion_id", "entity_id", "rationale"} <= value.keys():
            return self._export_row(value)
        return self._prune(value)

    def _export_row(self, row: dict[str, Any]) -> dict[str, Any] | None:
        key = (
            int(row["id"]),
            int(row["entity_id"]),
            str(row["criterion_id"]),
            _moment(row["created_at"]),
        )
        evidence = row.get("evidence") or []
        used = any(self._page(e) for e in evidence)
        if key not in self._touched:
            if key[1] in self._entities or used:
                if key not in self._untouched:
                    raise PurgeError(
                        f"export row {key[0]} (entity {key[1]}) is not in a given store, so its"
                        " pages are unknown: add the store it was exported from"
                    )
            return self._with_facts(row)
        left = [e for e in evidence if e.get("grounded") and not self._page(e)]
        register = row.get("register")
        listed = isinstance(register, dict) and register.get("outcome") in _REGISTER_OUTCOMES
        if not left and not listed:
            self.removed += 1
            return None
        self.rewritten += 1
        out = self._with_facts(row)
        # the receipt counts and describes the pages searched, removed ones included
        out.update(rationale=REMOVED_NOTE, receipt=None)
        if left:
            out["evidence"] = [e for e in evidence if not self._page(e)]
            out["origin"] = self._prune(row.get("origin"))
            return out
        cleared: dict[str, Any] = {
            "confidence": None, "precap_status": None, "cap_reason": None, "origin": None,
            "own_abstain_reason": None, "support_judge": None, "support": "unchecked",
            "vote_statuses": [],
        }  # fmt: skip
        out.update({k: v for k, v in cleared.items() if k in row})
        out.update(status="silent", route_kind="silent", evidence=[], abstain_reason=NO_PAGES)
        if "cell_state" in row:
            out["cell_state"] = row_cell_state(out)
        return out

    def _with_facts(self, row: dict[str, Any]) -> dict[str, Any]:
        """``row`` without facts that rest on excluded pages only."""
        facts = row.get("facts")
        if not isinstance(facts, dict):
            return dict(row)
        kept = {}
        for name, fact in facts.items():
            evidence = fact.get("evidence") if isinstance(fact, dict) else None
            left = [e for e in evidence or [] if not self._page(e)]
            if not evidence or len(left) == len(evidence):
                kept[name] = fact
                continue
            self.removed += 1
            if left or (fact.get("receipt") or {}).get("register_source"):
                kept[name] = {**fact, "evidence": left}
        return {**row, "facts": kept}


def _documents(path: Path) -> Iterator[tuple[str, Any]]:
    """``(text, value)`` of each line of a ``.jsonl`` file, or of a whole ``.json`` file."""
    if path.suffix not in (".json", ".jsonl"):
        raise PurgeError(f"unsupported file type: {path}")
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            for text in handle if path.suffix == ".jsonl" else [handle.read()]:
                yield text, json.loads(text) if text.strip() else None
    except FileNotFoundError:
        raise PurgeError(f"file not found: {path}") from None
    except ValueError as exc:
        raise PurgeError(f"unreadable JSON in {path}: {type(exc).__name__}") from None


def _dumped(value: object, like: str) -> str:
    """``value`` as JSON in the layout of the text it replaces."""
    indent = re.match(r"\s*[{\[]\r?\n( +)", like)
    text = json.dumps(value, ensure_ascii=like.isascii(), indent=len(indent[1]) if indent else None)
    return text + ("\n" if like.endswith("\n") else "")


def _cleaned(path: Path, files: _Files) -> Iterator[str]:
    """The new text of ``path``, unchanged documents byte for byte."""
    for text, value in _documents(path):
        if value is None:
            yield text
            continue
        new = files.clean(value)
        if new is None:
            if path.suffix == ".json":
                raise PurgeError(f"the whole document is an excluded page: {path}")
        else:
            yield text if new == value else _dumped(new, text)


# --- the list, and applying it ----------------------------------------------------------------


def _digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _blob(root: Path, digest: str) -> Path:
    return root / digest[:2] / digest[2:4] / digest


def _still_used(path: Path, excluded: ExcludedDomains, digests: set[str]) -> set[str]:
    """The ``digests`` that a snapshot of another site in the store at ``path`` also has."""
    used: set[str] = set()
    with closing(_open(path)) as db:
        for digest, url, final in db.execute("SELECT sha256, url, final_url FROM snapshot"):
            if digest in digests and not (
                excluded.matches(url or "") or excluded.matches(final or "")
            ):
                used.add(str(digest))
    return used


def _excluded_digests(path: Path, excluded: ExcludedDomains) -> set[str]:
    """The sha256 of every excluded snapshot in the reference store at ``path``."""
    try:
        with closing(_open(path)) as db:
            rows = db.execute("SELECT sha256, url, final_url FROM snapshot")
            return {str(d) for d, *urls in rows if any(excluded.matches(u or "") for u in urls)}
    except sqlite3.Error as exc:
        raise PurgeError(f"cannot read store {path}: {exc}") from None


def _plan_store(path: Path, excluded: ExcludedDomains) -> _Plan:
    try:
        with closing(_open(path)) as db:
            return _Planner(db, excluded).run()
    except sqlite3.Error as exc:
        raise PurgeError(f"cannot read store {path}: {exc}") from None


def _build(
    excluded: ExcludedDomains,
    stores: Sequence[Path],
    raw: Sequence[Path],
    files: Sequence[Path],
    references: Sequence[Path],
) -> tuple[dict[str, Any], _Files]:
    plans = [_plan_store(p, excluded) for p in stores]
    digests = {d for p in plans for d in p.digests}
    for path in references:
        digests |= _excluded_digests(path, excluded)
    used = {d for p in (*stores, *references) for d in _still_used(p, excluded, digests)}
    cleaner = _Files(excluded, plans)
    for path in files:
        cleaner.collect(path)
    listed_files = []
    for path in files:
        cleaner.removed = cleaner.rewritten = 0
        for _ in _cleaned(path, cleaner):
            pass
        listed_files.append(
            {
                "path": str(path),
                "sha256": _digest(path),
                "removed": cleaner.removed,
                "rewritten": cleaner.rewritten,
            }
        )
    listed_raw = []
    for root in raw:
        if not root.is_dir():
            raise PurgeError(f"raw store not found: {root}")
        present = {d for d in digests if _blob(root, d).is_file()}
        listed_raw.append(
            {
                "path": str(root),
                "delete": sorted(present - used),
                "kept": sorted(present & used),
                "absent": sorted(digests - present),
            }
        )
    listed = {
        "version": LIST_VERSION,
        "stores": [
            {
                "path": str(path),
                "sha256": _digest(path),
                "snapshots": plan.snapshots,
                "blobs": sorted(plan.digests),
                "delete": plan.delete,
                "rewrite": plan.rewrite,
                # absent if no name is concerned, so that an older list of such a store still holds
                **({"names": plan.names} if plan.names else {}),
            }
            for path, plan in zip(stores, plans, strict=True)
        ],
        "raw": listed_raw,
        "references": [{"path": str(p), "sha256": _digest(p)} for p in references],
        "files": listed_files,
    }
    return listed, cleaner


def build_list(
    excluded: ExcludedDomains,
    stores: Sequence[Path],
    raw: Sequence[Path],
    files: Sequence[Path],
    references: Sequence[Path] = (),
) -> dict[str, Any]:
    """The target list of the given inputs, each once and as an absolute path. Reads only."""
    given = [
        list(dict.fromkeys(p.resolve() for p in paths))
        for paths in (stores, raw, files, references)
    ]
    return _build(excluded, *given)[0]


def _purge_store(path: Path, excluded: ExcludedDomains, listed: Mapping[str, Any]) -> None:
    with closing(_open(path, write=True)) as db:
        db.execute("PRAGMA secure_delete = ON")
        db.execute("BEGIN IMMEDIATE")
        try:
            planner = _Planner(db, excluded)
            plan = planner.run()
            if (plan.delete, plan.rewrite, plan.names) != (
                listed["delete"],
                listed["rewrite"],
                listed.get("names", {}),
            ):
                raise PurgeError(f"{path} differs from the list")
            before = set(db.execute("PRAGMA main.foreign_key_check").fetchall())
            planner.apply()
            broken = set(db.execute("PRAGMA main.foreign_key_check").fetchall()) - before
            if broken:
                tables = ", ".join(sorted({str(row[0]) for row in broken}))
                raise PurgeError(f"{path}: foreign key check failed in {tables}; rolled back")
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    with closing(_open(path, write=True)) as db:
        db.execute("VACUUM")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def apply_list(excluded: ExcludedDomains, listed: Mapping[str, Any]) -> None:
    """Remove what ``listed`` (a :func:`build_list` result) names, if it is still what is there."""
    try:
        stores, raw, files, references = (
            [Path(entry["path"]) for entry in listed[kind]]
            for kind in ("stores", "raw", "files", "references")
        )
    except (KeyError, TypeError) as exc:
        raise PurgeError("not a target list of site-purge") from exc
    now, cleaner = _build(excluded, stores, raw, files, references)
    if now != listed:
        raise PurgeError(
            "the inputs or the result differs from the list; make and review a new one"
        )
    for entry, path in zip(now["files"], files, strict=True):
        if not entry["removed"] and not entry["rewritten"]:
            continue
        tmp = Path(f"{path}.tmp")
        try:
            with tmp.open("w", encoding="utf-8", newline="") as handle:
                handle.writelines(_cleaned(path, cleaner))
                handle.flush()
                os.fsync(handle.fileno())
            shutil.copymode(path, tmp)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    for entry in now["raw"]:
        for digest in entry["delete"]:
            _blob(Path(entry["path"]), digest).unlink(missing_ok=True)
    for entry, path in zip(now["stores"], stores, strict=True):
        if entry["delete"] or entry["rewrite"]:
            try:
                _purge_store(path, excluded, entry)
            except sqlite3.Error as exc:
                raise PurgeError(f"cannot purge store {path}: {exc}") from None
