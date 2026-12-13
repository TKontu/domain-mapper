"""SCOPE-707: what a public accreditation document says a provider is accredited to do.

Pure rules, no model call and no I/O beyond what callers pass in:

* :func:`parse_pages` turns the ruled tables of one document (:class:`Page`, made by
  :mod:`adapters.scope_document`) into :class:`ScopeLine` records: field, object, test type, method,
  site, flexible-scope marker, pages and quote. The words that a register uses (column titles,
  language versions, notes, flexible-scope markers) come from a private layout file
  (:func:`load_layout`), so this module names no register;
* a line is kept only when the text of each of its cells is verbatim in the plain text of its page
  (white space ignored); the others are counted as ``ungrounded``;
* :func:`apply_scope` links lines to map columns by a private word rule (:class:`ColumnRule`): a
  service column that is already on the map, or a column of the separate group ``scope``. An
  existing cell keeps its value and quotes and only gets the register receipt; an empty one is
  marked as a register cell;
* :func:`load_link_check` reads from the same private file how its links were checked, for the
  method page of the review site.

Table rules: a table starts at a row of known column titles; a row that spans the table, or a line
at the left table edge above the titles, is the field of the rows after it; an empty object cell
takes the object above; a page with vertical lines and no titles goes on with the table before it
when its cells have the same sides; the first row after a page break continues the last one when it
lacks a cell that the last one had, or starts in lower case.

Production callers: ``landscape scope-lines`` and ``landscape capability-map --scope-lines``.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any, Final

from core.capability_map import MAX_QUOTES, Column, register_absent_cell
from core.capability_map import Cell as MapCell

ROLES: Final = ("object", "test", "method", "site")
"""Table columns with a meaning; any other column only appears in the quote."""
OTHER: Final = "other"
FIELDS: Final = ("field", "object", "test", "method")
LINKABLE: Final = (*FIELDS, "standard")
"""Texts a column rule may read; ``standard`` (the register's words for the whole accreditation)
only when the rule names it."""
SERVICES: Final = "services"
SCOPE: Final = "scope"
LINE: Final = "line"
PROVIDER: Final = "provider"
_HEADER_HEIGHT: Final = 60.0  # points a row of column titles may take
_EDGE: Final = 3.0


class ScopeLinesError(ValueError):
    """A layout, rule or lines file, or a document, that cannot be used."""


# --- pages ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    """One text line: baseline, left end, text with single spaces."""

    y: float
    x: float
    text: str


@dataclass
class Cell:
    """Text inside drawn lines; ``top``/``bottom`` are infinite where no line closes it."""

    x0: float
    x1: float
    top: float
    bottom: float
    lines: list[Line] = field(default_factory=list)


@dataclass(frozen=True)
class Page:
    """``has_sides``: the page has vertical lines, so a row spanning the table is visible."""

    number: int
    text: str
    cells: list[Cell]
    has_sides: bool


type RawCell = tuple[float, float, float, float, list[tuple[float, float, str]]]
type RawPage = tuple[int, str, list[RawCell], bool]
"""A page as :mod:`adapters.scope_document` yields it: the fields of :class:`Page` in order."""


def _page(raw: RawPage) -> Page:
    number, text, cells, has_sides = raw
    made = [
        Cell(x0, x1, top, bottom, [Line(*ln) for ln in lines])
        for x0, x1, top, bottom, lines in cells
    ]
    return Page(number, text, made, has_sides)


# --- layout -----------------------------------------------------------------------------------


def _fold(text: str) -> str:
    return " ".join(text.split()).casefold()


def _squash(text: str) -> str:
    return "".join(text.split())


def _strings(raw: object, what: str) -> list[str]:
    if not isinstance(raw, list) or not all(isinstance(x, str) and x.strip() for x in raw):
        raise ScopeLinesError(f"{what}: must be a list of nonblank strings")
    return raw


def _object(text: str, what: str, known: set[str]) -> dict[str, Any]:
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ScopeLinesError(f"{what}: not JSON: {exc}") from None
    if not isinstance(raw, dict) or set(raw) - known:
        raise ScopeLinesError(f"{what}: must be an object with the keys {', '.join(sorted(known))}")
    return raw


@dataclass(frozen=True)
class Layout:
    """The words of one register's documents.

    ``titles``: folded first line of a column title -> role. ``versions``: markers of the language
    versions inside one document, the preferred one first. ``footer``: the page ends at such a line.
    ``ignore``: lines that are no content. ``flexible``: flexible-scope markers.
    """

    titles: Mapping[str, str]
    versions: tuple[str, ...]
    footer: tuple[re.Pattern[str], ...]
    ignore: tuple[re.Pattern[str], ...]
    flexible: tuple[str, ...]


def load_layout(text: str) -> Layout:
    """The private layout file; :class:`ScopeLinesError` when it is malformed."""
    keys = {"headers", "versions", "footer", "ignore", "flexible"}
    raw = _object(text, "layout", keys)
    headers = raw.get("headers")
    if not isinstance(headers, dict) or not headers or set(headers) - {*ROLES, OTHER}:
        raise ScopeLinesError(f"layout: headers must map {', '.join((*ROLES, OTHER))} to titles")
    titles = {_fold(t): r for r, ts in headers.items() for t in _strings(ts, f"headers.{r}")}
    lists = {k: _strings(raw.get(k, []), f"layout: {k}") for k in keys - {"headers"}}
    try:
        footer, ignore = (tuple(re.compile(p) for p in lists[k]) for k in ("footer", "ignore"))
    except re.error as exc:
        raise ScopeLinesError(f"layout: bad pattern: {exc}") from None
    return Layout(titles, tuple(lists["versions"]), footer, ignore, tuple(lists["flexible"]))


# --- parsing ----------------------------------------------------------------------------------


@dataclass
class ScopeLine:
    """One accredited line of a document; every text is verbatim, with single spaces."""

    field: str
    object: str
    test: str
    method: str
    site: str
    flexible: str
    pages: list[int]
    quote: str


@dataclass
class Parsed:
    lines: list[ScopeLine] = field(default_factory=list)
    pages: int = 0
    pages_used: int = 0  # of the language version read
    pages_with_table: int = 0
    ungrounded: int = 0


@dataclass
class _Row:
    """A row under construction: per column (left edge) its role and texts by page."""

    field: list[tuple[int, str]]
    cells: list[tuple[str, list[tuple[int, str]]]]

    def filled(self) -> set[int]:
        return {n for n, (_, parts) in enumerate(self.cells) if parts}


@dataclass(frozen=True)
class _Header:
    top: float
    bottom: float
    columns: tuple[tuple[float, float, str], ...]

    def column(self, cell: Cell) -> int | None:
        middle = (cell.x0 + cell.x1) / 2
        hit = (n for n, (x0, x1, _) in enumerate(self.columns) if x0 - 1 <= middle <= x1 + 1)
        return next(hit, None)


def _headers(cells: Sequence[Cell], layout: Layout) -> list[_Header]:
    """Rows with the titles of at least two columns, top to bottom."""
    titles = sorted(
        ((ln.y, c, r) for c in cells for ln in c.lines if (r := layout.titles.get(_fold(ln.text)))),
        key=lambda t: -t[0],
    )
    out: list[_Header] = []
    while titles:
        top = titles[0][0]
        near = [t for t in titles if t[0] > top - _HEADER_HEIGHT]
        titles = titles[len(near) :]
        columns: dict[float, tuple[float, float, str]] = {}
        for _, cell, role in near:
            columns.setdefault(round(cell.x0), (cell.x0, cell.x1, role))
        if len(columns) >= 2:
            low = min(t[0] for t in near)
            bottom = min((c.bottom for y, c, _ in near if y <= low + _EDGE), default=low)
            for cell in cells:  # a title the layout does not know is still a column
                titled = any(low - _EDGE <= ln.y <= top + _EDGE for ln in cell.lines)
                if titled and abs(cell.bottom - bottom) < _EDGE:
                    columns.setdefault(round(cell.x0), (cell.x0, cell.x1, OTHER))
            ordered = [columns[x] for x in sorted(columns)]
            for (_, x1, _), (x0, _, _) in pairwise(tuple(ordered)):
                if x0 - x1 > _EDGE:  # a column without a title of its own
                    ordered.append((x1, x0, OTHER))
            out.append(_Header(top, bottom, tuple(sorted(ordered))))
    return out


def parse_pages(pages: Iterable[RawPage], layout: Layout, register_id: str) -> Parsed:
    """The accredited lines of one document, read page by page.

    A document with language versions is read in the first version of ``layout.versions`` that it
    has: pages are parsed per version and the others dropped. Lines that begin with
    ``register_id`` and a comma (the holder's name repeated on each page) are no content.
    """
    states: dict[int, _State] = {}
    total = 0
    for page in map(_page, pages):
        total += 1
        text = _fold(page.text)
        version = next((n for n, v in enumerate(layout.versions) if _fold(v) in text), -1)
        states.setdefault(version, _State(layout, register_id)).add(page)
    marked = sorted(v for v in states if v >= 0)
    state = states[marked[0]] if marked else states.get(-1, _State(layout, register_id))
    out = state.finish()
    out.pages = total
    return out


class _State:
    def __init__(self, layout: Layout, register_id: str) -> None:
        self.layout = layout
        self.register_id = register_id
        self.field: list[tuple[int, str]] = []
        self.rows: list[_Row] = []
        self.squashed: dict[int, str] = {}
        self.with_table = 0
        self.header: _Header | None = None

    def _content(self, line: Line) -> bool:
        if line.text.startswith(f"{self.register_id},"):
            return False
        return not any(p.search(line.text) for p in self.layout.ignore)

    def add(self, page: Page) -> None:
        self.squashed[page.number] = _squash(page.text)
        low = max(
            (ln.y + _EDGE for c in page.cells for ln in c.lines
             if any(p.search(ln.text) for p in self.layout.footer)),
            default=float("-inf"),
        )  # fmt: skip
        cells = [
            Cell(c.x0, c.x1, c.top, c.bottom, [ln for ln in c.lines if ln.y > low])
            for c in page.cells
        ]
        headers = _headers(cells, self.layout)
        if not headers and page.has_sides:
            headers = self._untitled(cells)
        self.with_table += bool(headers)
        fresh = True  # still the table of the page before
        for n, header in enumerate(headers):
            if n == 0 and not page.has_sides:
                above = [c for c in cells if c.x0 <= header.columns[0][0] + _EDGE]
                fresh = not self._headline(above, header, float("inf"), page.number)
            end = headers[n + 1].top if n + 1 < len(headers) else float("-inf")
            body = []
            for cell in cells:
                inside = [ln for ln in cell.lines if end + _EDGE / 2 < ln.y < header.bottom]
                if inside:
                    body.append(Cell(cell.x0, cell.x1, cell.top, cell.bottom, inside))
            self._table(body, header, page, fresh)
            self.header = header
            fresh = False

    def _untitled(self, cells: Sequence[Cell]) -> list[_Header]:
        """The table of the page before, when it goes on without its titles: same column sides."""
        columns = self.header.columns if self.header else ()
        tops = [
            c.top for c in cells for x0, x1, _ in columns
            if abs(c.x0 - x0) < _EDGE and abs(c.x1 - x1) < _EDGE and c.top < float("inf")
        ]  # fmt: skip
        return [_Header(max(tops) + 1, max(tops) + 1, columns)] if tops else []

    def _headline(self, cells: Sequence[Cell], header: _Header, top: float, page: int) -> bool:
        """Take the lines at the left table edge between ``top`` and ``header`` as the field."""
        edge = header.columns[0][0] + _EDGE
        found = [
            ln for c in cells for ln in c.lines
            if header.top < ln.y < top and ln.x <= edge and self._content(ln)
        ]  # fmt: skip
        if found:
            self.field = [(page, " ".join(ln.text for ln in sorted(found, key=lambda x: -x.y)))]
        return bool(found)

    def _table(self, cells: list[Cell], header: _Header, page: Page, fresh: bool) -> None:
        first, last = header.columns[0], header.columns[-1]
        headings: list[tuple[float, str]] = []
        body: list[tuple[int, Cell]] = []
        for cell in cells:
            spans = cell.x0 <= first[0] + _EDGE and cell.x1 >= last[1] - _EDGE
            lines = []
            for ln in cell.lines:
                at_edge = not page.has_sides and ln.x <= first[0] + _EDGE
                if not self._content(ln):
                    continue
                if spans or at_edge:
                    headings.append((ln.y, ln.text))
                else:
                    lines.append(ln)
            column = header.column(cell)
            if lines and column is not None:
                body.append((column, Cell(cell.x0, cell.x1, cell.top, cell.bottom, lines)))
        edges = sorted(
            {round(y) for _, c in body for y in (c.top, c.bottom) if abs(y) != float("inf")},
            reverse=True,
        )
        if any(c.bottom == float("-inf") for _, c in body) or not edges:
            edges.append(-10_000)
        seen: set[tuple[int, ...]] = set()
        above = header.top
        for top, bottom in zip([round(header.bottom), *edges], edges, strict=False):
            if top - bottom < _EDGE:
                continue
            middle = (top + bottom) / 2 if bottom > -10_000 else top - 1.5
            here = [(n, c) for n, c in body if c.bottom < middle < c.top]
            key = tuple(sorted(id(c) for _, c in here))
            if not here or key in seen:
                continue
            seen.add(key)
            high = max(ln.y for _, c in here for ln in c.lines)
            new = [h for h in sorted(headings, reverse=True) if above > h[0] >= high - 1]
            if new:
                self.field = [(page.number, " ".join(t for _, t in new))]
                fresh = False
            above = min(high, *(h[0] for h in new)) if new else high
            self._row(here, header, page.number, fresh)
            fresh = False
        rest = [h for h in sorted(headings, reverse=True) if h[0] < above]
        if rest:  # the heading of a table that starts below or on the next page
            self.field = [(page.number, " ".join(t for _, t in rest))]

    def _row(self, here: list[tuple[int, Cell]], header: _Header, page: int, fresh: bool) -> None:
        parts: list[list[tuple[int, str]]] = [[] for _ in header.columns]
        for n, cell in sorted(here, key=lambda h: (h[0], h[1].x0)):
            parts[n].append((page, " ".join(ln.text for ln in cell.lines)))
        row = _Row(self.field, [(c[2], p) for c, p in zip(header.columns, parts, strict=True)])
        last = self.rows[-1] if self.rows else None
        if last is not None and [r for r, _ in last.cells] == [r for r, _ in row.cells]:
            missing = last.filled() - row.filled()
            start = row.cells[0][1][0][1] if row.cells[0][1] else ""
            if fresh and (missing - {0} or start[:1].islower()):
                for (_, old), (_, more) in zip(last.cells, row.cells, strict=True):
                    old.extend(more)
                return
            if 0 in missing and row.cells[0][0] == "object" and last.field == row.field:
                row.cells[0][1].extend(last.cells[0][1])
        self.rows.append(row)

    def finish(self) -> Parsed:
        out = Parsed(pages_used=len(self.squashed), pages_with_table=self.with_table)
        for row in self.rows:
            texts = [*row.field, *(part for _, parts in row.cells for part in parts)]
            if not all(_squash(text) in self.squashed[page] for page, text in texts):
                out.ungrounded += 1
                continue
            by_role = {
                role: " ".join(t for r, parts in row.cells if r == role for _, t in parts)
                for role in ROLES
            }
            title = " ".join(t for _, t in row.field)
            whole = " ".join([title, *by_role.values()])
            out.lines.append(
                ScopeLine(
                    title,
                    by_role["object"],
                    by_role["test"],
                    by_role["method"],
                    by_role["site"],
                    next((m for m in self.layout.flexible if _fold(m) in _fold(whole)), ""),
                    sorted({p for _, parts in row.cells for p, _ in parts}),
                    " | ".join(" ".join(t for _, t in parts) for _, parts in row.cells if parts),
                )
            )
        return out


# --- map columns ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ScopeFile:
    """The output of ``scope-lines``: the register check per provider, and the lines."""

    providers: Mapping[int, Mapping[str, Any]]
    lines: Sequence[Mapping[str, Any]]


def load_scope_file(lines: Iterable[str]) -> ScopeFile:
    """Read the JSON Lines of ``landscape scope-lines``."""
    providers: dict[int, Mapping[str, Any]] = {}
    found: list[Mapping[str, Any]] = []
    for number, text in enumerate(lines, start=1):
        if not text.strip():
            continue
        try:
            row = json.loads(text)
            if row["kind"] == PROVIDER:
                providers[int(row["entity_id"])] = row
            elif row["kind"] == LINE:
                found.append(row)
        except (ValueError, KeyError, TypeError) as exc:
            raise ScopeLinesError(f"scope lines: row {number}: {type(exc).__name__}") from None
    return ScopeFile(providers, found)


def _terms(raw: object, what: str) -> tuple[re.Pattern[str], ...]:
    return tuple(
        re.compile(rf"(?<!\w){re.escape(_fold(t))}(?!\w)") for t in _strings(raw or [], what)
    )


@dataclass(frozen=True)
class ColumnRule:
    """A line supports the column when one of ``any`` stands in one of its ``fields`` as whole
    words (case folded), none of ``without`` does, and each field of ``where`` has one of its
    words."""

    label: str
    group: str
    any: tuple[re.Pattern[str], ...]
    without: tuple[re.Pattern[str], ...]
    fields: tuple[str, ...]
    where: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = ()

    def matches(self, line: Mapping[str, Any]) -> bool:
        texts = [_fold(str(line.get(f, ""))) for f in self.fields]
        if any(p.search(t) for p in self.without for t in texts):
            return False
        for name, words in self.where:
            if not any(p.search(_fold(str(line.get(name, "")))) for p in words):
                return False
        return any(p.search(t) for p in self.any for t in texts)


_LINKS_CHECKED: Final = "links_checked"
_FILE_KEYS: Final = {"columns", _LINKS_CHECKED}
_RULE_KEYS: Final = frozenset({"label", "group", "any", "not", "in", "where"})


def load_column_rules(text: str) -> list[ColumnRule]:
    """The private column rules; :class:`ScopeLinesError` when malformed."""
    raw = _object(text, "scope columns", _FILE_KEYS).get("columns")
    if not isinstance(raw, list):
        raise ScopeLinesError("scope columns: columns must be a list")
    rules: list[ColumnRule] = []
    for entry in raw:
        if not isinstance(entry, dict) or set(entry) - _RULE_KEYS:
            raise ScopeLinesError(f"scope columns: an entry has {', '.join(sorted(_RULE_KEYS))}")
        label, group = str(entry.get("label") or "").strip(), entry.get("group")
        fields = _strings(entry.get("in", list(FIELDS)), f"{label}: in")
        wanted = _terms(entry.get("any"), f"{label}: any")
        raw_where = entry.get("where", {})
        if not isinstance(raw_where, dict):
            raise ScopeLinesError(f"{label}: where must map fields to words")
        where = tuple((str(f), _terms(t, f"{label}: where")) for f, t in raw_where.items())
        known = not {*fields, *raw_where} - set(LINKABLE) and all(t for _, t in where)
        if not label or group not in (SERVICES, SCOPE) or not wanted or not known:
            raise ScopeLinesError(f"scope columns: entry {label!r} is incomplete or unknown")
        without = _terms(entry.get("not"), f"{label}: not")
        rules.append(ColumnRule(label, group, wanted, without, tuple(fields), where))
    names = [(r.group, _fold(r.label)) for r in rules]
    if len(set(names)) != len(names):
        raise ScopeLinesError("scope columns: a label is used twice")
    return rules


@dataclass(frozen=True)
class LinkCheck:
    """PAGE-715: how the links that the column rules make were checked, as their file records it.

    ``judges``: LLM judges that each judged the links, counting only judges that the maker of the
    file holds to be qualified. ``expert``: a domain expert has read them. ``links`` and
    ``not_supported``: how many links were judged and how many of them found wrong, or both None.
    """

    judges: int
    expert: bool
    links: int | None = None
    not_supported: int | None = None


def load_link_check(text: str) -> LinkCheck | None:
    """The optional ``links_checked`` of the column rules file; None when it is absent.

    :class:`ScopeLinesError` when malformed, so that no page states a check from a broken record.
    """
    whole = _object(text, "scope columns", _FILE_KEYS)
    if _LINKS_CHECKED not in whole:
        return None
    raw = whole[_LINKS_CHECKED]
    figures = {"links", "not_supported"}
    if not isinstance(raw, dict) or set(raw) not in (
        {"judges", "expert"},
        {"judges", "expert", *figures},
    ):
        raise ScopeLinesError(
            f"scope columns: {_LINKS_CHECKED} must be an object with judges and expert, and"
            " optionally both links and not_supported"
        )
    if not isinstance(raw["expert"], bool):
        raise ScopeLinesError(f"scope columns: {_LINKS_CHECKED}: expert must be true or false")
    if any(type(raw[k]) is not int or raw[k] < 0 for k in {"judges", *figures} & set(raw)):
        raise ScopeLinesError(
            f"scope columns: {_LINKS_CHECKED}: judges, links and not_supported must be whole"
            " numbers, not negative"
        )
    if not raw["judges"] and not raw["expert"]:
        raise ScopeLinesError(
            f"scope columns: {_LINKS_CHECKED}: without a judge or an expert there is no check;"
            " leave the field out"
        )
    if "links" in raw and not raw["not_supported"] <= raw["links"] > 0:
        raise ScopeLinesError(
            f"scope columns: {_LINKS_CHECKED}: links must be at least 1 and not_supported at most"
            " links"
        )
    return LinkCheck(**raw)


def _address(line: Mapping[str, Any]) -> str:
    pages = line.get("pages") or []
    return str(line.get("url", "")) + (f"#page={pages[0]}" if pages else "")


def _page_words(line: Mapping[str, Any]) -> str:
    pages = [str(p) for p in line.get("pages") or []]
    return f"page{'s' if len(pages) > 1 else ''} {', '.join(pages)}"


def _matches(lines: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    return [
        {
            "register": str(x.get("register", "")),
            "register_id": str(x.get("register_id", "")),
            "status": "active",
            "scope": f"{x.get('quote', '')} ({x.get('standard')}; {_page_words(x)}; document"
            f" sha256 {x.get('sha256')})",
            "source_url": _address(x),
        }
        for x in lines[:MAX_QUOTES]
    ]


def _register_cell(lines: Sequence[Mapping[str, Any]], provider: Mapping[str, Any]) -> MapCell:
    first = lines[0]
    count = f"{len(lines)} accredited line{'' if len(lines) == 1 else 's'}"
    detail: dict[str, object] = {
        "statement": str(first.get("test") or first.get("object") or ""),
        "statements": count,
        "shown": f"showing {MAX_QUOTES} of {count}" if len(lines) > MAX_QUOTES else count,
        "quotes": [
            {
                "quote": x.get("quote", ""),
                "url": _address(x),
                "date": x.get("retrieved_utc", ""),
                "tier": f"register document {x.get('register')} {x.get('register_id')}"
                f" ({x.get('standard')}), {_page_words(x)}, sha256 {x.get('sha256')}",
            }
            for x in lines[:MAX_QUOTES]
        ],
        "rule": "line of the public scope document, read by rule and linked by its words",
        "basis": "register",
        "check_date": provider.get("check_date", ""),
        "register_sha256": provider.get("register_sha256", ""),
        "source": str(first.get("url", "")),
        "sha256": str(first.get("sha256", "")),
    }
    title = f"{count} · {first.get('register_id')}, {_page_words(first)} — “{first.get('quote')}”"
    return MapCell("accredited", title, _address(first), "listed", detail)


def apply_scope(
    columns: Sequence[Column], scope: ScopeFile, rules: Sequence[ColumnRule]
) -> tuple[list[Column], dict[str, object]]:
    """Put the lines on the map: changes the service ``columns``, returns the new group's columns.

    A service rule must name a label of ``columns``. An empty service cell becomes "accredited"; a
    filled one is kept and only gets the register lines as ``matches``. In the group ``scope`` a
    provider that the complete register does not list at all shows "checked, not listed", as in the
    accreditation columns; one that is accredited for other things stays blank. The second value is
    the report for ``fill.json``.
    """
    services = {_fold(c.label): c for c in columns if c.group == SERVICES}
    unknown = [r.label for r in rules if r.group == SERVICES and _fold(r.label) not in services]
    if unknown:
        raise ScopeLinesError(f"no service column on the map: {', '.join(unknown)}")
    listed = {e: p for e, p in scope.providers.items() if p.get("outcome") == "confirmed"}
    absent = {e: p for e, p in scope.providers.items() if p.get("outcome") == "not_found"}
    by_rule: list[dict[int, list[Mapping[str, Any]]]] = [{} for _ in rules]
    unused = total = 0
    for line in scope.lines:
        eid = int(line["entity_id"])
        if eid not in listed:
            continue
        total += 1
        hits = [n for n, rule in enumerate(rules) if rule.matches(line)]
        unused += not hits
        for n in hits:
            by_rule[n].setdefault(eid, []).append(line)
    added: Counter[str] = Counter()
    receipts = 0
    new: list[Column] = []
    for rule, found in zip(rules, by_rule, strict=True):
        if rule.group == SERVICES:
            column = services[_fold(rule.label)]
        else:
            column = Column(SCOPE, f"{SCOPE}:{rule.label}", rule.label)
            new.append(column)
            for eid, provider in absent.items():
                column.cells[eid] = register_absent_cell(
                    {k: provider.get(k, "") for k in ("check_date", "register_sha256")}
                )
        for eid, lines in found.items():
            old = column.cells.get(eid)
            if old is None:
                column.cells[eid] = _register_cell(lines, listed[eid])
                added[rule.group] += 1
            else:
                detail = {**old.detail, "matches": _matches(lines)}
                column.cells[eid] = MapCell(old.text, old.title, old.href, old.state, detail)
                receipts += 1
    return new, {
        "providers_listed": len(listed),
        "providers_not_listed": len(absent),
        "lines": total,
        "lines_without_column": unused,
        "cells_added": {g: added[g] for g in (SERVICES, SCOPE)},
        "cells_with_register_receipt_added": receipts,
    }
