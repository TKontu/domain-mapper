"""In-process text-layer PDF parser (SO-01), tried before MinerU.

:class:`TextLayerParser` reads the embedded text of a born-digital PDF with ``pypdf``, offline and
without a server. Pages are numbered 1..n as with :class:`~adapters.mineru.MineruParser`; each
page's text becomes that page's Markdown (plain paragraphs: no headings or tables are rebuilt).

"Usable text" threshold: the document is used only when its pages hold on average at least
:data:`MIN_CHARS_PER_PAGE` non-white-space characters. Below it (a scan, an image-only page set,
a cover sheet with a few words) or when ``pypdf`` cannot read the body, :class:`TextLayerUnusable`
is raised and the caller (``app/cli.py:_ParserByType``) falls back to MinerU.

Bound: one document in memory; at most ``max_pages`` pages (default as MinerU's cap) are read, the
rest is dropped with a log warning; bodies over ``max_bytes`` are refused before reading.
Production caller: ``app/cli.py:_ParserByType`` (crawl and rechunk).
"""

from __future__ import annotations

import io
import logging
from typing import Final

from adapters.fetcher import DEFAULT_MAX_BYTES
from adapters.mineru import _MAX_PAGES
from adapters.parser import ParsedDocument, ParsedPage, ParseError

_LOG = logging.getLogger(__name__)

MIN_CHARS_PER_PAGE: Final = 100
"""Average non-white-space characters per page below which the text layer is not used."""

_PDF_TYPES: Final = frozenset({"application/pdf"})


class TextLayerUnusable(ParseError):
    """The PDF has no usable text layer; parse it with another parser."""


def _require_positive_int(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


class TextLayerParser:
    """A :class:`~adapters.parser.Parser` for PDFs with embedded text; see the module docstring."""

    def __init__(
        self,
        *,
        min_chars_per_page: int = MIN_CHARS_PER_PAGE,
        max_pages: int = _MAX_PAGES,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        self._min_chars = _require_positive_int(min_chars_per_page, "min_chars_per_page")
        self._max_pages = _require_positive_int(max_pages, "max_pages")
        self._max_bytes = _require_positive_int(max_bytes, "max_bytes")

    def parse(self, body: bytes, *, content_type: str, url: str) -> ParsedDocument:
        """Parse one PDF's text layer or raise :class:`TextLayerUnusable`."""
        if not isinstance(content_type, str):
            raise ParseError("content_type must be a string")
        if not isinstance(body, bytes):
            raise ParseError("body must be bytes")
        if content_type.split(";")[0].strip().lower() not in _PDF_TYPES:
            raise ParseError("unsupported content type")
        if len(body) > self._max_bytes:
            raise TextLayerUnusable(f"body exceeds {self._max_bytes} bytes")
        texts = self._texts(body)
        chars = sum(len("".join(text.split())) for text in texts)
        if not texts or chars < self._min_chars * len(texts):
            raise TextLayerUnusable("text layer below the usable threshold")
        pages = tuple(
            ParsedPage(number, _markdown(text)) for number, text in enumerate(texts, start=1)
        )
        return ParsedDocument(
            markdown="\n\n".join(page.markdown for page in pages if page.markdown),
            pages=pages,
            title=None,
            parser="pdf_text",
        )

    def _texts(self, body: bytes) -> list[str]:
        from pypdf import PdfReader  # local: keeps CLI start-up free of the import

        try:
            reader = PdfReader(io.BytesIO(body))
            total = len(reader.pages)
            if total > self._max_pages:
                _LOG.warning(
                    "document has more than %d pages; the rest is not read", self._max_pages
                )
            return [
                reader.pages[i].extract_text() or "" for i in range(min(total, self._max_pages))
            ]
        except Exception as exc:  # noqa: BLE001 - any reader failure means "not usable"
            raise TextLayerUnusable(f"text layer unreadable: {type(exc).__name__}") from None


def _markdown(text: str) -> str:
    """Collapse each line's white space; blank lines separate paragraphs."""
    lines = [" ".join(line.split()) for line in text.splitlines()]
    paragraphs: list[str] = []
    current: list[str] = []
    for line in lines:
        if line:
            current.append(line)
        elif current:
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))
    return "\n\n".join(paragraphs)
