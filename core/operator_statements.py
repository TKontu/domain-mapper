"""OPFACT-721: facts that the operator states, shown on the capability map as a tier of their own.

A private JSON Lines file has one statement per row: provider, column, answer (``Y``, ``N`` or
``?``), the operator's own words, the date, and the file they came in with its digest (the
receipt). The statements are put on the finished map, after its columns are selected, so they never
decide which columns it has:

* ``Y`` fills an empty cell; a filled one keeps its evidence and gets a note that the operator
  confirms it, or a conflict when the operator states another value;
* ``N`` gives an empty cell the state ``not_offered``; a filled one keeps its evidence, shows both
  and is listed as a conflict;
* ``?`` changes nothing.

An operator statement is not evidence found by a model: nothing but the map reads the file.

Production caller: ``landscape capability-map --operator-statements``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Final

from core.capability_map import (
    NOT_DISCLOSED,
    NOT_OFFERED,
    OPERATOR,
    OPERATOR_DETAIL,
    SCOPE_GROUP,
    Cell,
    Column,
)

ANSWERS: Final = ("Y", "N", "?")
_REQUIRED: Final = ("entity_id", "column", "answer", "verbatim", "date", "receipt", "sha256")
_OPTIONAL: Final = ("value", "unit", "detail")
RULE: Final = "operator statement, not evidence found by a model"


class OperatorStatementsError(ValueError):
    """The file, or a statement in it, cannot be used."""


@dataclass(frozen=True)
class Statement:
    """One row of the file; ``value`` includes the unit, ``receipt`` is the bare file name."""

    line: int
    entity_id: int
    column: str
    answer: str
    verbatim: str
    date: str
    receipt: str
    sha256: str
    value: str = ""
    detail: Mapping[str, object] = field(default_factory=dict)


def _fold(text: str) -> str:
    return " ".join(text.split()).casefold()


def load_statements(path: Path) -> list[Statement]:
    """The statements of ``path``; a receipt is looked up from the folder of ``path``."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise OperatorStatementsError(f"cannot read the file: {exc}") from None
    digests: dict[str, str] = {}
    out = [_statement(n, x, path.parent, digests) for n, x in enumerate(lines, 1) if x.strip()]
    if not out:
        raise OperatorStatementsError("no statement in the file")
    return out


def _statement(n: int, line: str, folder: Path, digests: dict[str, str]) -> Statement:
    def refuse(why: str) -> OperatorStatementsError:
        return OperatorStatementsError(f"line {n}: {why}")

    try:
        row = json.loads(line)
    except ValueError:
        raise refuse("not JSON") from None
    if not isinstance(row, dict):
        raise refuse("not an object")
    if unknown := sorted(set(row) - {*_REQUIRED, *_OPTIONAL}):
        raise refuse(f"unknown key {', '.join(unknown)}")
    if type(row.get("entity_id")) is not int:
        raise refuse("entity_id is not a number")
    text: dict[str, str] = {}
    for key in _REQUIRED[1:]:
        value = row.get(key)
        if not isinstance(value, str) or not value.strip():
            raise refuse(f"no {key}")
        text[key] = value.strip()
    if text["answer"] not in ANSWERS:
        raise refuse("answer is not Y, N or ?")
    try:
        day = date.fromisoformat(text["date"]).isoformat()
    except ValueError:
        day = ""
    if day != text["date"]:
        raise refuse("date is not YYYY-MM-DD")
    name = text["receipt"]
    if name not in digests:
        try:
            digests[name] = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        except OSError:
            raise refuse("the receipt file cannot be read") from None
    if digests[name] != text["sha256"].lower():
        raise refuse("the receipt file has another sha256 than the statement names")
    value = row.get("value", "")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    unit = row.get("unit", "")
    if not isinstance(value, str) or not isinstance(unit, str):
        raise refuse("value or unit is not text")
    if (value.strip() or unit.strip()) and text["answer"] != "Y":
        raise refuse("only the answer Y takes a value")
    if unit.strip() and not value.strip():
        raise refuse("a unit without a value")
    detail = row.get("detail", {})
    if not isinstance(detail, dict) or not all(_is_detail(v) for v in detail.values()):
        raise refuse("detail is not an object of texts or lists of texts")
    return Statement(
        line=n,
        entity_id=row["entity_id"],
        column=text["column"],
        answer=text["answer"],
        verbatim=text["verbatim"],
        date=day,
        receipt=Path(name).name,
        sha256=digests[name],
        value=" ".join(f"{value} {unit}".split()),
        detail=detail,
    )


def _is_detail(value: object) -> bool:
    return isinstance(value, str) or (
        isinstance(value, list) and all(isinstance(x, str) for x in value)
    )


def _find_column(statement: Statement, columns: Sequence[Column]) -> Column:
    """The column that ``statement`` names by its key or its label, if it may speak about it."""
    found = [c for c in columns if c.key == statement.column] or [
        c for c in columns if _fold(c.label) == _fold(statement.column)
    ]
    where = f"line {statement.line}: column {statement.column!r}"
    if not found:
        raise OperatorStatementsError(f"{where} is not a column of the map")
    if len(found) > 1:
        keys = ", ".join(c.key for c in found)
        raise OperatorStatementsError(f"{where} is the label of several columns: use {keys}")
    column = found[0]
    if column.group in ("accreditation", SCOPE_GROUP) or _from_register(column):
        raise OperatorStatementsError(f"{where} is filled from registers only")
    if column.group == "facts" and statement.answer == "Y" and not statement.value:
        raise OperatorStatementsError(f"{where} needs a value")
    if column.group != "facts" and statement.value:
        raise OperatorStatementsError(f"{where} takes no value")
    return column


def _from_register(column: Column) -> bool:
    """A fact column with a register receipt in any cell, or the country of the identifiers."""
    return column.group == "facts" and (
        column.key == "facts:country" or any(c.detail.get("sha256") for c in column.cells.values())
    )


def apply_statements(
    columns: Sequence[Column],
    shown: Sequence[Column],
    statements: Iterable[Statement],
    entity_ids: Collection[int],
) -> tuple[list[Column], dict[str, object]]:
    """``shown`` with the statements in its cells, and their report for ``fill.json``.

    ``columns`` are all columns that were considered. A statement about one that the map does not
    show is only reported. The given columns and cells are not changed. Raises
    :class:`OperatorStatementsError` for an unknown provider or column and for a contradiction.
    """
    groups: dict[tuple[str, int], list[Statement]] = {}
    unsure = read = 0
    for s in statements:
        read += 1
        if s.entity_id not in entity_ids:
            raise OperatorStatementsError(
                f"line {s.line}: provider {s.entity_id} is not on the map"
            )
        column = _find_column(s, columns)
        if s.answer == "?":
            unsure += 1
            continue
        same = groups.setdefault((column.key, s.entity_id), [])
        if same and (same[0].answer, _fold(same[0].value)) != (s.answer, _fold(s.value)):
            raise OperatorStatementsError(
                f"lines {same[0].line} and {s.line} contradict each other"
            )
        same.append(s)
    out = {c.key: replace(c, cells=dict(c.cells)) for c in shown}
    cells: dict[str, list[dict[str, object]]] = {
        k: [] for k in ("filled", "confirmed", "not_offered", "conflicts", "column_not_on_map")
    }
    for (key, eid), said in groups.items():
        place: dict[str, object] = {"entity_id": eid, "column": key, "date": _day(said)}
        target = out.get(key)
        if target is None:
            cells["column_not_on_map"].append({**place, "answer": said[0].answer})
            continue
        old = target.cells.get(eid)
        kind, target.cells[eid] = _cell(old, said)
        if kind == "conflicts" and old is not None:
            place |= {"map": old.text, "operator": said[0].value or "not offered"}
        cells[kind].append(place)
    return list(out.values()), {"statements": read, "unsure": unsure, **cells}


def _day(said: Sequence[Statement]) -> str:
    return max(s.date for s in said)


def _cell(old: Cell | None, said: Sequence[Statement]) -> tuple[str, Cell]:
    """What became of the cell, and the cell with the agreeing statements ``said``."""
    first, day = said[0], _day(said)
    source = f"operator statement {day}"
    record: dict[str, object] = {
        "statements": [
            {"verbatim": s.verbatim, "date": s.date, "receipt": s.receipt, "sha256": s.sha256,
             "detail": detail_text(s.detail)}
            for s in said
        ],
    }  # fmt: skip
    if old is not None and old.state != NOT_DISCLOSED:
        if first.answer == "N":
            kind, note = "conflicts", f"operator says: not offered ({day})"
        elif first.value and _fold(first.value) != _fold(old.text):
            kind, note = "conflicts", f"operator says: {first.value} ({day})"
        else:
            kind, note = "confirmed", f"confirmed by {source}"
        detail = {**old.detail, OPERATOR_DETAIL: {**record, "note": note}}
        return kind, replace(old, detail=detail)
    why = "The operator states this; it is not evidence found by a model."
    if old is not None:
        why += f" Before: {old.text}."
    detail = {"rule": RULE, "why": why, OPERATOR_DETAIL: record}
    title = f"{source} — “{first.verbatim}”"
    if first.answer == "N":
        return "not_offered", Cell(f"not offered ({source})", title, "", NOT_OFFERED, detail)
    text = f"{first.value} ({source})" if first.value else source
    return "filled", Cell(text, title, "", OPERATOR, detail)


def detail_text(detail: Mapping[str, object]) -> str:
    """The optional detail of a statement in words."""
    return "; ".join(
        f"{k}: {', '.join(v) if isinstance(v, list) else v}" for k, v in detail.items() if v
    )
