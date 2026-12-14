"""Static market page (FE-11): provider counts, capability coverage and gaps per segment x layer.

Inputs are ``landscape scores-export`` lines (segments, layers, countries) and ``landscape
offerings-export`` lines (inventories). A provider is a scores line with a segment; a capability is
a rubric ``offerings`` entry, covered by a ``self_delivered`` item in the current inventory. Every
coverage figure is over inventoried providers; none inventoried is "no data", never a gap.

Both inputs are streamed. Memory holds, per scored entity, its id and its segment, layer, country
and declared-offering ids, plus the set of entity ids in the offerings file; no item or quote is
kept. The page grows with the pack and the number of countries, not with entities. All text is
HTML-escaped.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from app.matrix import _inventory
from app.mosaic import _STYLE, _e
from core.capability_map import VIEWPORT
from core.scope_pack import ScopePack

_COVERS: Final = "self_delivered"
_COUNTRY: Final = re.compile(r"[A-Z]{2}")
_ALL_SEGMENTS: Final = "all segments"
_NO_DATA: Final = '<td class="cell hatched">no data</td>'

# Table columns: ("layer", id), or one of these for providers without a layer and for everyone.
_Column = tuple[str, str]
_OUTSIDE: Final[_Column] = ("outside", "")
_NO_PRESENCE: Final[_Column] = ("none", "")
_ALL: Final[_Column] = ("all", "")


@dataclass(slots=True)
class _Provider:
    """What the page needs of one provider."""

    segments: frozenset[str]
    layers: frozenset[str]
    countries: frozenset[str]
    inventoried: bool = False
    covered: frozenset[str] = frozenset()
    otherwise: frozenset[str] = frozenset()  # listed, but under other relations only

    def columns(self) -> list[_Column]:
        if self.layers:
            return [*(("layer", la) for la in self.layers), _ALL]
        return [_OUTSIDE if self.countries else _NO_PRESENCE, _ALL]


@dataclass(slots=True)
class _Tally:
    """Counts over one group of providers; ``covered``/``otherwise`` are per offering id."""

    providers: int = 0
    inventoried: int = 0
    covered: Counter[str] = field(default_factory=Counter)
    otherwise: Counter[str] = field(default_factory=Counter)

    def add(self, provider: _Provider) -> None:
        self.providers += 1
        self.inventoried += provider.inventoried
        self.covered.update(provider.covered)
        self.otherwise.update(provider.otherwise)


def _entity_id(line: Mapping[str, Any], source: str, seen: Collection[int]) -> int:
    """Return the line's entity id; ``ValueError`` if absent, not an integer or already seen."""
    value = line.get("entity_id")
    if type(value) is not int:
        raise ValueError(f"{source} line without an integer 'entity_id'")
    if value in seen:
        raise ValueError(f"duplicate entity id in {source}: {value}")
    return value


def _strings(line: Mapping[str, Any], key: str) -> frozenset[str]:
    value = line.get(key)
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"scores entity {line['entity_id']}: {key!r} is not a list of strings")
    return frozenset(value)


def _provider(pack: ScopePack, line: Mapping[str, Any]) -> _Provider:
    """Return the checked segments, layers and countries of one scores line."""
    found = _Provider(
        _strings(line, "segments"), _strings(line, "layers"), _strings(line, "countries")
    )
    where = f"scores entity {line['entity_id']}"
    for what, ids, known in (
        ("segment", found.segments, {s.id for s in pack.scope.segments}),
        ("layer", found.layers, {la.id for la in pack.scope.layers}),
    ):
        if unknown := sorted(ids - known):
            raise ValueError(f"{where}: unknown {what} id {unknown[0]!r}")
    for country in sorted(found.countries):
        if not _COUNTRY.fullmatch(country):
            raise ValueError(f"{where}: not a country code: {country!r}")
    if found.layers and not found.countries:
        raise ValueError(f"{where}: layers but no countries")
    return found


def _relations(line: Mapping[str, Any]) -> list[tuple[str, str]] | None:
    """Return the line's ``(offering id, relation)`` pairs, ``None`` without an inventory."""
    where = f"offerings entity {line['entity_id']}"
    try:
        items = _inventory(line)
    except ValueError as exc:
        raise ValueError(f"{where}: {exc}") from None
    if items is None:
        return None
    if type(line["brief_id"]) is not int:
        raise ValueError(f"{where}: 'brief_id' is not an integer or null")
    if not all(isinstance(item.get("offering_id"), str) for item in items):
        raise ValueError(f"{where}: item without a string 'offering_id'")
    return [(item["offering_id"], item["relation"]) for item in items]


def _table(corner: str, heads: Iterable[str], rows: Iterable[tuple[str, Iterable[str]]]) -> str:
    """Return a table; ``heads`` and row names are escaped here, cells are ready ``<td>`` HTML."""
    head = "".join(f"<th>{_e(h)}</th>" for h in (corner, *heads))
    body = "\n".join(f"<tr><th>{_e(name)}</th>{''.join(cells)}</tr>" for name, cells in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>\n{body}\n</tbody></table>"


def _share_cell(tally: _Tally, offering_id: str) -> str:
    """Return a ``covering / inventoried`` cell shaded by share, or "no data"."""
    if not tally.inventoried:
        return _NO_DATA
    covering = tally.covered[offering_id]
    shade = 0.7 * covering / tally.inventoried
    return (
        f'<td class="cell" style="background:rgba(60,160,90,{shade:.2f})">'
        f"{covering} / {tally.inventoried}</td>"
    )


def _gap_cell(pack: ScopePack, tally: _Tally) -> str:
    """Return the capabilities no inventoried provider covers, "none", or "no data"."""
    gaps = [o for o in pack.rubric.offerings if not tally.covered[o.id]]
    if not tally.inventoried:
        text = "<p>no data</p>"
    elif not gaps:
        text = "<p>none</p>"
    else:
        items = (f"<li>{_e(o.label)} (other relation: {tally.otherwise[o.id]})</li>" for o in gaps)
        text = f"<ul>{''.join(items)}</ul>"
    missing = tally.providers - tally.inventoried
    return f'<td class="cell">{text}<p>not inventoried: {missing} of {tally.providers}</p></td>'


def _section(name: str, title: str, *parts: str) -> str:
    return "\n".join([f'<section id="{name}">', f"<h2>{title}</h2>", *parts, "</section>"])


def render_market(
    pack: ScopePack,
    scores: Iterable[Mapping[str, Any]],
    offerings: Iterable[Mapping[str, Any]],
) -> str:
    """Return the market page as one HTML string; production caller is ``landscape market``.

    ``scores`` is read to its end before ``offerings``. The page does not depend on line order.
    Raises ``ValueError`` naming the problem for a malformed line.
    """
    entities: dict[int, _Provider] = {}
    for line in scores:
        entity = _entity_id(line, "scores", entities)
        entities[entity] = _provider(pack, line)

    declared = {o.id for o in pack.rubric.offerings}
    seen: set[int] = set()
    left_out = 0
    for line in offerings:
        entity = _entity_id(line, "offerings", seen)
        seen.add(entity)
        pairs = _relations(line)
        provider = entities.get(entity)
        if pairs is None or provider is None or not provider.segments:
            continue
        left_out += sum(1 for offering_id, _ in pairs if offering_id not in declared)
        listed = {offering_id for offering_id, _ in pairs if offering_id in declared}
        provider.inventoried = True
        provider.covered = frozenset(o for o, relation in pairs if relation == _COVERS) & declared
        provider.otherwise = frozenset(listed - provider.covered)

    providers = [p for p in entities.values() if p.segments]
    groups: defaultdict[tuple[str | None, _Column], _Tally] = defaultdict(_Tally)
    by_country: defaultdict[str, _Tally] = defaultdict(_Tally)
    for provider in providers:
        for column in provider.columns():
            for segment in (None, *provider.segments):
                groups[segment, column].add(provider)
        for country in provider.countries:
            by_country[country].add(provider)

    columns: list[tuple[_Column, str]] = [
        (("layer", la.id), la.label or la.id) for la in pack.scope.layers
    ]
    if (None, _OUTSIDE) in groups:
        columns.append((_OUTSIDE, "present outside every layer"))
    columns += [(_NO_PRESENCE, "no known presence"), (_ALL, "all")]
    heads = [head for _, head in columns]
    segments: list[tuple[str | None, str]] = [(s.id, s.label) for s in pack.scope.segments]
    total: tuple[str | None, str] = (None, _ALL_SEGMENTS)

    def tallies(segment: str | None) -> list[_Tally]:
        return [groups[segment, column] for column, _ in columns]

    def coverage(groups_: Sequence[_Tally]) -> list[tuple[str, list[str]]]:
        return [(o.label, [_share_cell(t, o.id) for t in groups_]) for o in pack.rubric.offerings]

    figures = [
        ("lines", "Lines read from the scores file (screened entities)", len(entities)),
        ("providers", "Providers: lines with at least one segment", len(providers)),
        (
            "without-segment",
            "Screened entities without a segment; they enter no statistic",
            len(entities) - len(providers),
        ),
        (
            "with-presence",
            "Providers with known presence in at least one country",
            sum(1 for p in providers if p.countries),
        ),
        (
            "inventoried",
            "Inventoried providers: the offerings file has a current inventory",
            sum(p.inventoried for p in providers),
        ),
        (
            "left-out-items",
            "Offering items of providers left out because the pack does not declare their"
            " offering, including items the engine could not map to one",
            left_out,
        ),
        (
            "scores-only",
            "Entities in the scores file but not in the offerings file; counted as not inventoried",
            len(entities.keys() - seen),
        ),
        (
            "offerings-only",
            "Entities in the offerings file but not in the scores file; ignored",
            len(seen - entities.keys()),
        ),
    ]
    countries = sorted(by_country)
    not_exhaustive = "".join(
        f'<li data-layer="{_e(la.id)}">{_e(la.label or la.id)}: {_e(la.discovery_target)}</li>'
        for la in pack.scope.layers
        if la.discovery_target != "exhaustive"
    )
    title = f"{_e(pack.scope.id)} {_e(pack.scope.version)}: market"
    parts = [
        "<!DOCTYPE html>",
        f'<html><head><meta charset="utf-8">{VIEWPORT}',
        f"<title>{title}</title>",
        f"<style>{_STYLE}</style></head><body>",
        f"<h1>{title}</h1>",
        _section(
            "population",
            "Population",
            "<table><tbody>",
            *(
                f'<tr><th>{text}</th><td data-figure="{name}">{value}</td></tr>'
                for name, text, value in figures
            ),
            "</tbody></table>",
        ),
        _section(
            "providers",
            "Providers per segment and layer",
            "<p>A provider is in a layer when it has a known presence of any type in one of the"
            " layer's countries. Layers nest and a provider may have several segments, so rows and"
            f' columns do not add up to the total. The "{_ALL_SEGMENTS}" row and the "all" column'
            " count distinct providers.</p>",
            _table(
                "segment",
                heads,
                (
                    (label, [f"<td>{t.providers}</td>" for t in tallies(segment)])
                    for segment, label in (*segments, total)
                ),
            ),
        ),
        _section(
            "coverage",
            "Capability coverage per layer",
            "<p>A capability is an offering the scope pack declares. A provider covers it when its"
            f" current inventory has an item for it with relation {_COVERS}. Each cell is covering"
            " / inventoried providers; providers without an inventory are in neither number. no"
            " data: no provider in the cell is inventoried.</p>",
            *(
                f"<h3>{_e(label)}</h3>\n" + _table("capability", heads, coverage(tallies(segment)))
                for segment, label in (total, *segments)
            ),
        ),
        _section(
            "countries",
            "Capability coverage per country",
            "<p>Each cell is covering / inventoried providers present in the country, shaded by"
            " share. A provider present in several countries counts in each; one without known"
            " presence counts in none. no data: no provider present there is inventoried.</p>",
            _table("capability", countries, coverage([by_country[c] for c in countries]))
            if countries
            else "<p>No provider has a known country.</p>",
        ),
        _section(
            "gaps",
            "Gaps per segment and layer",
            "<p>A listed capability is a gap: no inventoried provider is recorded as delivering it."
            " This does not prove that nobody offers it. Each cell also gives the providers not"
            " inventoried, whose capabilities are unknown, and per gap the providers that list the"
            " capability under another relation. none: every capability is covered at least once."
            " no data: no provider in the cell is inventoried, which is not a gap.</p>",
            _table(
                "segment",
                heads,
                (
                    (label, [_gap_cell(pack, t) for t in tallies(segment)])
                    for segment, label in (*segments, total)
                ),
            ),
        ),
        _section(
            "not-computed",
            "Not computed",
            "<ul><li>Certification share: a scope pack does not declare which criterion or"
            " attribute is a certification.</li>",
            "<li>Group concentration: no pipeline stage fills an entity's group (group_id), so"
            " providers under common ownership are not known.</li></ul>",
        ),
        _section(
            "limits",
            "Limits",
            "<ul><li>Segments and inventories are automated judgments.</li>",
            "<li>Silence is not absence: a capability missing from an inventory was not found in"
            " the text read, which does not show that the provider lacks it.</li>",
            "<li>Presence may rest on literal place names in crawled text.</li>",
            "<li>A layer whose discovery target is not exhaustive gives a count of found"
            " providers, not of the market."
            + (f" Such layers: <ul>{not_exhaustive}</ul>" if not_exhaustive else "")
            + "</li></ul>",
        ),
        "</body></html>\n",
    ]
    return "\n".join(parts)
