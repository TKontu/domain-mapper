"""Five explicit cell states (CE-01) derived from fields already stored on an assessment.

Every criterion cell of an entity is exactly one of:

* ``evidenced``: a status other than ``silent``/``na`` whose ``basis`` is not ``inferred``.
* ``inferred``: a status other than ``silent``/``na`` with ``basis == "inferred"`` (SO-04); the
  cell shows its evidence and source tiers.
* ``register_listed``: a silent cell whose exported register check (``register`` key, latest
  ``claim_check`` row) lists the entity; counts as disclosed (a public source).
* ``register_not_listed``: a silent cell whose register check found the entity in no entry of a
  complete register (``not_found``; the engine keeps that only with a high/medium identifier).
* ``not_stated``: nothing public was found (status ``silent``, or a presence
  criterion's ``not_stated``), or no assessment exists for an
  applicable criterion of an in-scope entity. Never scored or ranked as 0.
* ``na``: the criterion does not apply (status ``na``, criterion not applicable to the entity's
  segments, or entity out of scope).

Only ``evidenced`` and ``inferred`` count as disclosed in a column's disclosure rate; ``na`` cells
are left out of its denominator.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

from core.assessment_store import BASIS_INFERRED
from core.scope_pack import PRESENCE_NOT_STATED

EVIDENCED: Final = "evidenced"
INFERRED: Final = "inferred"
REGISTER_LISTED: Final = "register_listed"
REGISTER_NOT_LISTED: Final = "register_not_listed"
NOT_STATED: Final = "not_stated"
NA: Final = "na"
CELL_STATES: Final = (EVIDENCED, INFERRED, REGISTER_LISTED, REGISTER_NOT_LISTED, NOT_STATED, NA)
DISCLOSED: Final = frozenset({EVIDENCED, INFERRED, REGISTER_LISTED})

CELL_STATE_WORDS: Final[Mapping[str, str]] = {
    EVIDENCED: "evidenced",
    INFERRED: "inferred (tier + evidence)",
    REGISTER_LISTED: "register: listed",
    REGISTER_NOT_LISTED: "register checked, not listed",
    NOT_STATED: "not publicly stated",
    NA: "n.a.",
}

_SILENT: Final = "silent"


def _check_optional_str(name: str, value: object) -> None:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{name} must be a str or None, got {type(value).__name__}")


def _check_states(states: object) -> None:
    """Validate a ``{state: count}`` mapping (str keys, non-bool int values >= 0)."""
    if not isinstance(states, Mapping):
        raise ValueError(f"states must be a Mapping, got {type(states).__name__}")
    for key, n in states.items():
        if not isinstance(key, str):
            raise ValueError(f"states key must be a str, got {type(key).__name__}")
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise ValueError(f"states[{key!r}] must be a non-negative int, got {n!r}")


def cell_state(status: str | None, basis: str | None) -> str:
    """State of one assessed cell from its stored ``status`` and ``basis``.

    ``status`` ``None`` means no assessment for an applicable criterion (``not_stated``).
    """
    _check_optional_str("status", status)
    _check_optional_str("basis", basis)
    if status is None or status in (_SILENT, PRESENCE_NOT_STATED):  # PA-01
        return NOT_STATED
    if status == NA:
        return NA
    return INFERRED if basis == BASIS_INFERRED else EVIDENCED


_REGISTER_STATES: Final[Mapping[str, str]] = {
    "confirmed": REGISTER_LISTED,
    "not_found": REGISTER_NOT_LISTED,
}


def row_cell_state(row: Mapping[str, Any]) -> str:
    """:func:`cell_state` of one ``export`` JSON line; a ``not_stated`` cell with a register
    outcome (``register`` key) of ``confirmed``/``not_found`` takes the register state."""
    if not isinstance(row, Mapping):
        raise ValueError(f"row must be a Mapping, got {type(row).__name__}")
    status = row.get("status")
    basis = row.get("basis")
    state = cell_state(
        None if status is None else str(status), None if basis is None else str(basis)
    )
    register = row.get("register")
    if state == NOT_STATED and isinstance(register, Mapping):
        return _REGISTER_STATES.get(str(register.get("outcome")), state)
    return state


def register_note(register: Mapping[str, Any] | None) -> str | None:
    """Words for a register outcome: listed (id, scope, validity) or checked, not listed.

    ``None`` for no check or an outcome that answers neither (not checkable, contradicted).
    """
    if not isinstance(register, Mapping):
        return None  # no check (None) or a non-Mapping value: tolerated, nothing to say
    matches = register.get("matches") or []
    if register.get("outcome") == "confirmed":
        if isinstance(matches, str | bytes) or not isinstance(matches, Sequence):
            raise ValueError(f"register matches must be a list, got {type(matches).__name__}")
        for m in matches:
            if not isinstance(m, Mapping):
                raise ValueError(f"register match must be a Mapping, got {type(m).__name__}")
    checked = f"checked {register.get('check_date')}"
    outcome = register.get("outcome")
    if outcome == "not_found":
        return f"register checked, not listed ({checked})"
    if outcome != "confirmed":
        return None
    parts = []
    for m in matches:
        bits = [str(m.get("register_id") or "")]
        if m.get("scope"):
            bits.append(f"scope: {m['scope']}")
        bits.append(f"valid until {m.get('valid_until') or 'not stated'}")
        parts.append("; ".join(b for b in bits if b))
    return f"register: listed ({'; '.join([*parts, checked])})"


def disclosure_count(states: Mapping[str, int]) -> tuple[int, int]:
    """``(disclosed, applicable)``: cells in :data:`DISCLOSED` states and non-``na`` cells."""
    _check_states(states)
    total = sum(n for s, n in states.items() if s != NA)
    return sum(n for s, n in states.items() if s in DISCLOSED), total


def disclosure_rate(states: Mapping[str, int]) -> float | None:
    """Share of non-``na`` cells that are disclosed; ``None`` when every cell is ``na``."""
    disclosed, total = disclosure_count(states)
    return disclosed / total if total else None
