"""Five explicit cell states (CE-01) derived from fields already stored on an assessment.

Every criterion cell of an entity is exactly one of:

* ``evidenced``: a status other than ``silent``/``na`` whose ``basis`` is not ``inferred``.
* ``inferred``: a status other than ``silent``/``na`` with ``basis == "inferred"`` (SO-04); the
  cell shows its evidence and source tiers.
* ``register_not_listed``: a public register was checked and does not list the entity. Defined
  here, never produced yet: no stored field records a register negative (later item).
* ``not_stated``: nothing public was found (status ``silent``, or a presence
  criterion's ``not_stated``), or no assessment exists for an
  applicable criterion of an in-scope entity. Never scored or ranked as 0.
* ``na``: the criterion does not apply (status ``na``, criterion not applicable to the entity's
  segments, or entity out of scope).

Only ``evidenced`` and ``inferred`` count as disclosed in a column's disclosure rate; ``na`` cells
are left out of its denominator.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from core.assessment_store import BASIS_INFERRED
from core.scope_pack import PRESENCE_NOT_STATED

EVIDENCED: Final = "evidenced"
INFERRED: Final = "inferred"
REGISTER_NOT_LISTED: Final = "register_not_listed"
NOT_STATED: Final = "not_stated"
NA: Final = "na"
CELL_STATES: Final = (EVIDENCED, INFERRED, REGISTER_NOT_LISTED, NOT_STATED, NA)
DISCLOSED: Final = frozenset({EVIDENCED, INFERRED})

CELL_STATE_WORDS: Final[Mapping[str, str]] = {
    EVIDENCED: "evidenced",
    INFERRED: "inferred (tier + evidence)",
    REGISTER_NOT_LISTED: "register checked, not listed",
    NOT_STATED: "not publicly stated",
    NA: "n.a.",
}

_SILENT: Final = "silent"


def cell_state(status: str | None, basis: str | None) -> str:
    """State of one assessed cell from its stored ``status`` and ``basis``.

    ``status`` ``None`` means no assessment for an applicable criterion (``not_stated``).
    """
    if status is None or status in (_SILENT, PRESENCE_NOT_STATED):  # PA-01
        return NOT_STATED
    if status == NA:
        return NA
    return INFERRED if basis == BASIS_INFERRED else EVIDENCED


def row_cell_state(row: Mapping[str, Any]) -> str:
    """:func:`cell_state` of one ``export`` JSON line."""
    status = row.get("status")
    basis = row.get("basis")
    return cell_state(
        None if status is None else str(status), None if basis is None else str(basis)
    )


def disclosure_count(states: Mapping[str, int]) -> tuple[int, int]:
    """``(disclosed, applicable)``: cells in :data:`DISCLOSED` states and non-``na`` cells."""
    total = sum(n for s, n in states.items() if s != NA)
    return sum(n for s, n in states.items() if s in DISCLOSED), total


def disclosure_rate(states: Mapping[str, int]) -> float | None:
    """Share of non-``na`` cells that are disclosed; ``None`` when every cell is ``na``."""
    disclosed, total = disclosure_count(states)
    return disclosed / total if total else None
