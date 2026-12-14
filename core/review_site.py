"""STYLE-597: one coherent served review site around the capability map.

Pure HTML builders (static HTML, inline CSS/JS, no external resources):

* :func:`topbar` / :func:`wrap`: product title, tabs (Capability map, Mosaic, Matrix, Compare,
  Method), search (provider, service, topic) and a light/dark toggle. :func:`wrap` injects the
  shell into an already rendered page (mosaic, entity pages, matrix) between markers, so it is
  idempotent and keeps every existing feature of the page (origin blocks, flag forms, filters);
* :func:`render_cards`: small multiples, one compact card per provider grouped by country or
  accreditation with a count per group; each card is a grid of squares, one per map column in a
  fixed order, one row per topic family; a status legend with counts and a topic key, both
  clickable to highlight across cards; filter and sort controls;
* an evidence drill-down drawer shared by cards, matrix and compare: value and status, verbatim
  quotes with the claim highlighted (for services and sectors also the number of statements),
  source URL, snapshot date and tier, rule or model and version, judge verdict,
  run id and, for criterion-backed cells, the flag form;
* :func:`render_compare` and :func:`render_method` built from the same data, and
  :func:`capabilities_section`, the per-provider evidence list inserted into entity pages.

Square states: offers/listed, inferred, not stated, n/a, unverified (:data:`STATE_WORDS`). Every
state word is derived from the cell, never from a model score.

Production caller: ``landscape capability-map`` (``app/cli.py``).
"""

from __future__ import annotations

import html
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Final

from core.capability_map import (
    GROUP_LABELS,
    GROUPS,
    MAX_QUOTES,
    NARROW_TABLE_CSS,
    NOT_DISCLOSED,
    NOT_OFFERED,
    OPERATOR,
    OPERATOR_DETAIL,
    OTHER_FAMILY,
    PROFILE_MARKER,
    SCOPE_GROUP,
    SITE_COLUMN_KEYS,
    VIEWPORT,
    Cell,
    Column,
    Provider,
    fill_counts,
    has_operator,
    not_disclosed_count,
    operator_note,
    provider_facets,
    safe_url,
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
_VIEWPORT_RE: Final = re.compile(r"<meta\s+name=[\"']?viewport\b", re.I)
FLAG_ACTION: Final = "/api/flag"

STATE_WORDS: Final[Mapping[str, str]] = {
    "offers": "Offers / listed",
    "inferred": "Inferred",
    "not_stated": "Not stated",
    "na": "n/a",
    "unverified": "Unverified",
}
# OPFACT-721: in legends only when the map has such a cell
OPERATOR_STATES: Final[Mapping[str, str]] = {
    OPERATOR: "Operator statement",
    NOT_OFFERED: "Not offered (operator)",
}
_FILLED: Final = frozenset({"offers", "inferred"})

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

_OPTIONAL_RE: Final = re.compile(r"/\*op\[\*/(.*?)/\*\]op\*/(\n?)", re.S)


def _asset(name: str) -> tuple[str, str]:
    """A shared file without and with its parts for operator statements (``/*op[*/../*]op*/``)."""
    text = (_HERE / name).read_text(encoding="utf-8")
    return _OPTIONAL_RE.sub("", text), _OPTIONAL_RE.sub(r"\1\2", text)


CSS, OPERATOR_CSS = _asset("review_site.css")
JS, OPERATOR_JS = _asset("review_site.js")


# --- shell ------------------------------------------------------------------------------------


def topbar(active: str, *, title: str = PRODUCT, href: Href = served_href) -> str:
    """The sticky top bar: title, tabs, search and theme toggle."""
    tabs = "".join(
        f'<a class="tab{" on" if pid == active else ""}" href="{_e(href(pid))}">{_e(label)}</a>'
        for pid, label in TABS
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
) -> str:
    """``page_html`` with the site style, top bar and script injected (earlier copies replaced).

    ``operator``: the page shows operator statements, so it gets the parts for them too.
    """
    css, js = (OPERATOR_CSS, OPERATOR_JS) if operator else (CSS, JS)
    text = re.sub(re.escape(SITE_MARK) + ".*?" + re.escape(SITE_MARK), "", page_html, flags=re.S)
    viewport = "" if _VIEWPORT_RE.search(text) else VIEWPORT  # a page rendered before it had one
    style = f"{SITE_MARK}{viewport}<style>{css}{NARROW_TABLE_CSS}</style>{SITE_MARK}"
    bar = f"{SITE_MARK}{topbar(active, title=title, href=href)}{SITE_MARK}"
    script = f"{SITE_MARK}<script>{js}</script>{SITE_MARK}"
    if "class='site-main'" not in text:  # legacy pages (mosaic, entity): one padded column
        text = re.sub(r"(<body[^>]*>)", r"\1<main class='site-main'>", text, count=1)
        text = text.replace("</body>", "</main></body>", 1)
    text = text.replace("</head>", style + "</head>", 1) if "</head>" in text else style + text
    m = re.search(r"<body[^>]*>", text)
    text = text[: m.end()] + bar + text[m.end() :] if m else bar + text
    idx = text.rfind("</body>")
    return text[:idx] + script + text[idx:] if idx >= 0 else text + script


def _page(
    title: str, body: str, active: str, *, href: Href, product: str, operator: bool = False
) -> str:
    doc = (
        f"<!doctype html><html><head><meta charset='utf-8'>{VIEWPORT}"
        f"<title>{_e(title)}</title></head>"
        f"<body><main class='site-main'>{body}</main></body></html>"
    )
    return wrap(doc, active, title=product, href=href, operator=operator)


# --- data -------------------------------------------------------------------------------------


def row_label(column: Column) -> str:
    """Topic family of a column: its family for services/sectors, else its group label."""
    if column.group in ("services", "sectors"):
        fam = column.family or OTHER_FAMILY
        return fam if column.group == "services" else f"{fam} (sectors)"
    return GROUP_LABELS[column.group]


def ordered_rows(columns: Sequence[Column]) -> list[tuple[str, list[int]]]:
    """``(topic family, column indexes)`` in group order, families in first-appearance order."""
    rows: dict[str, list[int]] = {}
    for g in GROUPS:
        for i, c in enumerate(columns):
            if c.group == g:
                rows.setdefault(row_label(c), []).append(i)
    return list(rows.items())


def _json_script(obj: object) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
    raw = raw.replace("</", "<\\/").replace("<!--", "<\\!--")
    return f'<script type="application/json" id="cap-data">{raw}</script>'


def site_data(
    columns: Sequence[Column], providers: Sequence[Provider], *, flag_action: str = FLAG_ACTION
) -> dict[str, object]:
    """The JSON the drill-down, compare and tooltip read: columns, providers and cells."""
    rows = ordered_rows(columns)
    row_of = {i: (f"r{n}", label) for n, (label, idxs) in enumerate(rows) for i in idxs}
    facets = provider_facets(columns)
    cells: dict[str, object] = {}
    for i, c in enumerate(columns):
        for p in providers:
            cell = c.cells.get(p.entity_id)
            if cell is None:
                continue
            cells[f"{p.entity_id}:{i}"] = {
                "s": square_state(cell),
                "v": cell.text,
                "t": cell.title,
                "h": safe_url(cell.href),
                "d": dict(cell.detail),
                **({"n": note} if (note := operator_note(cell)) else {}),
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
        "order": [i for _label, idxs in rows for i in idxs],
    }


def _attr(values: Iterable[str]) -> str:
    return _e(json.dumps(sorted(set(values)), ensure_ascii=False, separators=(",", ":")))


def _search_text(columns: Sequence[Column], p: Provider) -> str:
    words = [p.name]
    for c in columns:
        cell = c.cells.get(p.entity_id)
        if cell is not None and cell.state not in (NOT_DISCLOSED, NOT_OFFERED):
            words += [c.label, row_label(c)]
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


def _state_words(counts: Mapping[str, int]) -> dict[str, str]:
    """The states of a legend: those of every map, and the operator's where a cell has one."""
    return {**STATE_WORDS, **{s: w for s, w in OPERATOR_STATES.items() if counts.get(s)}}


def _legend(counts: Mapping[str, int]) -> str:
    items = "".join(
        f'<button data-kind="state" data-val="{s}"><span class="sq st-{s}"></span>'
        f'{_e(word)} <span class="n">{counts.get(s, 0)}</span></button>'
        for s, word in _state_words(counts).items()
    )
    return f'<div><label>Status (click to highlight)</label><div class="legend">{items}</div></div>'


def _topic_key(rows: Sequence[tuple[str, list[int]]]) -> str:
    items = "".join(
        f'<button data-kind="topic" data-val="r{n}">'
        f'<span class="sq st-offers" style="opacity:.55"></span>{_e(label)}'
        f' <span class="n">{len(idxs)}</span></button>'
        for n, (label, idxs) in enumerate(rows)
    )
    head = "<label>Topic key (rows, click to highlight)</label>"
    return f'<div>{head}<div class="topics">{items}</div></div>'


def _card(columns: Sequence[Column], rows: Sequence[tuple[str, list[int]]], p: Provider) -> str:
    facets = provider_facets(columns)
    squares: list[str] = []
    filled = 0
    for n, (_label, idxs) in enumerate(rows):
        for i in idxs:
            state = square_state(columns[i].cells.get(p.entity_id))
            filled += state in _FILLED
            squares.append(
                f'<span class="sq st-{state}" data-k="{p.entity_id}:{i}" data-s="{state}"'
                f' data-r="r{n}"></span>'
            )
        squares.append('<span class="gap"></span>')
    plus = f'<a class="plus" href="{_e(p.page)}" title="open entity page">+</a>' if p.page else ""
    data = " ".join(
        f'data-{k}="{_attr(facets[k].get(p.entity_id, set()))}"'
        for k in ("country", "accredited", "service", "sector")
    )
    return (
        f'<article class="card" data-name="{_e(p.name.casefold())}" data-filled="{filled}"'
        f' data-search="{_e(_search_text(columns, p))}" {data}>'
        f'<header><span title="{_e(p.name)}">{_e(p.name)}</span>{plus}</header>'
        f'<div class="grid">{"".join(squares[:-1])}</div></article>'
    )


def render_cards(
    columns: Sequence[Column],
    providers: Sequence[Provider],
    *,
    title: str = "Capability map",
    product: str = PRODUCT,
    href: Href = served_href,
) -> str:
    """Small multiples page: one card per provider, grouped by country (switchable)."""
    rows = ordered_rows(columns)
    facets = provider_facets(columns)
    counts: Counter[str] = Counter(
        square_state(c.cells.get(p.entity_id)) for c in columns for p in providers
    )
    width = max((len(idxs) for _l, idxs in rows), default=1)
    cards = {p.entity_id: _card(columns, rows, p) for p in providers}
    ordered = sorted(providers, key=lambda p: p.name.casefold())

    def grouping(by: str, key: Callable[[Provider], str], hidden: bool) -> str:
        groups: dict[str, list[Provider]] = {}
        for p in ordered:
            groups.setdefault(key(p), []).append(p)
        out = [f'<div class="grouping" data-by="{by}"{" hidden" if hidden else ""}>']
        for name in sorted(groups, key=lambda g: (g == "not stated", g.casefold())):
            members = groups[name]
            out.append(
                f'<section class="group"><div class="group-h"><h2>{_e(name)}</h2>'
                f'<span class="n">{len(members)}</span></div><div class="cards">'
                + "".join(cards[p.entity_id] for p in members)
                + "</div></section>"
            )
        out.append("</div>")
        return "".join(out)

    def country(p: Provider) -> str:
        vals = sorted(facets["country"].get(p.entity_id, set()))
        return ", ".join(vals) if vals else "not stated"

    def accredited(p: Provider) -> str:
        vals = facets["accredited"].get(p.entity_id, set())
        if "yes" in vals:
            return "Listed in a register"
        return "Checked, not listed" if vals else "No register check"

    body = [
        f"<h1>{_e(title)}: {len(providers)} providers, {len(columns)} columns side by side</h1>",
        '<p class="lede">One card per provider; one square per column in a fixed order, one row'
        " per topic family. Hover a square for its value and quote; click it for the evidence."
        " Click a status or topic to highlight it across cards.</p>",
        f"<p>{_e(fill_note(columns, providers))}</p>",
        '<div class="controls">',
        _filter_select(columns, providers),
        '<label>Group by<select id="rs-group"><option value="country">Country</option>'
        '<option value="accredited">Accreditation</option><option value="none">None</option>'
        "</select></label>",
        '<label>Sort<select id="rs-sort"><option value="az">A to Z</option>'
        '<option value="filled">Most filled</option></select></label>',
        _legend(counts),
        _topic_key(rows),
        "</div>",
        f'<div style="--n:{width};--cw:{width * 12 + 20}px">',
        grouping("country", country, False),
        grouping("accredited", accredited, True),
        grouping("none", lambda _p: "All providers", True),
        "</div>",
        _json_script(site_data(columns, providers)),
    ]
    return _page(
        title, "".join(body), CARDS_ID, href=href, product=product, operator=has_operator(columns)
    )


def matrix_page(
    table_html: str,
    columns: Sequence[Column],
    providers: Sequence[Provider],
    *,
    product: str = PRODUCT,
    href: Href = served_href,
) -> str:
    """The providers x columns table (``render_map``) inside the site, every cell clickable."""
    text = table_html.replace("<table>", '<div class="tablewrap"><table class="mx">', 1)
    text = text.replace("</table>", "</table></div>", 1)
    text = text.replace("<body>", "<body><main class='site-main'>", 1)
    text = text.replace('<div class="filters">', '<div class="filters controls">', 1)
    text = text.replace("</body>", _json_script(site_data(columns, providers)) + "</main></body>")
    return wrap(text, MATRIX_ID, title=product, href=href, operator=has_operator(columns))


def render_compare(
    columns: Sequence[Column],
    providers: Sequence[Provider],
    *,
    product: str = PRODUCT,
    href: Href = served_href,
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
        '</div><div class="tablewrap" id="rs-compare"></div>'
        + _json_script(site_data(columns, providers))
    )
    return _page(
        "Compare", body, COMPARE_ID, href=href, product=product, operator=has_operator(columns)
    )


def render_method(
    columns: Sequence[Column],
    providers: Sequence[Provider],
    report: Mapping[str, object],
    *,
    product: str = PRODUCT,
    href: Href = served_href,
) -> str:
    """How the map is built: column rule, sources per group, states, models and fill.

    ``report`` is the taxonomy (its ``judge`` record: :func:`_model_lines`) with the column
    ``rule``, the number of ``unit_rows`` and the ``pdf_owner`` report of ``fill.json`` (see
    :func:`documents_note`). A map made with --scope-lines also has ``link_check``, None when the
    rule file records no check (see :func:`link_check_note`).
    """
    check = report.get("link_check", _NO_LINKS)
    groups = Counter(c.group for c in columns)
    counts: Counter[str] = Counter(
        square_state(c.cells.get(p.entity_id)) for c in columns for p in providers
    )
    states = "".join(
        f'<li><span class="sq st-{s}"></span> <b>{_e(word)}</b> ({counts.get(s, 0)}):'
        f" {_e(_STATE_MEANING[s])}</li>"
        for s, word in _state_words(counts).items()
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
        + (f"<li>{_e(SITE_COLUMNS_NOTE)}</li>" if _has_site_columns(columns) else "")
        + (f"<li>{_e(NOT_DISCLOSED_NOTE)}</li>" if not_disclosed_count(columns, providers) else "")
        + (f"<li>{_e(OPERATOR_NOTE)}</li>" if has_operator(columns) else "")
        + (f"<li>{_e(link_check_note(check))}</li>" if check is not _NO_LINKS else "")
        + f"</ul><p>Selection rule: {_e(report.get('rule', ''))}.</p>"
        + f"<p>{_e(STATEMENTS_NOTE)}</p>"
        + (f"<p>{_e(UNIT_ROWS_NOTE)}</p>" if report.get("unit_rows") else "")
        + (f"<p>{_e(note)}</p>" if (note := documents_note(report.get("pdf_owner"))) else "")
        + f"<h2>Square states</h2><ul class='legend' style='display:block'>{states}</ul>"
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
        "Method", body, METHOD_ID, href=href, product=product, operator=has_operator(columns)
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


def fill_note(columns: Sequence[Column], providers: Sequence[Provider]) -> str:
    """GRID-708: the fill of the map as three counts, in words."""
    n = fill_counts(columns, providers)
    named = not_disclosed_count(columns, providers)
    said, refused = n.get("operator_statement", 0), n.get("not_offered", 0)
    operator = ""
    if has_operator(columns):
        noted = sum(1 for c in columns for cell in c.cells.values() if operator_note(cell))
        operator = (
            f" Apart from these, {said} rest{'s' if said == 1 else ''} only on an operator"
            f" statement and {refused} say{'s' if refused == 1 else ''} 'not offered' on the"
            f" operator's word; without the operator's statements {n['blank'] + said + refused}"
            f" cells are blank. Cells with evidence that also have an operator statement: {noted}."
        )
    return (
        f"Of {sum(n.values())} cells, {n['value_or_listed']} show a value or a register listing,"
        f" {n['checked_not_listed']} say 'checked, not listed' and {n['blank']} are blank"
        + (f", {named} of them marked 'not disclosed'." if named else ".")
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
_STATE_MEANING: Final[Mapping[str, str]] = {
    "offers": "a judge-accepted, grounded quote states it, or a register lists the provider",
    "inferred": "derived from stated facts rather than stated directly",
    "not_stated": "no accepted source states it (a register check that did not list the"
    " provider is shown here, with the check date)",
    "na": "the column does not apply to this provider",
    "unverified": "a value exists but its support was not confirmed",
    OPERATOR: "only the operator of this map states it",
    NOT_OFFERED: "the operator of this map says that the provider does not offer it",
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


def capabilities_section(columns: Sequence[Column], entity_id: int) -> str:
    """Marker-wrapped evidence of one provider: every topic family and column.

    A cell has at most ``MAX_QUOTES`` quotes (:mod:`core.capability_map` cuts them).
    """
    out = [CAPS_MARKER, '<section class="caps"><h2>Capability map evidence</h2>']
    for label, idxs in ordered_rows(columns):
        have = [columns[i] for i in idxs if entity_id in columns[i].cells]
        missing = [columns[i].label for i in idxs if entity_id not in columns[i].cells]
        out.append(f"<section><h3>{_e(label)}</h3><ul>")
        for c in have:
            cell = c.cells[entity_id]
            state = square_state(cell)
            d = cell.detail
            raw = d.get("quotes")
            quotes: list[object] = list(raw) if isinstance(raw, list) else []
            src = "".join(
                f"<blockquote><mark>\u201c{_e(q.get('quote'))}\u201d</mark><br>"
                f'<span class="src">{_link(q.get("url"))}'
                f"{' · snapshot ' + _e(str(q.get('date'))[:10]) if q.get('date') else ''}"
                f"{' · ' + _e(q.get('tier')) if q.get('tier') else ''}</span></blockquote>"
                for q in quotes
                if isinstance(q, Mapping)
            )
            how = " · ".join(
                _e(f"{k}: {d[k]}")
                for k in ("rule", "basis", "model", "judge_model", "verdict", "run_id",
                          "stage", "fetched", "check_date", "support")
                if d.get(k)
            )  # fmt: skip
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
            out.append(
                f'<li><span class="chip"><span class="sq st-{state}"></span>{_e(c.label)}</span>'
                f" {_e(cell.text)}{' · ' + _e(d['shown']) if d.get('shown') else ''}{src}"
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
    out.append(CAPS_MARKER)
    return "".join(out)


def _operator_block(cell: Cell) -> str:
    """What the operator said about ``cell``, with date and receipt; empty without a statement."""
    said = cell.detail.get(OPERATOR_DETAIL)
    if not isinstance(said, Mapping):
        return ""
    head = operator_note(cell) or "operator statement, not evidence found by a model"
    return f'<div class="src">{_e(head)}</div>' + "".join(
        f"<blockquote>\u201c{_e(s['verbatim'])}\u201d<br>"
        f'<span class="src">{_e(s["date"])}{" · " + _e(s["detail"]) if s["detail"] else ""}'
        f" · receipt {_e(s['receipt'])}, sha256 {_e(s['sha256'])}</span></blockquote>"
        for s in said["statements"]
    )


def insert_section(page_html: str, section: str, marker: str = CAPS_MARKER) -> str:
    """``page_html`` with ``section`` replacing an earlier copy, else after the profile/body."""
    first = page_html.find(marker)
    if first >= 0:
        last = page_html.find(marker, first + len(marker))
        if last >= 0:
            return page_html[:first] + section + page_html[last + len(marker) :]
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
    product: str = PRODUCT,
    href: Href = served_href,
) -> str:
    """An entity page with its capability evidence and the site shell."""
    text = insert_section(page_html, capabilities_section(columns, entity_id))
    return wrap(text, "", title=product, href=href, operator=has_operator(columns, entity_id))
