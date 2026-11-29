"""Gold-set anchor subset for minimum human review (GS-06).

:func:`pick_anchor` names a small fixed subset of GS-01 cells for the operator to label. The pick
is deterministic for a seed: cells are grouped by model status (from ``cells.key.jsonl``), each
group is shuffled with ``random.Random(seed)``, then statuses take turns (sorted by id); each turn
takes the cell of that status whose entity (``primary_domain``) and then criterion are least
represented among cells chosen so far (ties: shuffled order). So every status is represented when
``n`` is at least the number of statuses. The returned ``strata`` counts are for the planner's
file only; :func:`read_anchor` returns cell ids alone, and review pages never see a status.
Memory: one small record per cell (ids, domain, criterion, status), bounded by the cells file.
"""

from __future__ import annotations

import json
import random
from collections import Counter
from collections.abc import Iterator
from pathlib import Path


def _rows(path: Path) -> Iterator[dict[str, object]]:
    with path.open(encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            if not line.strip():
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError(f"{path}:{n}: not a JSON object")
            yield obj


def pick_anchor(cells_path: Path, key_path: Path, *, n: int, seed: int) -> dict[str, object]:
    """Return ``{"cell_ids", "n", "seed", "strata"}``; ``n`` is capped at the cell count.

    Raises ``ValueError`` for a negative ``n``, a malformed line or a cell with no key status.
    """
    if n < 0:
        raise ValueError("n must be >= 0")
    status: dict[str, str] = {}
    for row in _rows(key_path):
        cid, st = row.get("cell_id"), row.get("status")
        if isinstance(cid, str) and isinstance(st, str):
            status[cid] = st
    cells: list[tuple[str, str, str]] = []
    for row in _rows(cells_path):
        cid = row.get("cell_id")
        if not isinstance(cid, str):
            raise ValueError(f"{cells_path}: cell without cell_id")
        if cid not in status:
            raise ValueError(f"cell {cid!r} has no status in {key_path}")
        dom, crit = row.get("primary_domain"), row.get("criterion_id")
        cells.append(
            (cid, dom if isinstance(dom, str) else "", crit if isinstance(crit, str) else "")
        )
    rng = random.Random(seed)
    groups: dict[str, list[tuple[str, str, str]]] = {}
    for cell in cells:
        groups.setdefault(status[cell[0]], []).append(cell)
    for st in sorted(groups):
        rng.shuffle(groups[st])
    target = min(n, len(cells))
    chosen: list[str] = []
    strata: Counter[str] = Counter()
    doms: Counter[str] = Counter()
    crits: Counter[str] = Counter()
    while len(chosen) < target:
        for st in sorted(groups):
            group = groups[st]
            if not group or len(chosen) >= target:
                continue
            best = min(range(len(group)), key=lambda i: (doms[group[i][1]], crits[group[i][2]], i))
            cid, dom, crit = group.pop(best)
            chosen.append(cid)
            strata[st] += 1
            doms[dom] += 1
            crits[crit] += 1
    return {
        "cell_ids": chosen,
        "n": len(chosen),
        "seed": seed,
        "strata": dict(sorted(strata.items())),
    }


def write_anchor(path: Path, anchor: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(anchor, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_anchor(path: Path) -> list[str]:
    """Cell ids of an anchor file (strata and other fields are ignored)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    ids = data.get("cell_ids") if isinstance(data, dict) else None
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError(f"{path}: cell_ids must be a list of strings")
    return list(ids)
