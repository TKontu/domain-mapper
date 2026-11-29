"""Split two blind judges' answers into agreed and disputed cells (GS-07, ARCHITECTURE.md §7).

Inputs: judge A and judge B ``answers.json`` files (cell id -> ``{status, quote, note}``, the
shape :mod:`core.gold_import` reads; bounded, ~40 cells) and the GS-01 ``cells.jsonl``
(streamed; only cell ids are kept). A cell is *agreed* when both judges give the same non-empty
status (``cant_judge`` vs ``cant_judge`` agrees) and *disputed* when at least one judge answered
and the statuses differ (a missing answer differs from any status). Cells neither judge answered
are counted as unjudged.

Outputs, written atomically (``.tmp`` then rename) under ``out``: ``agreed.json`` (judge A's
answer for each agreed cell, same shape gold-import reads) and ``disputed.jsonl`` (cell id plus
both judges' status, quote and note, for an adjudicator). With ``resolved`` (an adjudicator's
``answers.json``), ``answers.json`` merges agreed answers with resolutions; a resolved cell not
in the disputed set is refused and the still-open dispute count is reported.

An answer naming an unknown cell raises :class:`GoldAdjudicateError` naming the cell id only,
never quote or note text. Existing outputs are refused unless ``force``. Production caller:
``landscape gold-adjudicate`` (:func:`app.cli.gold_adjudicate`); consumer: ``gold-import``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final

AGREED_FILE: Final = "agreed.json"
DISPUTED_FILE: Final = "disputed.jsonl"
ANSWERS_FILE: Final = "answers.json"


class GoldAdjudicateError(ValueError):
    """Judge answers cannot be adjudicated."""


@dataclass(frozen=True)
class AdjudicateSummary:
    agreed: int
    disputed: int
    unjudged: int
    resolved: int = 0
    open: int = 0


def _cell_ids(path: Path) -> set[str]:
    ids: set[str] = set()
    with path.open(encoding="utf-8") as handle:
        for lineno, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                raise GoldAdjudicateError(f"cells line {lineno}: not valid JSON") from None
            if not isinstance(obj, dict) or not isinstance(obj.get("cell_id"), str):
                raise GoldAdjudicateError(f"cells line {lineno}: missing cell_id")
            ids.add(obj["cell_id"])
    return ids


def _answers(path: Path, label: str, cells: set[str]) -> dict[str, dict[str, object]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise GoldAdjudicateError(f"{label} answers: not valid JSON") from None
    if not isinstance(raw, dict):
        raise GoldAdjudicateError(f"{label} answers: expected a JSON object")
    out: dict[str, dict[str, object]] = {}
    for cid in sorted(raw):
        if cid not in cells:
            raise GoldAdjudicateError(f"{label} answer for unknown cell {cid}")
        ans = raw[cid]
        if not isinstance(ans, dict):
            raise GoldAdjudicateError(f"{label} cell {cid}: answer is not a JSON object")
        status = ans.get("status")
        if status is None or status == "":
            continue
        if not isinstance(status, str):
            raise GoldAdjudicateError(f"{label} cell {cid}: status is not a string")
        out[cid] = ans
    return out


def _atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _dump(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _side(ans: dict[str, object] | None) -> dict[str, object]:
    if ans is None:
        return {"status": None, "quote": "", "note": ""}
    return {"status": ans.get("status"), "quote": ans.get("quote", ""), "note": ans.get("note", "")}


def adjudicate(
    a_path: Path,
    b_path: Path,
    cells_path: Path,
    out: Path,
    *,
    resolved_path: Path | None = None,
    force: bool = False,
) -> AdjudicateSummary:
    """Write agreed/disputed (and, with ``resolved_path``, merged answers) under ``out``."""
    targets = [out / AGREED_FILE, out / DISPUTED_FILE]
    if resolved_path is not None:
        targets.append(out / ANSWERS_FILE)
    if not force:
        for target in targets:
            if target.exists():
                raise GoldAdjudicateError(f"{target} exists; pass --force to overwrite")
    cells = _cell_ids(cells_path)
    a = _answers(a_path, "A", cells)
    b = _answers(b_path, "B", cells)
    agreed: dict[str, dict[str, object]] = {}
    disputed: list[dict[str, object]] = []
    unjudged = 0
    for cid in sorted(cells):
        ans_a, ans_b = a.get(cid), b.get(cid)
        if ans_a is None and ans_b is None:
            unjudged += 1
        elif ans_a is not None and ans_b is not None and ans_a["status"] == ans_b["status"]:
            agreed[cid] = ans_a
        else:
            disputed.append({"cell_id": cid, "a": _side(ans_a), "b": _side(ans_b)})
    merged: dict[str, dict[str, object]] | None = None
    open_count = len(disputed)
    if resolved_path is not None:
        disputed_ids = {str(d["cell_id"]) for d in disputed}
        resolved = _answers(resolved_path, "resolved", cells)
        for cid in sorted(resolved):
            if cid not in disputed_ids:
                raise GoldAdjudicateError(f"resolved cell {cid} is not disputed")
        merged = {**agreed, **resolved}
        open_count = len(disputed_ids - resolved.keys())
    out.mkdir(parents=True, exist_ok=True)
    _atomic(
        out / DISPUTED_FILE,
        "".join(json.dumps(d, ensure_ascii=False, sort_keys=True) + "\n" for d in disputed),
    )
    _atomic(out / AGREED_FILE, _dump(agreed))
    if merged is not None:
        _atomic(out / ANSWERS_FILE, _dump(merged))
    return AdjudicateSummary(
        agreed=len(agreed),
        disputed=len(disputed),
        unjudged=unjudged,
        resolved=0 if merged is None else len(merged) - len(agreed),
        open=open_count,
    )
