"""Static comparison page (FE-08): 2 to 4 entities side by side, criterion by criterion.

Columns are the selected entities in the order given; rows are the rubric topics and their criteria
in rubric order. Inputs, cell markup and escaping are those of :mod:`app.mosaic`. Both JSON Lines
inputs are streamed and only rows of the selected entities are kept, so memory is bounded by
``MAX_ENTITIES`` x criteria.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from app.mosaic import (
    _STYLE,
    _WHY_STYLE,
    _cell,
    _counts,
    _e,
    _hidden_mark,
    _ratio,
    _release_mark,
    _state,
    _Why,
    _why,
)
from core.capability_map import VIEWPORT
from core.scope_pack import ScopePack
from core.unit_rows import WITHHELD_WORDS

MIN_ENTITIES = 2
MAX_ENTITIES = 4

_NOT_ASSESSED = '<td class="cell empty">not assessed</td>'


class CompareError(ValueError):
    """The entity selection is invalid or names an entity absent from the scores input."""


def _check_selection(entities: Sequence[str]) -> None:
    seen: set[str] = set()
    for entity in entities:
        if entity in seen:
            raise CompareError(f"repeated entity id: {entity}")
        seen.add(entity)
    if not MIN_ENTITIES <= len(entities) <= MAX_ENTITIES:
        raise CompareError(
            f"compare needs {MIN_ENTITIES} to {MAX_ENTITIES} entities, got {len(entities)}"
        )


def render_compare(
    pack: ScopePack,
    entities: Sequence[str],
    scores_lines: Iterable[Mapping[str, Any]],
    export_lines: Iterable[Mapping[str, Any]],
    release: Mapping[str, str] | None = None,
    hidden: Collection[str] = (),
    only_differences: bool = False,
    reason_ids: Collection[str] = (),
) -> str:
    """Return the comparison page as one HTML string; production caller is ``landscape compare``.

    ``release`` and ``hidden`` act as in :func:`app.mosaic.render_mosaic`. A criterion row has
    ``data-differs="true"`` when its statuses are not all equal, a missing export line counting as
    its own value; ``only_differences`` omits the other criterion rows. Raises
    :class:`CompareError` for a bad selection or an entity without a scores line.
    ``reason_ids`` are the declared unit rows (UNIT-701) and the entities that lost evidence to the
    document rule (PDF-705): their cells are those of the mosaic, with the reason, and a withheld
    topic score says so.
    """
    _check_selection(entities)
    topic_scores: dict[str, dict[str, Mapping[str, Any]]] = {}
    reason_lines: dict[str, Mapping[str, Any]] = {}
    for line in scores_lines:
        entity = str(line.get("entity_id"))
        if entity in entities:
            topic_scores[entity] = {str(t.get("topic_id")): t for t in line.get("topics") or []}
            if entity in reason_ids:
                reason_lines[entity] = line
    missing = [e for e in entities if e not in topic_scores]
    if missing:
        raise CompareError(f"entity id not in scores file: {', '.join(missing)}")
    wanted = {c.id for t in pack.rubric.topics for c in t.criteria if c.id not in hidden}
    cells: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in export_lines:
        key = (str(row.get("entity_id")), str(row.get("criterion_id")))
        if key[0] in entities and key[1] in wanted:
            cells[key] = row

    scale = {s.id: (s.label, s.color) for s in pack.rubric.status_scale}
    out = [
        "<!DOCTYPE html>",
        f'<html><head><meta charset="utf-8">{VIEWPORT}',
        f"<title>Compare {_e(pack.scope.id)}</title>",
        f"<style>{_STYLE}{_WHY_STYLE if reason_lines else ''}</style></head><body>",
        f"<h1>{_e(pack.scope.id)} {_e(pack.scope.version)}</h1>",
        "<table><thead><tr><th>criterion</th>",
        *(f'<th data-entity="{_e(entity)}">{_e(entity)}</th>' for entity in entities),
        "</tr></thead><tbody>",
    ]
    for topic in pack.rubric.topics:
        attrs, mark = _hidden_mark(sum(1 for c in topic.criteria if c.id in hidden))
        out.append(
            f'<tr data-topic="{_e(topic.id)}">'
            f'<th class="topic">{_e(topic.label)} (score / coverage)</th>'
        )
        for entity in entities:
            ts = topic_scores[entity].get(topic.id, {})
            withheld = _counts(ts) if any(map(ts.get, WITHHELD_WORDS)) else ""
            out.append(
                f'<td class="topic"{attrs}>{_ratio(ts.get("score"))} / '
                f"{_ratio(ts.get('coverage'))}{withheld}{mark}</td>"
            )
        out.append("</tr>")
        for c in topic.criteria:
            if c.id in hidden:
                continue
            rows = [cells.get((entity, c.id)) for entity in entities]
            statuses = {None if row is None else str(row.get("status")) for row in rows}
            differs = len(statuses) > 1
            if only_differences and not differs:
                continue
            release_attr, release_text = _release_mark(release, c.id)
            out.append(
                f'<tr data-differs="{"true" if differs else "false"}">'
                f'<th data-criterion="{_e(c.id)}"{release_attr}>{_e(c.id)}{release_text}'
                f'<div class="pop">{_e(c.question)}</div></th>'
            )
            for entity, cell in zip(entities, rows, strict=True):
                if entity in reason_lines:
                    why = _why(reason_lines[entity], topic, c, cell)
                    out.append(_cell(cell, scale, why, _state(why, cell)))
                elif cell is None:
                    out.append(_NOT_ASSESSED)
                else:  # ASSESS-724: an export may carry a reservation of its own
                    doubt = cell.get("unit_reason")
                    out.append(_cell(cell, scale, _Why("assessed", doubt) if doubt else None))
            out.append("</tr>")
    out.append("</tbody></table></body></html>\n")
    return "\n".join(out)
