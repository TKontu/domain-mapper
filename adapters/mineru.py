"""MinerU client: PDF bytes to Markdown pages (SO-01), a :class:`~adapters.parser.Parser`.

Contract read from the source and ``docs/en/reference/output_files.md`` of **MinerU 3.4.5** (tag
``mineru-3.4.5-released``), the last 3.x release. MinerU 4 removed the ``mineru-api`` command and
``POST /file_parse`` (its ``/v1/file_parse`` wrapper answers with a ZIP), so ``MINERU_URL`` must
point at a 3.x ``mineru-api`` server.

:class:`MineruParser` posts one multipart form to ``{base_url}/file_parse``: the file, under a
neutral name, with ``return_content_list=true``, the page range, and ``image_analysis=false``
(text a model writes about a picture is not text of the document). The server answers when the
parse is done, with ``results.<file stem>.content_list``: a JSON string holding a flat list of
blocks in reading order, each with ``type`` and a 0-based ``page_idx``.

Pages are numbered 1..n, n being the last page with a block; a page without content is an empty
page. Headings (``text_level``), lists, captions, footnotes, code and formulas become Markdown. A
table (HTML in ``table_body``) becomes one pipe table in which a spanning cell is repeated in each
place it covers. Running headers, footers, page numbers and margin text are left out, as in
MinerU's own Markdown, and so is any description of an image or chart.

Bounds, checked here because the server has none: the body is at most ``max_bytes``; the server is
asked for one page more than ``max_pages``, so a longer document keeps its first ``max_pages``
pages and logs a warning; the raw response body is capped at ``max_response_bytes`` (default
:data:`MAX_RESPONSE_BYTES`, 32 MiB) in addition to the transport's own cap and timeout
(``app/cli.py``); transient HTTP statuses (:data:`TRANSIENT_STATUSES`: 408, 429, 500, 502, 503,
504) are retried at most once after ``retry_delay`` seconds. One document is in memory at a time.

Every failure is a :class:`MineruError`. Neither it nor ``repr`` carries the server's address.
``from_env`` reads ``MINERU_URL``. Production callers: ``landscape crawl`` with
``crawl.max_documents`` above 0, and ``landscape rechunk`` when ``MINERU_URL`` is set.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
import uuid
from collections.abc import Callable, Mapping
from html.parser import HTMLParser
from typing import Any, Final
from urllib.parse import urlsplit

from adapters.fetcher import DEFAULT_MAX_BYTES, FetchError
from adapters.parser import ParsedDocument, ParsedPage, ParseError, Parser

__all__ = [
    "DEFAULT_RETRY_DELAY_SECONDS",
    "MAX_RESPONSE_BYTES",
    "MineruError",
    "MineruParser",
    "TRANSIENT_STATUSES",
]

MAX_RESPONSE_BYTES: Final = 32 * 1024 * 1024
DEFAULT_RETRY_DELAY_SECONDS: Final = 1.0
TRANSIENT_STATUSES: Final = frozenset({408, 429, 500, 502, 503, 504})

_ENV_VAR: Final = "MINERU_URL"
_MAX_PAGES: Final = 100
"""Default page cap: above usual terms, certificates and brochures, and it bounds parse time."""
_PDF_TYPES: Final = frozenset({"application/pdf", "application/x-pdf"})
_FURNITURE: Final = frozenset({"header", "footer", "page_number", "aside_text"})
_MAX_SPAN: Final = 100
_MAX_TABLE_CELLS: Final = 20_000
_LOG = logging.getLogger(__name__)

_Post = Callable[[str, bytes, Mapping[str, str]], tuple[int, bytes]]


class MineruError(ParseError):
    """A document MinerU cannot parse, or a server that does not answer as expected."""


def _text(value: object) -> str:
    """``value`` as storable text: no NUL, no lone surrogate (PostgreSQL refuses both)."""
    if not isinstance(value, str):
        return ""
    return value.replace("\0", "").encode("utf-8", "replace").decode("utf-8").strip()


def _texts(value: object) -> list[str]:
    return [_text(item) for item in value] if isinstance(value, list) else [_text(value)]


class _TableReader(HTMLParser):
    """Collect ``(text, colspan, rowspan)`` cells per row; a nested table joins its outer cell."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[tuple[str, int, int]]] = []
        self._depth = 0
        self._cell: list[str] | None = None
        self._spans = (1, 1)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._depth += 1
        elif self._depth > 1 or tag == "br":
            self.handle_data(" ")
        elif tag == "tr":
            self._end_cell()
            self.rows.append([])
        elif tag in ("td", "th"):
            self._end_cell()
            values = dict(attrs)
            self._spans = (_span(values.get("colspan")), _span(values.get("rowspan")))
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "table":
            self._depth -= 1
        if self._depth <= 1 and tag in ("td", "th", "tr", "table"):
            self._end_cell()

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def _end_cell(self) -> None:
        if self._cell is not None:
            if not self.rows:
                self.rows.append([])
            self.rows[-1].append((" ".join("".join(self._cell).split()), *self._spans))
            self._cell = None


def _span(value: str | None) -> int:
    try:
        return min(max(int(value or 1), 1), _MAX_SPAN)
    except ValueError:
        return 1


def _table(html: str) -> str:
    """One pipe table; spanning cells are repeated, short rows padded."""
    reader = _TableReader()
    reader.feed(html)
    reader.close()
    if sum(c * r for row in reader.rows for _, c, r in row) > _MAX_TABLE_CELLS:
        reader.rows = [[(text, 1, 1) for text, _, _ in row] for row in reader.rows]
    grid: list[dict[int, str]] = [{} for _ in reader.rows]
    for y, row in enumerate(reader.rows):
        x = 0
        for text, colspan, rowspan in row:
            while x in grid[y]:
                x += 1
            for below in grid[y : y + rowspan]:
                for column in range(x, x + colspan):
                    below.setdefault(column, text)
            x += colspan
    width = max((max(cells) + 1 for cells in grid if cells), default=0)
    if not width:
        return ""
    if width * len(grid) > _MAX_TABLE_CELLS:  # one very wide row: do not pad the others to it
        rows = [[cells[x] for x in sorted(cells)] for cells in grid if cells]
    else:
        rows = [[cells.get(x, "") for x in range(width)] for cells in grid if cells]
    lines = [
        "| " + " | ".join(c.replace("\\", "\\\\").replace("|", "\\|") for c in row) + " |"
        for row in rows
    ]
    lines.insert(1, "|" + " --- |" * len(rows[0]))
    return "\n".join(lines)


def _block(entry: Mapping[str, Any]) -> str:
    """Markdown of one content-list block; empty when it holds no text of the document."""
    kind = entry.get("type")
    if kind in _FURNITURE:
        return ""
    if kind == "list":
        return "\n".join(f"- {item}" for item in _texts(entry.get("list_items")) if item)
    if kind in ("table", "image", "chart", "code"):
        body = ""
        if kind == "table":
            body = _table(_text(entry.get("table_body")))
        elif kind == "code":
            body = _text(entry.get("code_body"))
        captions = _texts(entry.get(f"{kind}_caption"))
        footnotes = _texts(entry.get(f"{kind}_footnote"))
        return "\n\n".join(part for part in (*captions, body, *footnotes) if part)
    text = _text(entry.get("text"))
    level = entry.get("text_level")
    if text and isinstance(level, int) and level > 0:
        return f"{'#' * min(level, 6)} {' '.join(text.split())}"
    return text


def _multipart(body: bytes, fields: Mapping[str, str]) -> tuple[bytes, str]:
    """Encode ``body`` as the form file ``files`` plus ``fields``; return it and its type."""
    boundary = uuid.uuid4().hex
    head = "".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
        for name, value in fields.items()
    )
    head += (
        f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="document.pdf"'
        "\r\nContent-Type: application/pdf\r\n\r\n"
    )
    encoded = b"".join((head.encode(), body, f"\r\n--{boundary}--\r\n".encode()))
    return encoded, f"multipart/form-data; boundary={boundary}"


def _require_positive_int(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1")
    return value


def _validate_retry_delay(retry_delay: float) -> float:
    if (
        isinstance(retry_delay, bool)
        or not isinstance(retry_delay, (int, float))
        or not math.isfinite(retry_delay)
        or retry_delay < 0
    ):
        raise ValueError("retry_delay must be a finite number of seconds >= 0")
    return float(retry_delay)


class MineruParser:
    """Parse PDFs with a MinerU 3.x ``mineru-api`` server; see the module docstring."""

    def __init__(
        self,
        base_url: str,
        transport: _Post,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_pages: int = _MAX_PAGES,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        retry_delay: float = DEFAULT_RETRY_DELAY_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        try:
            parts = urlsplit(base_url)
            usable = parts.scheme in ("http", "https") and bool(parts.hostname)
        except ValueError:
            usable = False
        if not usable:
            raise ValueError(f"{_ENV_VAR} must be an http(s) URL")
        self._url = f"{base_url.rstrip('/')}/file_parse"
        self._transport = transport
        self._max_bytes = _require_positive_int(max_bytes, "max_bytes")
        self._max_pages = _require_positive_int(max_pages, "max_pages")
        self._max_response_bytes = _require_positive_int(max_response_bytes, "max_response_bytes")
        self._retry_delay = _validate_retry_delay(retry_delay)
        self._sleep = sleep

    @classmethod
    def from_env(
        cls,
        transport: _Post,
        *,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        retry_delay: float = DEFAULT_RETRY_DELAY_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> MineruParser:
        """Build from ``MINERU_URL``; raise ``ValueError`` when it is unset, blank or unusable."""
        base_url = os.environ.get(_ENV_VAR, "").strip()
        if not base_url:
            raise ValueError(f"{_ENV_VAR} is not set; set it to the MinerU API base URL")
        return cls(
            base_url,
            transport,
            max_response_bytes=max_response_bytes,
            retry_delay=retry_delay,
            sleep=sleep,
        )

    def __repr__(self) -> str:  # never expose the instance URL
        return "MineruParser(<base_url hidden>)"

    def parse(self, body: bytes, *, content_type: str, url: str) -> ParsedDocument:
        """Parse one PDF; ``url`` is not sent to the server."""
        if content_type.split(";")[0].strip().lower() not in _PDF_TYPES:
            raise MineruError("unsupported content type")
        if b"%PDF-" not in body[:1024]:
            raise MineruError("body is not a PDF")
        if len(body) > self._max_bytes:
            raise MineruError(f"body exceeds {self._max_bytes} bytes")
        pages = self._pages(self._content_list(self._post(body)))
        return ParsedDocument(
            markdown="\n\n".join(page.markdown for page in pages if page.markdown),
            pages=pages,
            title=None,
            parser="mineru",
        )

    def _post_once(self, form: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        try:
            return self._transport(self._url, form, headers)
        except FetchError as exc:  # the transport's own messages hold no address
            raise MineruError(str(exc)) from None
        except Exception as exc:  # noqa: BLE001 - any transport failure is a failed parse
            raise MineruError(f"parser service failed: {type(exc).__name__}") from None

    def _post(self, body: bytes) -> bytes:
        form, form_type = _multipart(
            body,
            {
                "return_md": "false",
                "return_content_list": "true",
                "image_analysis": "false",
                "start_page_id": "0",
                "end_page_id": str(self._max_pages),  # 0-based and inclusive: one page over the cap
            },
        )
        headers = {"Content-Type": form_type, "Accept": "application/json"}
        status, response = self._post_once(form, headers)
        if status in TRANSIENT_STATUSES:
            self._sleep(self._retry_delay)
            status, response = self._post_once(form, headers)
        if status != 200:
            raise MineruError(f"HTTP {status}")
        if len(response) > self._max_response_bytes:
            raise MineruError(f"response exceeds {self._max_response_bytes} bytes")
        return response

    @staticmethod
    def _content_list(response: bytes) -> list[Any]:
        try:
            (result,) = json.loads(response)["results"].values()
            blocks = json.loads(result["content_list"])
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise MineruError("response holds no content list") from None
        if not isinstance(blocks, list):
            raise MineruError("response holds no content list")
        return blocks

    def _pages(self, blocks: list[Any]) -> tuple[ParsedPage, ...]:
        pages: list[list[str]] = []
        cut = False
        for entry in blocks:
            index = entry.get("page_idx") if isinstance(entry, dict) else None
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise MineruError("content list has a block without a page")
            if index >= self._max_pages:
                cut = True
                continue
            while len(pages) <= index:
                pages.append([])
            if markdown := _block(entry):
                pages[index].append(markdown)
        if cut:
            _LOG.warning("document has more than %d pages; the rest is not read", self._max_pages)
        return tuple(
            ParsedPage(number, "\n\n".join(parts)) for number, parts in enumerate(pages, start=1)
        )


def _conforms() -> Parser:
    """Static check: mypy rejects this if the adapter drifts from the protocol."""
    return MineruParser("http://mineru.invalid", lambda url, body, headers: (200, b""))
