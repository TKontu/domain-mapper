"""STYLE-597: one coherent served review site around the capability map.

Pure HTML builders (static HTML, inline CSS/JS, no external resources):

* :func:`topbar` / :func:`wrap`: product title, tabs (Capability map, Mosaic, Matrix, Compare,
  Method), search (provider, service, topic) and a light/dark toggle. :func:`wrap` injects the
  shell into an already rendered page (mosaic, entity pages, matrix) between markers, so it is
  idempotent and keeps every existing feature of the page (origin blocks, flag forms, filters);
* :func:`render_cards`: the overview, one table with a row per provider and a column of small
  boxes per topic, the topics under their group; a legend with counts and the group headings, both
  clickable to highlight; filter, sort and group-by controls;
* an evidence drill-down drawer shared by cards, matrix and compare: value and status, verbatim
  quotes with the claim highlighted (for services and sectors also the number of statements),
  source URL, snapshot date and tier, rule or model and version, judge verdict,
  run id and, for criterion-backed cells, the flag form;
* :func:`render_compare` and :func:`render_method` built from the same data, and
  :func:`capabilities_section`, the per-provider evidence list inserted into entity pages.

The colour of a cell says what it rests on (:data:`KIND_WORDS`, M1-LAYOUT-731). It is derived from
the sources of the cell, never from a model score.

Production caller: ``landscape capability-map`` (``app/cli.py``).
"""

from __future__ import annotations

import html
import json
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Final

from core.capability_map import (
    CONDITIONS_DETAIL,
    FILTERS,
    GROUP_LABELS,
    GROUPS,
    MAX_QUOTES,
    NARROW_TABLE_CSS,
    NOT_DISCLOSED,
    NOT_OFFERED,
    OPERATOR,
    OPERATOR_DETAIL,
    OTHER_FAMILY,
    PARENT_GROUP_NOTE,
    PROFILE_MARKER,
    SCOPE_GROUP,
    SITE_COLUMN_KEYS,
    SOME_PROVEN,
    UNCLEAR,
    VIEWPORT,
    Cell,
    Column,
    Provider,
    cell_kind,
    cell_kinds,
    fill_counts,
    has_conditions,
    has_operator,
    has_parent_group,
    is_parent_group,
    not_disclosed_count,
    operator_note,
    provider_facets,
    register_hosts,
    safe_url,
    some_proven_count,
    square_state,
)
from core.scope_lines import LinkCheck

_HERE: Final = Path(__file__).parent
PRODUCT: Final = "Provider landscape"
TABS: Final = (
    ("capability-map", "Capability map"),
    ("mosaic", "Mosaic"),
    ("capability-matrix", "Matrix"),
    ("compare", "Compare"),
    ("method", "Method"),
)
CARDS_ID: Final = "capability-map"
MATRIX_ID: Final = "capability-matrix"
COMPARE_ID: Final = "compare"
METHOD_ID: Final = "method"
SITE_MARK: Final = "<!-- review-site -->"
CAPS_MARKER: Final = "<!-- capability-evidence -->"
OFF_MAP_MARKER: Final = "<!-- off-map-evidence -->"
_VIEWPORT_RE: Final = re.compile(r"<meta\s+name=[\"']?viewport\b", re.I)
FLAG_ACTION: Final = "/api/flag"

# M1-LAYOUT-731: what a cell rests on (core.capability_map.cell_kind), in the order of a legend
KIND_WORDS: Final[Mapping[str, str]] = {
    "own": "From the provider's own site",
    "other": "From another site",
    "register": "From a register",
    "value": "Source not known",
    "not_listed": "Checked, not listed",
    "not_disclosed": "Not disclosed",
    UNCLEAR: "Mentioned, unclear",
    "blank": "Blank",
}
OPERATOR_KINDS: Final[Mapping[str, str]] = {
    OPERATOR: "Operator statement",
    NOT_OFFERED: "Not offered (operator)",
}
CONDITION_KINDS: Final[Mapping[str, str]] = {SOME_PROVEN: "Held back: some conditions proven"}
_ALWAYS: Final = frozenset(KIND_WORDS) - {
    "other",
    "value",
    UNCLEAR,
}  # the rest only when a cell has it
_FILLED: Final = frozenset({"offers", "inferred"})

_UNNAMED: Final = {
    "services": ("Services", "Other services"),
    "sectors": ("Sectors served", "Other sectors"),
}
_UNVERIFIED_LLM_NOTE: Final = "Read by an LLM; not through the answer check"


def _unverified_llm_note(cell: Cell) -> str:
    """Notice text for an unverified LLM-read cell, else empty string."""
    if not cell.detail.get("unverified_llm"):
        return ""
    note = cell.detail.get("note")
    if isinstance(note, str) and note.strip():
        return note.strip()
    return _UNVERIFIED_LLM_NOTE


Href = Callable[[str], str]


def served_href(page_id: str) -> str:
    """Sibling link of a page served as ``/p/<id>``."""
    return page_id


def _link(url: object) -> str:
    """A link for an http(s) URL; any other scheme renders as plain escaped text."""
    text = _e(url)
    return f'<a href="{text}">{text}</a>' if safe_url(url) else text


def _e(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


# --- style and behaviour ----------------------------------------------------------------------

_PART_RE: Final = re.compile(r"/\*(op|cp)\[\*/(.*?)/\*\]\1\*/(\n?)", re.S)


def _asset(name: str, parts: Collection[str]) -> str:
    """A shared file with only the optional ``parts`` of it, each marked ``/*op[*/../*]op*/``:
    ``op`` for operator statements, ``cp`` for the conditions of a rule (PARTLY-781)."""
    text = (_HERE / name).read_text(encoding="utf-8")
    text = text.replace("__KIND_WORDS__", json.dumps(KIND_WORDS))
    text = text.replace("__OPERATOR_KINDS__", json.dumps(OPERATOR_KINDS))
    text = text.replace("__CONDITION_KINDS__", json.dumps(CONDITION_KINDS))
    return _PART_RE.sub(lambda m: m[2] + m[3] if m[1] in parts else "", text)


_ASSETS: Final[Mapping[tuple[str, ...], tuple[str, str]]] = {
    parts: (_asset("review_site.css", parts), _asset("review_site.js", parts))
    for parts in ((), ("op",), ("cp",), ("op", "cp"))
}
CSS, JS = _ASSETS[()]
OPERATOR_CSS, OPERATOR_JS = _ASSETS[("op",)]


# --- shell ------------------------------------------------------------------------------------


def topbar(active: str, *, title: str = PRODUCT, href: Href = served_href) -> str:
    """The sticky top bar: title, tabs, search and theme toggle.

    A tab whose ``href`` is empty is left out: the site has no such page (MAPNAV-779).
    """
    tabs = "".join(
        f'<a class="tab{" on" if pid == active else ""}" href="{_e(target)}">{_e(label)}</a>'
        for pid, label in TABS
        if (target := href(pid))
    )
    return (
        f'<header class="site-bar"><span class="brand">{_e(title)}</span><nav>{tabs}</nav>'
        '<span class="grow"></span>'
        f'<input id="rs-q" type="search" data-home="{_e(href(CARDS_ID))}"'
        ' placeholder="Search provider, service or topic" aria-label="search">'
        '<button type="button" onclick="rsTheme()" title="light / dark" aria-label="toggle theme">'
        "\u25d0</button></header>"
    )


def wrap(
    page_html: str,
    active: str,
    *,
    title: str = PRODUCT,
    href: Href = served_href,
    operator: bool = False,
    conditions: bool = False,
    banner: str = "",
) -> str:
    """``page_html`` with the site style, top bar and script injected (earlier copies replaced).

    ``operator``: the page shows operator statements, so it gets the parts for them too;
    ``conditions``: the same for proven conditions.
    """
    css, js = _ASSETS[(*["op"] * operator, *["cp"] * conditions)]
    text = re.sub(re.escape(SITE_MARK) + ".*?" + re.escape(SITE_MARK), "", page_html, flags=re.S)
    viewport = "" if _VIEWPORT_RE.search(text) else VIEWPORT  # a page rendered before it had one
    style = f"{SITE_MARK}{viewport}<style>{css}{NARROW_TABLE_CSS}</style>{SITE_MARK}"
    bar = f"{SITE_MARK}{topbar(active, title=title, href=href)}{SITE_MARK}"
    script = f"{SITE_MARK}<script>{js}</script>{SITE_MARK}"
    if "class='site-main'" not in text:  # legacy pages (mosaic, entity): one padded column
        text = re.sub(r"(<body[^>]*>)", r"\1<main class='site-main'>", text, count=1)
        text = text.replace("</body>", "</main></body>", 1)
    if banner:
        notice = f'{SITE_MARK}<div class="banner" role="note">{_e(banner)}</div>{SITE_MARK}'
        text = text.replace("<main class='site-main'>", "<main class='site-main'>" + notice, 1)
    text = text.replace("</head>", style + "</head>", 1) if "</head>" in text else style + text
    m = re.search(r"<body[^>]*>", text)
    text = text[: m.end()] + bar + text[m.end() :] if m else bar + text
    idx = text.rfind("</body>")
    return text[:idx] + script + text[idx:] if idx >= 0 else text + script


def _page(
    title: str,
    body: str,
    active: str,
    *,
    href: Href,
    product: str,
    operator: bool = False,
    conditions: bool = False,
    banner: str = "",
) -> str:
    doc = (
        f"<!doctype html><html><head><meta charset='utf-8'>{VIEWPORT}"
        f"<title>{_e(title)}</title></head>"
        f"<body><main class='site-main'>{body}</main></body></html>"
    )
    return wrap(
        doc,
        active,
        title=product,
        href=href,
        operator=operator,
        conditions=conditions,
        banner=banner,
    )


# --- data -------------------------------------------------------------------------------------


def row_label(column: Column) -> str:
    """Topic family of a column: its family for services/sectors, else its group label."""
    if column.group in ("services", "sectors"):
        fam = column.family or OTHER_FAMILY
        return fam if column.group == "services" else f"{fam} (sectors)"
    return GROUP_LABELS.get(column.group) or column.family or column.group


def ordered_rows(columns: Sequence[Column]) -> list[tuple[str, list[int]]]:
    """``(topic family, column indexes)`` in group order, families in first-appearance order."""
    extra = dict.fromkeys(c.group for c in columns if c.group not in GROUPS)
    rows: dict[str, list[int]] = {}
    for g in (*GROUPS, *extra):
        for i, c in enumerate(columns):
            if c.group == g:
                rows.setdefault(row_label(c), []).append(i)
    return list(rows.items())


def topic_groups(columns: Sequence[Column]) -> list[tuple[str, str, list[int]]]:
    """``(row id, heading, column indexes)`` of :func:`ordered_rows`, with headings that say what
    the columns are: the family "Other" alone is no heading for services or sectors."""
    rows = ordered_rows(columns)
    families = Counter(columns[idxs[0]].group for _label, idxs in rows)
    out = []
    for n, (label, idxs) in enumerate(rows):
        first = columns[idxs[0]]
        if first.group in _UNNAMED and (first.family or OTHER_FAMILY) == OTHER_FAMILY:
            label = _UNNAMED[first.group][families[first.group] > 1]
        out.append((f"r{n}", label, idxs))
    return out


def _json_script(obj: object) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
    raw = raw.replace("</", "<\\/").replace("<!--", "\\u003c!--")
    return f'<script type="application/json" id="cap-data">{raw}</script>'


def site_data(
    columns: Sequence[Column], providers: Sequence[Provider], *, flag_action: str = FLAG_ACTION
) -> dict[str, object]:
    """The JSON the drill-down, compare and tooltip read: columns, providers and cells."""
    groups = topic_groups(columns)
    row_of = {i: (rid, label) for rid, label, idxs in groups for i in idxs}
    facets = provider_facets(columns)
    kinds = cell_kinds(columns, providers)
    cells: dict[str, object] = {}
    for i, c in enumerate(columns):
        for p in providers:
            cell = c.cells.get(p.entity_id)
            if cell is None:
                continue
            detail = dict(cell.detail)
            if unverified := _unverified_llm_note(cell):
                detail["unverified_llm"] = True
                detail["note"] = unverified
            cells[f"{p.entity_id}:{i}"] = {
                "s": square_state(cell),
                "c": kinds[p.entity_id, i],
                "v": cell.text,
                "t": cell.title,
                "h": safe_url(cell.href),
                "d": detail,
                **({"n": note} if (note := operator_note(cell)) else {}),
                **({"pg": True} if is_parent_group(cell) else {}),
            }
    return {
        "flag": flag_action,
        "cols": [
            {
                "key": c.key,
                "label": c.label,
                "group": c.group,
                "row": row_of[i][0],
                "row_label": row_of[i][1],
            }
            for i, c in enumerate(columns)
        ],  # fmt: skip
        "providers": [
            {
                "id": p.entity_id,
                "name": p.name,
                "page": p.page,
                "country": sorted(facets["country"].get(p.entity_id, set())),
            }
            for p in providers
        ],
        "cells": cells,
        "order": [i for _rid, _label, idxs in groups for i in idxs],
    }


def _attr(values: Iterable[str]) -> str:
    return _e(json.dumps(sorted(set(values)), ensure_ascii=False, separators=(",", ":")))


def _search_text(
    columns: Sequence[Column], p: Provider, labels: Mapping[int, str] | None = None
) -> str:
    if labels is None:
        labels = {i: label for _rid, label, idxs in topic_groups(columns) for i in idxs}
    words = [p.name]
    for i, c in enumerate(columns):
        cell = c.cells.get(p.entity_id)
        if cell is not None and cell.state not in (NOT_DISCLOSED, NOT_OFFERED, SOME_PROVEN):
            words += [c.label, labels[i]]
    return " ".join(dict.fromkeys(words))


def _filter_select(columns: Sequence[Column], providers: Sequence[Provider]) -> str:
    facets = provider_facets(columns)
    opts = ['<option value="">All providers</option>']
    for name, label in (
        ("country", "Country"),
        ("accredited", "Accredited"),
        ("service", "Service"),
        ("sector", "Sector"),
    ):
        vals = sorted({v for vs in facets[name].values() for v in vs})
        if not vals:
            continue
        opts.append(f'<optgroup label="{label}">')
        opts += [f'<option value="{name}={_e(v)}">{_e(label)}: {_e(v)}</option>' for v in vals]
        opts.append("</optgroup>")
    return f'<label>Filter<select id="rs-filter">{"".join(opts)}</select></label>'


def _kind_words(counts: Mapping[str, int]) -> dict[str, str]:
    """The entries of a legend: the usual ones, and the others where a cell has them."""
    words = {**KIND_WORDS, **OPERATOR_KINDS, **CONDITION_KINDS}
    order = [k for k in words if k != "blank"] + ["blank"]
    return {k: words[k] for k in order if k in _ALWAYS or counts.get(k)}


def _legend(columns: Sequence[Column], providers: Sequence[Provider]) -> str:
    """What the colours mean, with the number of cells of the whole map; click to highlight."""
    counts = Counter(cell_kinds(columns, providers).values())
    items = "".join(
        f'<button data-kind="state" data-val="{k}" aria-pressed="false"'
        f' title="{_e(_KIND_MEANING[k])}"><span class="sq" data-c="{k}"></span>'
        f'{_e(word)} <span class="n">{counts.get(k, 0)}</span></button>'
        for k, word in _kind_words(counts).items()
    )
    mark = ""
    if has_operator(columns):
        mark += '<span class="key"><span class="sq"><i class="op"></i></span>operator statement'
        mark += " beside it</span>"
    if has_parent_group(columns):
        mark += (
            '<span class="key"><span class="sq"><i class="pg"></i></span>'
            "evidence from a parent group's pages</span>"
        )
    return (
        f'<div class="keys" role="group" aria-label="Legend"><span class="lead">'
        f"All {counts.total()} cells, click to highlight</span>"
        f'<div class="legend">{items}{mark}</div></div>'
    )


_CELL: Final = 16  # px, the pitch of the columns of the overview; the box in it is smaller
_GAP: Final = 10  # px after each group


def _gate_match(cell: Cell | None) -> bool:
    return cell is not None and (square_state(cell) in _FILLED or cell.state == OPERATOR)


def _topic_filter_select(col: Column) -> str:
    return (
        '<label>Topic filter<select id="rs-topic-filter" name="gate">'
        '<option value="">All providers</option>'
        f'<option value="1">Only: {_e(col.label)}</option></select></label>'
    )


def _overview_row(
    columns: Sequence[Column],
    groups: Sequence[tuple[str, str, list[int]]],
    labels: Mapping[int, str],
    facets: Mapping[str, Mapping[int, set[str]]],
    kinds: Mapping[tuple[int, int], str],
    p: Provider,
    first: bool,
    *,
    gate_col: Column | None = None,
) -> str:
    words = {**KIND_WORDS, **OPERATOR_KINDS, **CONDITION_KINDS}
    cells: list[str] = []
    filled = 0
    for rid, _label, idxs in groups:
        for i in idxs:
            cell, kind = columns[i].cells.get(p.entity_id), kinds[p.entity_id, i]
            filled += square_state(cell) in _FILLED
            said = cell is not None and OPERATOR_DETAIL in cell.detail
            noted = said and kind not in OPERATOR_KINDS
            pg = cell is not None and is_parent_group(cell)
            aria = words[kind]
            if noted:
                aria += ", with an operator statement"
            if pg:
                aria += ", evidence from a parent group's pages"
            marks = ('<i class="op"></i>' if said else "") + ('<i class="pg"></i>' if pg else "")
            cells.append(
                f'<td><button class="sq" data-k="{p.entity_id}:{i}" data-r="{rid}"'
                + (f' data-c="{kind}"' if kind != "blank" else "")
                + f' tabindex="{-1 if cells or not first else 0}" aria-label="{_e(aria)}">'
                + marks
                + "</button></td>"
            )
    yes = facets["accredited"].get(p.entity_id, set())
    by = {
        "country": ", ".join(sorted(facets["country"].get(p.entity_id, set()))) or "not stated",
        "accredited": "Listed in a register"
        if "yes" in yes
        else "Checked, not listed"
        if yes
        else "No register check",
    }
    data = " ".join(
        [f'data-{k}="{_attr(facets[k].get(p.entity_id, set()))}"' for k in FILTERS]
        + [f'data-by-{k}="{_e(v)}"' for k, v in by.items()]
    )
    gate = (
        f' data-gate="{"1" if _gate_match(gate_col.cells.get(p.entity_id)) else "0"}"'
        if gate_col is not None
        else ""
    )
    name = _e(p.name)
    if p.page:
        name = f'<a href="{_e(p.page)}">{name}</a>'
    return (
        f'<tr class="prov" data-name="{_e(p.name.casefold())}" data-filled="{filled}"'
        f' data-search="{_e(_search_text(columns, p, labels))}"{gate} {data}>'
        f'<th scope="row" title="{_e(p.name)}"><div>{name}</div></th>{"".join(cells)}</tr>'
    )


def _overview_table(
    columns: Sequence[Column],
    providers: Sequence[Provider],
    *,
    gate_col: Column | None = None,
) -> str:
    """One row per provider, one narrow column per topic, the topics under their group."""
    groups = topic_groups(columns)
    facets = provider_facets(columns)
    kinds = cell_kinds(columns, providers)
    widths, heads, topics, total = [], [], [], 0
    for rid, label, idxs in groups:
        # the last column of a group holds the gap, and room for a heading longer than the group
        last = _CELL + max(_GAP, round(len(label) * 5.6) + _GAP - _CELL * len(idxs))
        widths.append(f'<col span="{len(idxs) - 1}">' if len(idxs) > 1 else "")
        widths.append(f'<col style="width:{last}px">')
        total += _CELL * (len(idxs) - 1) + last
        heads.append(
            f'<th scope="colgroup" colspan="{len(idxs)}"><button data-kind="topic"'
            f' data-val="{rid}" aria-pressed="false" title="{_e(label)}: {len(idxs)} columns,'
            f' click to highlight">{_e(label)}</button></th>'
        )
        topics += [
            f'<th scope="col" class="t" data-i="{i}" title="{_e(columns[i].label)}">'
            f"<span>{_e(columns[i].label)}</span></th>"
            for i in idxs
        ]
    labels = {i: label for _rid, label, idxs in groups for i in idxs}
    ordered = sorted(providers, key=lambda p: p.name.casefold())
    rows = "".join(
        _overview_row(columns, groups, labels, facets, kinds, p, n == 0, gate_col=gate_col)
        for n, p in enumerate(ordered)
    )
    return (
        f'<div class="ovwrap"><table class="ov" style="--tw:{total}px">'
        '<caption class="vh">Providers in rows, topics in columns. Arrow keys move between the'
        " cells, Enter opens the evidence.</caption>"
        f'<colgroup><col class="nm">{"".join(widths)}</colgroup><thead>'
        f'<tr><th rowspan="2" scope="col">Provider</th>{"".join(heads)}</tr>'
        f"<tr>{''.join(topics)}</tr></thead><tbody>{rows}</tbody></table></div>"
    )


def render_cards(
    columns: Sequence[Column],
    providers: Sequence[Provider],
    *,
    title: str = "Capability map",
    product: str = PRODUCT,
    href: Href = served_href,
    row_filter_key: str = "",
    banner: str = "",
) -> str:
    """The overview: a table of small boxes, providers as rows, topics as columns in groups."""
    gate_col = (
        next((c for c in columns if c.key == row_filter_key), None) if row_filter_key else None
    )
    body = [
        f"<h1>{_e(title)}: {len(providers)} providers, {len(columns)} topics</h1>",
        '<p class="lede">Colour: where the answer comes from. Point at a box for its value, click'
        f" it for the evidence. {_e(fill_note(columns, providers, brief=True))}"
        "</p>",
        '<div class="controls">',
        _filter_select(columns, providers),
        *([_topic_filter_select(gate_col)] if gate_col is not None else []),
        '<label>Group by<select id="rs-group"><option value="">None</option>'
        '<option value="country">Country</option><option value="accredited">Accreditation</option>'
        "</select></label>",
        '<label>Sort<select id="rs-sort"><option value="az">A to Z</option>'
        '<option value="filled">Most filled</option></select></label>',
        _legend(columns, providers),
        "</div>",
        _overview_table(columns, providers, gate_col=gate_col),
        _json_script(site_data(columns, providers)),
    ]
    return _page(
        title,
        "".join(body),
        CARDS_ID,
        href=href,
        product=product,
        operator=has_operator(columns),
        conditions=has_conditions(columns),
        banner=banner,
    )


_CELL_TITLE_RE: Final = re.compile(r'(<td class="[^"]* k"[^>]*?) title="[^"]*"')


def _inject_matrix_gate(table_html: str, gate_col: Column, providers: Sequence[Provider]) -> str:
    text = table_html
    if 'id="rs-topic-filter"' not in text:
        ctrl = (
            '<label>Topic filter <select id="rs-topic-filter" name="gate" onchange="capFilter()">'
            '<option value="">All providers</option>'
            f'<option value="1">Only: {_e(gate_col.label)}</option></select></label>'
        )
        text = text.replace(
            '<div class="filters controls">', '<div class="filters controls">' + ctrl, 1
        )
    if "data-gate=" not in text:
        it = iter(providers)

        def _add_gate(m: re.Match[str]) -> str:
            p = next(it, None)
            val = "1" if p is not None and _gate_match(gate_col.cells.get(p.entity_id)) else "0"
            return f'{m.group(0)}data-gate="{val}" '

        text = re.sub(r'<tr class="provider" ', _add_gate, text)
    return text


def matrix_page(
    table_html: str,
    columns: Sequence[Column],
    providers: Sequence[Provider],
    *,
    product: str = PRODUCT,
    href: Href = served_href,
    row_filter_key: str = "",
    banner: str = "",
) -> str:
    """The providers x columns table (``render_map``) inside the site, every cell clickable."""
    text = _CELL_TITLE_RE.sub(r"\1", table_html)  # the tip and the drawer show it from the data
    wrapped = f'{_legend(columns, providers)}<div class="tablewrap"><table class="mx">'
    text = text.replace("<table>", wrapped, 1)
    text = text.replace("</table>", "</table></div>", 1)
    text = text.replace("<body>", "<body><main class='site-main'>", 1)
    text = text.replace('<div class="filters">', '<div class="filters controls">', 1)
    gate_col = (
        next((c for c in columns if c.key == row_filter_key), None) if row_filter_key else None
    )
    if gate_col is not None:
        text = _inject_matrix_gate(text, gate_col, providers)
    text = text.replace("</body>", _json_script(site_data(columns, providers)) + "</main></body>")
    return wrap(
        text,
        MATRIX_ID,
        title=product,
        href=href,
        operator=has_operator(columns),
        conditions=has_conditions(columns),
        banner=banner,
    )


def render_compare(
    columns: Sequence[Column],
    providers: Sequence[Provider],
    *,
    product: str = PRODUCT,
    href: Href = served_href,
    banner: str = "",
) -> str:
    """Pick 2 to 4 providers and see every column side by side (client-side from the data)."""
    ordered = sorted(providers, key=lambda p: p.name.casefold())
    picks = []
    for n in range(4):
        opts = '<option value="">(none)</option>' + "".join(
            f'<option value="{p.entity_id}"{" selected" if k == n and n < 2 else ""}>'
            f"{_e(p.name)}</option>"
            for k, p in enumerate(ordered)
        )
        picks.append(f'<label>Provider {n + 1}<select class="pick">{opts}</select></label>')
    body = (
        "<h1>Compare providers</h1>"
        '<p class="lede">Every map column for up to four providers; click a cell for its evidence.'
        "</p>"
        f'<div class="controls">{"".join(picks)}'
        '<label>Rows<span><input type="checkbox" id="rs-diff"> only differences</span></label>'
        f'</div>{_legend(columns, providers)}<div class="tablewrap" id="rs-compare"></div>'
        + _json_script(site_data(columns, providers))
    )
    return _page(
        "Compare",
        body,
        COMPARE_ID,
        href=href,
        product=product,
        operator=has_operator(columns),
        conditions=has_conditions(columns),
        banner=banner,
    )


def render_method(
    columns: Sequence[Column],
    providers: Sequence[Provider],
    report: Mapping[str, object],
    *,
    product: str = PRODUCT,
    href: Href = served_href,
    banner: str = "",
) -> str:
    """How the map is built: column rule, sources per group, states, models and fill.

    ``report`` is the taxonomy (its ``judge`` record: :func:`_model_lines`) with the column
    ``rule``, the number of ``unit_rows`` and the ``pdf_owner`` report of ``fill.json`` (see
    :func:`documents_note`). A map made with --scope-lines also has ``link_check``, None when the
    rule file records no check (see :func:`link_check_note`).
    """
    check = report.get("link_check", _NO_LINKS)
    groups = Counter(c.group for c in columns)
    counts = Counter(cell_kinds(columns, providers).values())
    states = "".join(
        f'<li><span class="sq" data-c="{k}"></span> <b>{_e(word)}</b> ({counts.get(k, 0)}):'
        f" {_e(_KIND_MEANING[k])}</li>"
        for k, word in _kind_words(counts).items()
    )
    body = (
        '<div class="method"><h1>Method</h1>'
        f'<p class="lede">{len(providers)} providers, {len(columns)} columns. Statuses are'
        " LLM-built from public sources and mechanically checked; nothing here is an expert"
        f" judgment.</p><p>{_e(fill_note(columns, providers))}</p><h2>Columns</h2><ul>"
        + "".join(
            f"<li><b>{_e(GROUP_LABELS[g])}</b> ({groups.get(g, 0)}): {_e(_GROUP_SOURCE[g])}</li>"
            for g in GROUPS
            if g != SCOPE_GROUP or groups.get(g)  # only a map made with --scope-lines has it
        )
        + "".join(
            f"<li><b>{_e(next((c.family for c in columns if c.group == g and c.family), g))}</b>"
            f" ({groups.get(g, 0)})</li>"
            for g in dict.fromkeys(c.group for c in columns if c.group not in GROUPS)
        )
        + (f"<li>{_e(SITE_COLUMNS_NOTE)}</li>" if _has_site_columns(columns) else "")
        + (f"<li>{_e(NOT_DISCLOSED_NOTE)}</li>" if not_disclosed_count(columns, providers) else "")
        + (f"<li>{_e(OPERATOR_NOTE)}</li>" if has_operator(columns) else "")
        + (f"<li>{_e(CONDITIONS_NOTE)}</li>" if has_conditions(columns) else "")
        + (f"<li>{_e(link_check_note(check))}</li>" if check is not _NO_LINKS else "")
        + f"</ul><p>Selection rule: {_e(report.get('rule', ''))}.</p>"
        + f"<p>{_e(STATEMENTS_NOTE)}</p>"
        + (f"<p>{_e(UNIT_ROWS_NOTE)}</p>" if report.get("unit_rows") else "")
        + (f"<p>{_e(note)}</p>" if (note := documents_note(report.get("pdf_owner"))) else "")
        + f"<h2>Colours of the cells</h2><ul class='legend' style='display:block'>{states}</ul>"
        f"<h2>Models and versions</h2>{_model_lines(report)}"
        "<h2>What each conclusion rests on</h2><p>Click any square or cell: the drawer"
        " shows the value, verbatim quotes, source URL with snapshot date and tier, the rule or"
        " model and version, the judge verdict and the run id. Entity pages list the evidence of"
        f" all columns together: at most {MAX_QUOTES} quotes for a service, sector or fact, as in"
        " the drawer, the register receipt of a fact that has one, and the check date of an"
        " accreditation. Pages with a rubric assessment add the not-stated search receipts and"
        " the questions to ask.</p></div>"
    )
    return _page(
        "Method",
        body,
        METHOD_ID,
        href=href,
        product=product,
        operator=has_operator(columns),
        conditions=has_conditions(columns),
        banner=banner,
    )


def _model_lines(report: Mapping[str, object]) -> str:
    """Models and prompt versions of the labelling and, from the ``judge`` record, of the check.

    A group whose part of the record is malformed is never shown as judged.
    """
    meta = {k: report.get(k) for k in ("model", "prompt_version", "families_prompt_version")}
    record = report.get("judge")
    if record is None:
        return (
            "<ul>" + "".join(f"<li>{_e(k)}: {_e(v)}</li>" for k, v in meta.items() if v) + "</ul>"
        )
    prompt = f"labelling prompt {v}" if (v := meta["prompt_version"]) else ""
    lines = [("Labels given by", ", ".join(str(x) for x in (meta["model"], prompt) if x))]
    runs = {g: _judge_runs(record, g) for g in ("services", "sectors")}
    for group, label in (("services", "Service"), ("sectors", "Sector")):
        lines.append((f"{label} labels checked by", "; ".join(runs[group]) or JUDGE_UNREADABLE))
    lines.append(("Families prompt", str(meta["families_prompt_version"] or "")))
    return (
        "<ul>"
        + "".join(f"<li>{_e(k)}: {_e(v)}</li>" for k, v in lines if v)
        + "</ul>"
        + (f"<p>{_e(JUDGE_NOTE)}</p>" if any(runs.values()) else "")
    )


def _judge_runs(record: object, group: str, depth: int = 0) -> list[str]:
    """The different judge runs of ``group`` (``services`` or ``sectors``) in words.

    Reads the record of one run, ``merged`` records, and the two parts that ``capability-judge
    --rejudge-sectors`` writes. Empty if any part that concerns the group is malformed.
    """
    if not isinstance(record, Mapping) or depth > _JUDGE_DEPTH:
        return []
    if "merged" in record:
        parts = record["merged"]
        found = [_judge_runs(p, group, depth + 1) for p in parts] if isinstance(parts, list) else []
        return list(dict.fromkeys(r for runs in found for r in runs)) if all(found) else []
    if "services" in record or "sectors" in record:
        part = record.get(group)
        if group == "services":  # wraps the record of the earlier run
            part = part.get("record") if isinstance(part, Mapping) else None
        return _judge_runs(part, group, depth + 1)
    model, version, passes = (record.get(k) for k in ("model", "prompt_version", "passes"))
    if not all(isinstance(x, str) and x.strip() for x in (model, version)):
        return []
    if not isinstance(passes, int) or isinstance(passes, bool) or passes < 1:
        return []
    return [f"{model}, judging prompt {version}, {passes} pass{'' if passes == 1 else 'es'}"]


def documents_note(owner: object) -> str:
    """The document rule and its result in words, from the ``pdf_owner`` report of ``fill.json``.

    Empty when the rule did not run. Totals only: no provider and no address.
    """
    if not isinstance(owner, Mapping) or owner.get("not_run"):
        return ""

    def counted(n: int, noun: str) -> str:
        return f"{n} {noun}{'' if n == 1 else 's'}"

    held = owner["held"]
    statements = sum(d["items_accepted"] for d in held)
    unchecked = sum(n["items_not_checked"] for n in owner["entities"].values())
    note = f"{DOCUMENTS_NOTE} "
    if held:
        note += (
            f"For this map {counted(len(held), 'document')} with"
            f" {counted(statements, 'accepted statement')} (repeated quotes included)"
            f" {'was' if len(held) == 1 else 'were'} held back."
        )
    else:
        note += "No document was held back for this map."
    if unchecked:
        note += (
            f" {counted(unchecked, 'statement')} could not be checked and"
            f" {'was' if unchecked == 1 else 'were'} kept."
        )
    return note


def _has_site_columns(columns: Sequence[Column]) -> bool:
    return any(c.key in SITE_COLUMN_KEYS for c in columns)


def fill_note(
    columns: Sequence[Column], providers: Sequence[Provider], *, brief: bool = False
) -> str:
    """GRID-708: the fill of the map as three counts, in words; ``brief`` about the operator."""
    n = fill_counts(columns, providers)
    named = not_disclosed_count(columns, providers)
    held = some_proven_count(columns, providers)
    blank = n["blank"] - held  # as in the legend, which counts them apart
    said, refused = n.get("operator_statement", 0), n.get("not_offered", 0)
    operator = ""
    if has_operator(columns):
        noted = sum(1 for c in columns for cell in c.cells.values() if operator_note(cell))
        operator = f" Operator statements: {said + refused + noted}, marked with a dot."
    if operator and not brief:
        operator = (
            f" Apart from these, {said} rest{'s' if said == 1 else ''} only on an operator"
            f" statement and {refused} say{'s' if refused == 1 else ''} 'not offered' on the"
            f" operator's word; without the operator's statements {blank + said + refused}"
            f" cells are blank. Cells with evidence that also have an operator statement: {noted}."
        )
    return (
        f"Of {sum(n.values())} cells, {n['value_or_listed']} show a value or a register listing,"
        f" {n['checked_not_listed']} say 'checked, not listed' and {blank} are blank"
        + (f", {named} of them marked 'not disclosed'." if named else ".")
        + (
            f" {held} more {'is' if held == 1 else 'are'} held back and"
            f" {'shows' if held == 1 else 'show'} for which conditions of the rule a quote has"
            " words."
            if held
            else ""
        )
        + operator
    )


# GRID-708: shown only when the map was built with --site-columns and shows one of its columns.
SITE_COLUMNS_NOTE: Final = (
    "Turnaround time and service price: read by a model from the stored pages of the provider's own"
    " site, quoted verbatim and accepted by a judge model of another family. Only a stated time or"
    " amount counts; a blank cell does not mean that the provider discloses none."
)
# GRID-716: shown only when a cell says 'not disclosed'.
NOT_DISCLOSED_NOTE: Final = (
    "'Not disclosed' marks a blank cell for which all stored text of the provider's own pages was"
    " put to two models of different families and neither found a statement that a judge model"
    " accepted."
    " It holds for those pages on the date shown; the provider may state it elsewhere."
)
# OPFACT-721: shown only when the map has an operator statement.
OPERATOR_NOTE: Final = (
    "An operator statement is what the operator of this map says about a provider, shown with its"
    " date and the digest of the file it came in; it is not evidence found by a model. It does not"
    " count when the columns are chosen, and evidence that says otherwise stays visible beside it."
)
# PARTLY-781: shown only when a cell shows proven conditions.
CONDITIONS_NOTE: Final = (
    "Where the rule of a topic is split into conditions, a judge model copied from each quote the"
    " words that meet each condition; they count only if they stand in the quote. 'Words for every"
    " condition' under a quote says no more than that. The judge also answers whether each quote is"
    " about this provider: at least one quote of a published cell passed both, and these pages do"
    " not show which. 'All conditions proven' is therefore said of a cell, never of a quote. The"
    " conditions and the answers are LLM-built; no expert has checked them. A cell that names no"
    " conditions was not checked condition by condition."
)
# PAGE-715: shown only when the map was built with --scope-lines, whose rules link lines to columns.
LINK_CHECK_LABEL: Final = "Check of the links between accredited scope lines and columns"
_NO_LINKS: Final = object()  # no ``link_check`` in the report: the map has no such links


def link_check_note(check: object) -> str:
    """How the links were checked, in words; every statement and figure comes from the record."""
    if not isinstance(check, LinkCheck):
        return f"{LINK_CHECK_LABEL}: the file with the linking rules records no check."
    judged = {
        0: "no LLM judge checked them",
        1: "one LLM judge checked them; no qualified second judge confirmed them",
    }.get(check.judges, f"{check.judges} LLM judges each checked them")
    expert = "An expert has read them" if check.expert else "No expert has read them"
    figures = (
        f" Links judged: {check.links}, of which not supported: {check.not_supported}."
        if check.links is not None
        else ""
    )
    return f"{LINK_CHECK_LABEL}: {judged}. {expert}.{figures}"


# MAP-702: what the count in hover titles, drill-down and entity pages means.
STATEMENTS_NOTE: Final = (
    "The number of statements given for a service or sector is the number of different quotes"
    " found for it (a repeated quote, or one contained in a longer quote, counts once); it is"
    " not a measure of quality."
)
# UNIT-698: shown only when the map was built with declared unit rows.
UNIT_ROWS_NOTE: Final = (
    "In services, sectors and profiles, a row declared as named after a legal unit counts only"
    " that unit's pages: pages that name the unit or were checked to describe it."
)
# TAX-706: shown when the taxonomy has a judge record.
JUDGE_NOTE: Final = (
    "A checked label was judged by another model than the one that gave it, and is kept only if"
    " every pass supported it. Labelling prompts and judging prompts are numbered separately."
)
JUDGE_UNREADABLE: Final = "not known (the record of the check cannot be read)"
_JUDGE_DEPTH: Final = 20  # nesting of a judge record; real ones have at most three levels
# PDF-703: shown, with the result, only when the map was built with the document rule (PDF-702).
DOCUMENTS_NOTE: Final = (
    "In services, sectors and profiles, statements from a stored PDF that does not name the"
    " provider are held back, unless the PDF was checked and accepted as the provider's own."
)
_KIND_MEANING: Final[Mapping[str, str]] = {
    "own": "every quote shown is from the provider's own web address: a claim by the seller",
    "other": "a quote is from another address than the provider's own: perhaps its second site,"
    " perhaps another organisation",
    "register": "an accreditation register or its documents, a business register or a company"
    " identifier says so; with several sources a cell takes this colour first, then that of"
    " another site",
    "value": "there is a value, but not from which site or register it is",
    "not_listed": "the complete register was checked and does not list the provider",
    "not_disclosed": "the stored pages of the provider were searched and do not say it",
    UNCLEAR: "a source mentions the topic, but what the provider offers or does is not clear",
    "blank": "no accepted source states it, or the column does not apply",
    OPERATOR: "only the operator of this map states it",
    NOT_OFFERED: "the operator of this map says that the provider does not offer it",
    SOME_PROVEN: "not published and not counted as filled: a quote has words for at least one"
    " condition of the rule, but the cell did not pass the check",
}
_GROUP_SOURCE: Final[Mapping[str, str]] = {
    "services": "dossier items accepted by a judge model and grounded verbatim in a quote,"
    " grouped by an LLM-built taxonomy",
    "sectors": "the same items, grouped into sectors served",
    "facts": "country from a high/medium-confidence identifier; stored attribute facts",
    "accreditation": "public register checks with check date and register digest",
    SCOPE_GROUP: "lines of the public scope documents of active accreditations, read by rule and"
    " linked to a column by their words; the same lines fill service cells marked 'accredited'."
    " A blank cell of an accredited provider means that no line was linked",
}


# --- entity page ------------------------------------------------------------------------------


def _proof_block(quote: Mapping[str, object]) -> str:
    """PARTLY-781: the conditions for which a quote has words, each with these words."""
    proof = quote.get("proof")
    if not isinstance(proof, Mapping):
        return ""
    met = proof.get("met")
    lines = "".join(
        f"<div>{_e(m.get('n'))}. {_e(m.get('text'))} <q>{_e(m.get('words'))}</q></div>"
        for m in (met if isinstance(met, list) else [])
        if isinstance(m, Mapping)
    )
    return f'<div class="cond"><b>{_e(proof.get("head"))}</b>{lines}</div>'


def _evidence_section(
    columns: Sequence[Column],
    entity_id: int,
    domain: str = "",
    *,
    marker: str = CAPS_MARKER,
    heading: str = "Capability map evidence",
    section_class: str = "caps",
) -> str:
    """Marker-wrapped evidence of one provider, whose own web address is ``domain``.

    A cell has at most ``MAX_QUOTES`` quotes (:mod:`core.capability_map` cuts them).
    """
    registers = register_hosts(columns)
    out = [marker, f'<section class="{section_class}"><h2>{_e(heading)}</h2>']
    for _rid, label, idxs in topic_groups(columns):
        have = [columns[i] for i in idxs if entity_id in columns[i].cells]
        missing = [columns[i].label for i in idxs if entity_id not in columns[i].cells]
        out.append(f"<section><h3>{_e(label)}</h3><ul>")
        for c in have:
            cell = c.cells[entity_id]
            kind = cell_kind(c, entity_id, domain, registers)
            d = cell.detail
            raw = d.get("quotes")
            quotes: list[object] = list(raw) if isinstance(raw, list) else []
            src = "".join(
                f"<blockquote><mark>\u201c{_e(q.get('quote'))}\u201d</mark><br>"
                f'<span class="src">{_link(q.get("url"))}'
                f"{' · snapshot ' + _e(str(q.get('date'))[:10]) if q.get('date') else ''}"
                f"{' · ' + _e(q.get('tier')) if q.get('tier') else ''}</span></blockquote>"
                + _proof_block(q)
                for q in quotes
                if isinstance(q, Mapping)
            )
            raw_origin = d.get("origin")
            origin: Mapping[object, object] = raw_origin if isinstance(raw_origin, Mapping) else {}
            raw_assessed = origin.get("assessed_at")
            assessed = (
                raw_assessed.strip()[:10]
                if not d.get("check_date")
                and isinstance(raw_assessed, str)
                and raw_assessed.strip()
                else ""
            )
            raw_support_judge = d.get("support_judge") if not d.get("judge_model") else None
            support_judge = (
                raw_support_judge.strip()
                if isinstance(raw_support_judge, str)
                else raw_support_judge
            )
            raw_unit_reason = d.get("unit_reason")
            unit_reason = (
                raw_unit_reason.strip() if isinstance(raw_unit_reason, str) else raw_unit_reason
            )
            meta_items: tuple[tuple[str, object], ...] = (
                ("rule", d.get("rule")),
                ("basis", d.get("basis")),
                ("model", d.get("model") or origin.get("model")),
                (
                    "rubric_version",
                    (d.get("version") or origin.get("rubric_version")) if origin else None,
                ),
                ("judge_model", d.get("judge_model")),
                ("support_judge", support_judge),
                ("verdict", d.get("verdict")),
                ("run_id", d.get("run_id") or origin.get("run_id")),
                ("stage", d.get("stage")),
                ("fetched", d.get("fetched")),
                ("check_date", d.get("check_date")),
                ("assessed", assessed),
                ("support", d.get("support")),
                ("unit_reason", unit_reason),
            )
            how = " · ".join(_e(f"{k}: {v}") for k, v in meta_items if v)
            receipt = " · ".join(
                part
                for part in (
                    f"register: {_link(d['source'])}" if d.get("source") else "",
                    _e(f"sha256: {d['sha256']}") if d.get("sha256") else "",
                )
                if part
            )
            if receipt:
                how = f"{how} · {receipt}" if how else receipt
            unverified = _unverified_llm_note(cell)
            told = d.get(CONDITIONS_DETAIL)
            note = told.get("note") if isinstance(told, Mapping) else None
            out.append(
                f'<li><span class="chip"><span class="sq" data-c="{kind}"></span>'
                f"{_e(c.label)}</span>"
                f" {_e(cell.text)}{' · ' + _e(d['shown']) if d.get('shown') else ''}{src}"
                + (
                    f'<div class="src">{_e(PARENT_GROUP_NOTE)}</div>'
                    if is_parent_group(cell)
                    else ""
                )
                + (f'<div class="src">{_e(unverified)}</div>' if unverified else "")
                + (f'<div class="src">{_e(note)}</div>' if note else "")
                + (f'<div class="src">{how}</div>' if how else "")
                + _operator_block(cell)
                + (
                    f'<div class="src">{_e(cell.title)}</div>'
                    if not quotes and cell.title and not how
                    else ""
                )
                + "</li>"
            )
        out.append("</ul>")
        if missing:
            out.append(f'<p class="none">Not stated: {_e(", ".join(missing))}</p>')
        out.append("</section>")
    out.append("</section>")
    out.append(marker)
    return "".join(out)


def capabilities_section(columns: Sequence[Column], entity_id: int, domain: str = "") -> str:
    """Marker-wrapped evidence of one provider, whose own web address is ``domain``."""
    return _evidence_section(columns, entity_id, domain)


def off_map_section(
    columns: Sequence[Column],
    entity_id: int,
    domain: str = "",
    *,
    heading: str = "Additional details (not on overview map)",
) -> str:
    """Marker-wrapped evidence for columns that leave the overview map."""
    return _evidence_section(
        columns,
        entity_id,
        domain,
        marker=OFF_MAP_MARKER,
        heading=heading,
        section_class="caps off-map",
    )


def _operator_meta(s: Mapping[str, object]) -> str:
    """Format optional operator-statement metadata (date, detail, receipt, sha256) cleanly."""
    parts: list[str] = []
    if date := str(s.get("date") or "").strip():
        parts.append(_e(date))
    if detail := str(s.get("detail") or "").strip():
        parts.append(_e(detail))
    rec_parts: list[str] = []
    if receipt := str(s.get("receipt") or "").strip():
        rec_parts.append(f"receipt {_e(receipt)}")
    if sha := str(s.get("sha256") or "").strip():
        rec_parts.append(f"sha256 {_e(sha)}")
    if rec_parts:
        parts.append(", ".join(rec_parts))
    return " · ".join(parts)


def _operator_block(cell: Cell) -> str:
    """What the operator said about ``cell``, with date and receipt; empty without a statement."""
    said = cell.detail.get(OPERATOR_DETAIL)
    if not isinstance(said, Mapping):
        return ""
    statements = said.get("statements")
    if not isinstance(statements, list):
        return ""
    head = operator_note(cell) or "operator statement, not evidence found by a model"
    blocks = []
    for s in statements:
        if not isinstance(s, Mapping):
            continue
        meta = _operator_meta(s)
        tail = f'<br><span class="src">{meta}</span>' if meta else ""
        blocks.append(f"<blockquote>\u201c{_e(s.get('verbatim', ''))}\u201d{tail}</blockquote>")
    return f'<div class="src">{_e(head)}</div>' + "".join(blocks)


def insert_section(page_html: str, section: str, marker: str = CAPS_MARKER) -> str:
    """``page_html`` with ``section`` replacing an earlier copy, else after caps/profile/body."""
    first = page_html.find(marker)
    if first >= 0:
        last = page_html.find(marker, first + len(marker))
        if last >= 0:
            return page_html[:first] + section + page_html[last + len(marker) :]
    if marker != CAPS_MARKER:
        caps = page_html.rfind(CAPS_MARKER)
        if caps >= 0:
            at = caps + len(CAPS_MARKER)
            return page_html[:at] + section + page_html[at:]
    prof = page_html.rfind(PROFILE_MARKER)
    if prof >= 0:
        at = prof + len(PROFILE_MARKER)
        return page_html[:at] + section + page_html[at:]
    end = page_html.rfind("</body>")
    if end < 0:
        return page_html + section
    return page_html[:end] + section + page_html[end:]


def entity_page(
    page_html: str,
    columns: Sequence[Column],
    entity_id: int,
    *,
    domain: str = "",
    product: str = PRODUCT,
    href: Href = served_href,
    off_map_columns: Sequence[Column] = (),
    banner: str = "",
) -> str:
    """An entity page with its capability evidence and the site shell."""
    text = insert_section(page_html, capabilities_section(columns, entity_id, domain))
    if off_map_columns:
        text = insert_section(
            text,
            off_map_section(off_map_columns, entity_id, domain),
            marker=OFF_MAP_MARKER,
        )
    has_op = has_operator(columns, entity_id) or has_operator(off_map_columns, entity_id)
    return wrap(
        text,
        "",
        title=product,
        href=href,
        operator=has_op,
        conditions=has_conditions([*columns, *off_map_columns], entity_id),
        banner=banner,
    )
