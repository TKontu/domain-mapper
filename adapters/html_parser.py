"""Stdlib HTML to Markdown parser (AD-10).

ARCHITECTURE.md §4 (Parse & chunk) turns fetched HTML into clean Markdown with
its headings kept. :class:`HtmlParser` is the first real implementation of the
:class:`~adapters.parser.Parser` protocol: it converts one HTML body to Markdown
using only the standard library's :mod:`html.parser`.

Conversion:

* ``h1``..``h6`` become ATX headings (``#``..``######``).
* Paragraphs and other block elements are separated by a blank line.
* List items become ``- `` items; nested lists are indented two spaces per
  level. Ordered lists use the same dash marker (the protocol carries no list
  kind, and the chunker only needs the text).
* ``a[href]`` becomes ``[text](href)``. Script-capable targets
  (``javascript:``, ``vbscript:``, ``data:``) keep their text but are not
  emitted as links.
* ``script``, ``style``, ``noscript``, ``template``, ``nav``, ``header``,
  ``footer``, ``aside`` and ``form`` are dropped with their content. A dropped
  element left unclosed stops swallowing text at the closing tag of an
  enclosing element or at ``</body>``, so later body text still appears.
* A ``header`` or ``aside`` inside ``main`` or ``article`` is kept: it introduces or completes the
  content, and only one outside them belongs to the site (TEXT-721).
* A ``form`` with at least :data:`MIN_FORM_LINKS` links is kept: a filter form around a result
  list (TEXT-721).
* A ``form`` with its own ``h1`` text is kept: there the form is the content of the page (a shop's
  product page, a site built as one form), not a contact or search form (TEXT-717).
* ``pre`` keeps its newlines and spaces and is emitted as a fenced code block.
* ``title`` supplies :attr:`ParsedDocument.title` and is removed from the body.
* Runs of whitespace collapse to one space; ``br`` becomes a line break. A
  paragraph line whose output would start with ``#`` is escaped (``\\#``) so
  the chunker does not read it as an ATX heading.
* Simple tables (``table``/``thead``/``tbody``/``tfoot``/``tr``/``th``/``td``)
  become GFM pipe tables: the first row is the header (``th`` or not), then a
  ``---`` separator and one Markdown row per ``tr``. Backslashes then pipes in
  cell text are escaped (``\\\\``, ``\\|``), line breaks inside a cell collapse
  to spaces, and short rows are padded with empty cells to the widest row. A
  table with a nested table, a ``colspan``/``rowspan`` other than ``1``, a
  ``pre`` block in a cell or text outside its cells (e.g. ``caption``) falls
  back to the flattened form: each cell's text becomes its own paragraph. An
  unclosed table stays flattened too.

Caps and decoding:

* Bodies larger than ``max_bytes`` (default 5,000,000) raise
  :class:`~adapters.parser.ParseError` before any decoding.
* Only ``text/html`` and ``application/xhtml+xml`` are accepted; other media
  types raise ``ParseError``.
* Decoding uses the ``charset=`` parameter when present, else UTF-8, with
  ``errors="replace"``. An unknown codec raises ``ParseError``.
* ``pages`` is always empty; ``parser`` is ``"html"``.

The class is **unwired by design**: the CLI ``parse`` stage row wires it via
:func:`core.parse_chunk.parse_and_chunk`.

Scale: one body is held in memory, bounded by ``max_bytes``; the parsed
Markdown is proportional to the decoded input.
"""

from __future__ import annotations

import re
from collections import Counter
from html.parser import HTMLParser

from adapters.parser import ParsedDocument, ParseError

DEFAULT_MAX_BYTES = 5_000_000
MIN_FORM_LINKS = 5  # a contact or search form links a privacy text at most; a result list has more

_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_DROPPED_TAGS = frozenset(
    {"script", "style", "noscript", "template", "nav", "header", "footer", "aside", "form"}
)
_HEADINGS = {f"h{level}": level for level in range(1, 7)}
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "body",
        "dd",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "form",
        "header",
        "hr",
        "html",
        "main",
        "p",
        "pre",
        "section",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
    }
)
# Inside these a ``header`` or ``aside`` belongs to the content, not to the site (HTML standard).
_CONTENT_TAGS = frozenset({"main", "article"})
_UNSAFE_SCHEMES = ("javascript:", "vbscript:", "data:")
_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_HEADING_LINE = re.compile(r"^ {0,3}#")
_FENCE_RUN = re.compile(r"`+")
_SPACE_RUN = re.compile(r"\s+")
_HREF_NOISE = re.compile(r"[\s\x00-\x1f\x7f]+")
_NEWLINE_PADDING = re.compile(r" *\n *")


def _collapse(text: str) -> str:
    """Collapse whitespace inside one inline span, keeping line breaks."""
    text = _SPACE_RUN.sub(" ", text)
    text = _NEWLINE_PADDING.sub("\n", text)
    return text.strip()


def _escape_heading_lines(text: str) -> str:
    """Prefix paragraph lines the chunker would read as ATX headings."""
    return "\n".join(
        f"\\{line}" if _HEADING_LINE.match(line) else line for line in text.split("\n")
    )


def _fence_for(text: str) -> str:
    """Return a backtick fence longer than any run inside ``text``."""
    longest = max((len(run) for run in _FENCE_RUN.findall(text)), default=0)
    return "`" * max(3, longest + 1)


def _is_safe_href(href: str) -> bool:
    """Reject hrefs whose scheme can execute script when rendered."""
    normalised = _HREF_NOISE.sub("", href).lower()
    return not normalised.startswith(_UNSAFE_SCHEMES)


def _split_content_type(content_type: str) -> tuple[str, str | None]:
    """Return ``(media_type, charset)`` from a content type header value."""
    if not isinstance(content_type, str):
        raise ParseError("content type must be a string")
    pieces = content_type.split(";")
    media_type = pieces[0].strip().lower()
    if not media_type:
        raise ParseError("unsupported content type: content type must be non-blank")
    charset: str | None = None
    for piece in pieces[1:]:
        name, separator, value = piece.partition("=")
        if separator and name.strip().lower() == "charset":
            candidate = value.strip().strip('"').strip("'")
            if candidate:
                charset = candidate
    return media_type, charset


def _table_cell(text: str) -> str:
    """Return one cell's text safe for a single GFM table row."""
    return _SPACE_RUN.sub(" ", text).strip().replace("\\", "\\\\").replace("|", "\\|")


def _render_table(rows: list[list[str]]) -> str:
    """Render rows as a GFM pipe table, first row as header."""
    width = max(len(row) for row in rows)
    padded = [row + [""] * (width - len(row)) for row in rows]
    lines = [" ".join(["|", *(f"{cell} |" for cell in padded[0])])]
    lines.append("| " + " | ".join(["---"] * width) + " |")
    lines.extend(" ".join(["|", *(f"{cell} |" for cell in row)]) for row in padded[1:])
    return "\n".join(lines)


class _Table:
    """Rows collected for one open ``table`` element."""

    def __init__(self, start: int, *, complex_: bool) -> None:
        self.start = start
        self.complex = complex_
        self.rows: list[list[str]] = []
        self.row: list[str] | None = None
        self.cell_start: int | None = None
        self.claimed = start


class _OpenTags:
    """The open elements, each with a count, so that a page of unclosed tags costs no rescans."""

    def __init__(self) -> None:
        self._tags: list[str] = []
        self._count: Counter[str] = Counter()

    def __len__(self) -> int:
        return len(self._tags)

    def open(self, tag: str) -> None:
        self._tags.append(tag)
        self._count[tag] += 1

    def close(self, tag: str) -> int | None:
        """Close the innermost ``tag`` with all inside it; its depth, or ``None`` if not open."""
        if not self._count[tag]:
            return None
        while True:
            last = self._tags.pop()
            self._count[last] -= 1
            if last == tag:
                return len(self._tags)

    def drops(self, tag: str) -> bool:
        """Whether a ``tag`` opened here is dropped; forms are judged apart."""
        if tag in {"header", "aside"}:
            return not any(self._count[outer] for outer in _CONTENT_TAGS)
        return tag in _DROPPED_TAGS


class _ContentForms(HTMLParser):
    """Find the forms, numbered in document order, with an ``h1`` with text or many links."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._open = _OpenTags()
        # Per open element: the innermost form (-1 for none), and whether it is in a dropped part.
        self._state: list[tuple[int, bool]] = []
        self._outer: list[int] = []  # per form: the form around it, or -1
        self._links: list[int] = []  # per form: its links, those in dropped parts aside
        self._titled: list[bool] = []  # per form: whether it has an h1 with text
        self._h1_form = -1  # innermost form around the open h1, until its first text

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID_TAGS:
            return
        form, dropped = self._state[-1] if self._state else (-1, False)
        if tag == "form":
            self._outer.append(form)
            self._links.append(0)
            self._titled.append(False)
            form = len(self._outer) - 1
        else:
            dropped = dropped or self._open.drops(tag)
        self._open.open(tag)
        self._state.append((form, dropped))
        if form < 0 or dropped:
            return
        if tag == "h1":
            self._h1_form = form
        elif tag == "a":
            self._links[form] += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"h1", "form"}:
            self._h1_form = -1
        depth = self._open.close(tag)
        if depth is not None:
            del self._state[depth:]

    def handle_data(self, data: str) -> None:
        if self._h1_form >= 0 and data.strip():
            self._titled[self._h1_form] = True
            self._h1_form = -1

    def kept(self) -> set[int]:
        """The forms to keep; what an inner form holds, the forms around it hold too."""
        links, titled = list(self._links), list(self._titled)
        for form in range(len(links) - 1, -1, -1):  # an inner form has the higher number
            outer = self._outer[form]
            if outer >= 0:
                links[outer] += links[form]
                titled[outer] = titled[outer] or titled[form]
        return {n for n, count in enumerate(links) if titled[n] or count >= MIN_FORM_LINKS}


def _content_forms(text: str) -> set[int]:
    """Numbers of the forms to keep; a page that can have none is not read twice."""
    lowered = text.lower()
    if "<form" not in lowered:
        return set()
    if "<h1" not in lowered and not any(
        part.partition("</form")[0].count("<a ") >= MIN_FORM_LINKS
        for part in lowered.split("<form")[1:]
    ):
        return set()
    scan = _ContentForms()
    scan.feed(text)
    scan.close()
    return scan.kept()


class _MarkdownBuilder(HTMLParser):
    """Collect ATX Markdown blocks from one HTML body; ``forms`` are the forms to keep."""

    def __init__(self, forms: set[int]) -> None:
        super().__init__(convert_charrefs=True)
        self._kept_forms = forms
        self._form_count = 0
        self.blocks: list[tuple[str, str]] = []
        self._inline = ""
        self._heading: int | None = None
        self._list_level: int | None = None
        self._list_depth = 0
        self._title_parts: list[str] = []
        self._title: str | None = None
        self._in_title = False
        self._in_head = False
        self._open_tags = _OpenTags()
        self._drop_start: int | None = None
        self._in_pre = False
        self._pre_parts: list[str] = []
        self._links: list[tuple[int, str]] = []
        self._tables: list[_Table] = []

    @property
    def title(self) -> str | None:
        return self._title

    def _close_element(self, tag: str) -> None:
        """Pop ``tag`` and anything above it, ending a drop at an ancestor."""
        depth = self._open_tags.close(tag)
        if depth is not None and self._drop_start is not None and depth <= self._drop_start:
            self._drop_start = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag not in _VOID_TAGS:
            self._open_tags.open(tag)
        depth = len(self._open_tags) - 1
        kept_form = tag == "form" and self._form_count in self._kept_forms
        self._form_count += tag == "form"
        if self._drop_start is not None:
            return
        if self._open_tags.drops(tag) and not kept_form:
            self._drop_start = depth
            return
        if tag == "pre":
            self._flush_pending()
            self._in_pre = True
            self._pre_parts = []
            return
        if self._in_pre:
            if tag == "br":
                self._pre_parts.append("\n")
            return
        if self._in_title:
            return
        if tag == "title":
            self._in_title = True
            self._title_parts = []
            return
        if tag == "head":
            self._in_head = True
            return
        if self._in_head:
            return
        if tag in _HEADINGS:
            self._flush_pending()
            self._heading = _HEADINGS[tag]
            return
        if tag in {"ul", "ol"}:
            self._flush_pending()
            self._list_depth += 1
            return
        if tag == "li":
            self._flush_pending()
            self._list_level = self._list_depth
            return
        if tag == "br":
            self._inline += "\n"
            return
        if tag == "a":
            href = dict(attrs).get("href")
            if href is not None and _is_safe_href(href):
                self._links.append((len(self._inline), href.strip()))
            return
        if tag in _BLOCK_TAGS:
            self._flush_pending()
        if tag == "table":
            for table in self._tables:
                table.complex = True
            self._tables.append(_Table(len(self.blocks), complex_=bool(self._tables)))
        elif self._tables and tag in {"tr", "td", "th"}:
            self._table_start(tag, attrs)

    def _table_start(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        table = self._tables[-1]
        self._end_cell(table)
        if tag == "tr":
            self._end_row(table)
            table.row = []
            return
        for name, value in attrs:
            if name in {"colspan", "rowspan"} and (value or "").strip() not in {"", "1"}:
                table.complex = True
        if len(self.blocks) != table.claimed:
            table.complex = True
        if table.row is None:
            table.row = []
        table.cell_start = len(self.blocks)

    def _end_cell(self, table: _Table) -> None:
        if table.cell_start is None:
            return
        self._flush_pending()
        blocks = self.blocks[table.cell_start :]
        if any(kind == "code" for kind, _ in blocks):
            table.complex = True
        if table.row is not None:
            table.row.append(_table_cell(" ".join(text for _, text in blocks)))
        table.cell_start = None
        table.claimed = len(self.blocks)

    def _end_row(self, table: _Table) -> None:
        if table.row is not None:
            if table.row:
                table.rows.append(table.row)
            table.row = None

    def _end_table(self) -> None:
        table = self._tables.pop()
        self._end_cell(table)
        self._end_row(table)
        if len(self.blocks) != table.claimed:
            table.complex = True
        if table.complex:
            return
        del self.blocks[table.start :]
        if table.rows:
            self.blocks.append(("table", _render_table(table.rows)))

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag not in _VOID_TAGS:
            self._close_element(tag)
        if tag == "pre" and self._in_pre:
            self._flush_pre()
            return
        if self._in_pre:
            return
        if tag == "title" and self._in_title:
            self._in_title = False
            title = _collapse("".join(self._title_parts))
            self._title = title or None
            return
        if self._in_title:
            return
        if self._drop_start is not None:
            return
        if tag == "head":
            self._in_head = False
            return
        if self._in_head:
            return
        if tag in _HEADINGS:
            self._flush_pending()
            self._heading = None
            return
        if tag in {"ul", "ol"}:
            self._flush_pending()
            if self._list_depth:
                self._list_depth -= 1
            self._list_level = self._list_depth or None
            return
        if tag == "li":
            self._flush_pending()
            self._list_level = None
            return
        if tag == "a":
            self._close_link()
            return
        if tag in _BLOCK_TAGS:
            self._flush_pending()
        if self._tables:
            if tag == "table":
                self._end_table()
            elif tag in {"td", "th"}:
                self._end_cell(self._tables[-1])
            elif tag == "tr":
                table = self._tables[-1]
                self._end_cell(table)
                self._end_row(table)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
            return
        if self._drop_start is not None or self._in_head:
            return
        if self._in_pre:
            self._pre_parts.append(data)
            return
        self._inline += _SPACE_RUN.sub(" ", data)

    def _close_link(self) -> None:
        if not self._links:
            return
        start, href = self._links.pop()
        raw = self._inline[start:]
        leading = raw[: len(raw) - len(raw.lstrip())]
        trailing = raw[len(raw.rstrip()) :]
        inner = raw.strip()
        if inner:
            prefix = " " if leading else ""
            suffix = " " if trailing else ""
            replacement = f"{prefix}[{inner}]({href}){suffix}"
        else:
            replacement = " " if leading or trailing else ""
        self._inline = self._inline[:start] + replacement

    def _flush_pre(self) -> None:
        text = "".join(self._pre_parts).rstrip("\n")
        self._in_pre = False
        self._pre_parts = []
        if not text.strip():
            return
        fence = _fence_for(text)
        self.blocks.append(("code", f"{fence}\n{text}\n{fence}"))

    def _flush_pending(self) -> None:
        raw = self._inline
        self._inline = ""
        text = _collapse(raw)
        if not text:
            return
        if self._heading is not None:
            self.blocks.append(("heading", f"{'#' * self._heading} {text}"))
        elif self._list_level is not None:
            indent = "  " * (self._list_level - 1)
            body = ("\n" + indent + "  ").join(text.split("\n"))
            self.blocks.append(("item", f"{indent}- {body}"))
        else:
            self.blocks.append(("paragraph", _escape_heading_lines(text)))

    def markdown(self) -> str:
        if self._in_pre:
            self._flush_pre()
        self._flush_pending()
        parts: list[str] = []
        previous: str | None = None
        for kind, text in self.blocks:
            if parts:
                parts.append("\n" if kind == "item" and previous == "item" else "\n\n")
            parts.append(text)
            previous = kind
        return "".join(parts)


class HtmlParser:
    """Convert one HTML body to Markdown without external dependencies."""

    def __init__(self, *, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
            raise ValueError("max_bytes must be a positive integer")
        self._max_bytes = max_bytes

    def parse(self, body: bytes, *, content_type: str, url: str) -> ParsedDocument:
        if not isinstance(body, bytes):
            raise ParseError("body must be bytes")
        if not isinstance(url, str):
            raise ParseError("url must be a string")
        media_type, charset = _split_content_type(content_type)
        if media_type not in _HTML_TYPES:
            raise ParseError(f"unsupported content type: {content_type!r}")
        if len(body) > self._max_bytes:
            raise ParseError(f"body exceeds max_bytes ({self._max_bytes})")
        codec = charset or "utf-8"
        try:
            text = body.decode(codec, errors="replace")
        except (LookupError, TypeError, ValueError):
            raise ParseError(f"unknown charset: {codec!r}") from None
        if not isinstance(text, str):
            raise ParseError(f"unsupported charset: {codec!r}")
        builder = _MarkdownBuilder(_content_forms(text))
        builder.feed(text)
        builder.close()
        return ParsedDocument(
            markdown=builder.markdown(),
            pages=(),
            title=builder.title,
            parser="html",
        )
