"""Static capability matrix page (FE-09): entities x pack-declared offerings as one HTML file.

A capability is a rubric ``offerings`` entry; a cell is the relation in the entity's current
offering inventory (``landscape offerings-export`` lines). Each cell shows the relation as text on
a fixed colour and opens (``<details>``, no JavaScript) to its items with evidence. An offering
missing from an inventory is "not listed", an entity without a brief is "not inventoried"; neither
is a statement that the entity lacks the offering. Input lines are streamed; only the page text
grows with entities. All input text is HTML-escaped.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

from app.mosaic import _STYLE, _e, _link
from core.brief_store import RELATIONS
from core.capability_map import VIEWPORT
from core.scope_pack import ScopePack

RELATION_COLORS: Final[Mapping[str, str]] = {
    "self_delivered": "#8fd19e",
    "subcontracted": "#b8dff0",
    "resold": "#c9c3ee",
    "brokered": "#f0c8e4",
    "mentioned_only": "#f7e6a1",
    "planned_or_past": "#f5c29b",
    "unclear": "#d5d5d5",
}
"""Cell background per :data:`core.scope_pack.Relation` value, in ``RELATIONS`` order."""

_COUNTED: Final = "self_delivered"
_RATE: Final = '<br><span data-disclosure="{rate}">listed {rate}</span>'
"""Per-column disclosure rate in the header (CE-01): listed cells / inventoried entities."""
_NOT_LISTED = '<td class="cell empty" data-state="not-listed">not listed</td>'
_NOT_INVENTORIED = (
    '<td class="cell hatched" data-state="not-inventoried"><span>not inventoried</span></td>'
)


def _objects(row: Mapping[str, Any], key: str) -> Sequence[Mapping[str, Any]]:
    """Return ``row[key]`` checked to be a list of JSON objects."""
    value = row.get(key)
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise ValueError(f"{key!r} is not a list of objects")
    return value


def _inventory(line: Mapping[str, Any]) -> Sequence[Mapping[str, Any]] | None:
    """Return the line's offering items, ``None`` without a brief; ``ValueError`` if malformed."""
    for key in ("entity_id", "brief_id", "offerings"):
        if key not in line:
            raise ValueError(f"offerings line without {key!r}")
    items = _objects(line, "offerings")
    for item in items:
        if item.get("relation") not in RELATIONS:
            raise ValueError(f"unknown relation: {item.get('relation')!r}")
    if line["brief_id"] is None:
        if items:
            raise ValueError("offerings line has items but no brief")
        return None
    return items


def _item(item: Mapping[str, Any]) -> str:
    evidence = "".join(
        f"<li><q>{_e(ev.get('quote'))}</q><br>{_link(ev.get('url'))}"
        f" <span>fetched {_e(ev.get('fetched_at') or 'unknown')}</span></li>"
        for ev in _objects(item, "evidence")
    )
    verifier = "verifier ran" if item.get("verified") is True else "verifier not run"
    return (
        f'<div class="item"><p>{_e(item.get("label"))}</p>'
        f"<p>relation: {_e(item['relation'])}</p>"
        f"<p>confidence: {_e(item.get('confidence'))}</p><p>{verifier}</p>"
        f"{f'<ul>{evidence}</ul>' if evidence else '<p>no evidence</p>'}</div>"
    )


def _relation_cell(relation: str, items: Sequence[Mapping[str, Any]]) -> str:
    more = f" ({len(items)} items)" if len(items) > 1 else ""
    return (
        f'<td class="cell" style="background:{RELATION_COLORS[relation]}"'
        f' data-relation="{relation}"><details><summary>{relation}{more}</summary>'
        f'<div class="pop">{"".join(_item(i) for i in items)}</div></details></td>'
    )


def render_matrix(pack: ScopePack, lines: Iterable[Mapping[str, Any]]) -> str:
    """Return the matrix page as one HTML string; production caller is ``landscape matrix``.

    Rows follow ``lines``, columns the pack's offerings. With several items for one offering the
    cell takes the relation that comes first in ``RELATIONS`` and lists every item. Items whose
    offering the pack does not declare are counted on the page, not drawn. Raises ``ValueError``
    for a malformed line.
    """
    offerings = pack.rubric.offerings
    counts = dict.fromkeys((o.id for o in offerings), 0)
    inventoried = left_out = 0
    legend = "".join(
        f'<li><span style="background:{color}">{relation}</span></li>'
        for relation, color in RELATION_COLORS.items()
    )
    out = [
        "<!DOCTYPE html>",
        f'<html><head><meta charset="utf-8">{VIEWPORT}',
        f"<title>Capability matrix {_e(pack.scope.id)}</title>",
        f"<style>{_STYLE}</style></head><body>",
        f"<h1>{_e(pack.scope.id)} {_e(pack.scope.version)}: capability matrix</h1>",
        f'<ul class="legend">{legend}</ul>',
        "<p>not listed: the offering is not in the entity's current inventory, which is not"
        " evidence that the entity lacks it. not inventoried: the entity has no inventory yet.</p>",
        "<table><thead><tr><th>entity</th>",
    ]
    listed = dict.fromkeys(counts, 0)
    rate_at: dict[str, int] = {}
    for o in offerings:
        out.append(f'<th data-offering="{_e(o.id)}" title="{_e(o.definition)}">{_e(o.label)}')
        rate_at[o.id] = len(out)
        out.extend(("", "</th>"))
    out.append("</tr></thead><tbody>")
    for line in lines:
        items = _inventory(line)
        entity = _e(line["entity_id"])
        out.append(f'<tr data-entity="{entity}"><th>{entity}</th>')
        if items is None:
            out.extend(_NOT_INVENTORIED for _ in offerings)
            out.append("</tr>")
            continue
        inventoried += 1
        by_offering: dict[str, list[Mapping[str, Any]]] = {}
        for item in items:
            offering_id = str(item.get("offering_id"))
            if offering_id in counts:
                by_offering.setdefault(offering_id, []).append(item)
            else:
                left_out += 1
        for o in offerings:
            found = by_offering.get(o.id)
            if not found:
                out.append(_NOT_LISTED)
                continue
            relation = min((str(i["relation"]) for i in found), key=RELATIONS.index)
            counts[o.id] += relation == _COUNTED
            listed[o.id] += 1
            out.append(_relation_cell(relation, found))
        out.append("</tr>")
    out.append(f'<tr class="summary"><th>{_COUNTED} / inventoried</th>')
    out.extend(
        f'<td class="topic" data-summary="{_e(o.id)}">{counts[o.id]} / {inventoried}</td>'
        for o in offerings
    )
    out.append("</tr></tbody></table>")
    for offering_id, at in rate_at.items():
        rate = f"{listed[offering_id] / inventoried:.2f}" if inventoried else "-"
        out[at] = _RATE.format(rate=rate)
    out.append(
        f'<p data-left-out="{left_out}">Inventory items left out because the pack does not'
        f" declare their offering: {left_out}</p>"
    )
    out.append("</body></html>\n")
    return "\n".join(out)
