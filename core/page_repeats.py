"""Pages of one entity crawl that only repeat a page the crawl already has (CRAWL-711).

Some sites answer many addresses with one page, mostly the start page, with or without a redirect.
:class:`TakenPages` remembers the pages one entity crawl took. A fetched HTML page repeats one of
them when it has the same

* final address (:func:`core.links.entity_crawl_key`, with the query kept), or
* raw bytes, or
* title and extracted text (``HtmlParser``; whitespace collapsed, link targets included).

The text test matters most. In the stores measured for docs/runs/CRAWL-711.md the page fetcher
never reported a redirect to another address, and the largest case had other bytes on every
request. A page without text is compared by address and bytes only. Near-equal text is not a
repeat: there it would have dropped pages of different products that share their description.

:class:`RepeatFilter` is the :class:`~adapters.fetcher.Fetcher` that stops a repeat before anything
of it is stored, as ``ExcludingFetcher`` does for excluded domains. PDFs do not pass it.

Scale: at most three 32-byte digests and one address per page taken, so bounded by the page limit;
no body is held. Each HTML page is parsed once more than before.

Production callers: ``_Crawler.crawl`` and ``_crawl_entity`` in ``app/cli.py``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Final
from urllib.parse import urlsplit

from adapters.fetcher import Fetcher, FetchResult
from adapters.html_parser import HtmlParser
from core.links import entity_crawl_key

MAX_REPEATS_IN_A_ROW: Final = 10
"""A crawl past its page limit ends here. The longest run of repeats with a new page after it was 4
in the 193 measured entity crawls."""


class RepeatedPageError(Exception):
    """A fetched page repeats the one taken from ``first``; nothing of it was stored."""

    def __init__(self, result: FetchResult, first: str) -> None:
        super().__init__("repeated page")
        self.result = result
        self.first = first


class TakenPages:
    """The pages one entity crawl took, and how many fetched pages repeated one of them."""

    def __init__(self, primary_domain: str) -> None:
        self._primary_domain = primary_domain
        self._parser = HtmlParser()
        self._first: dict[bytes, str] = {}  # digest -> address of the page taken
        self.repeats = 0
        self.not_stored = 0
        self.in_a_row = 0  # repeats since the last new page; a failed address changes nothing

    def keys(self, result: FetchResult) -> tuple[bytes, ...]:
        """What identifies the page of ``result``, its address first; empty if it is not HTML."""
        if "html" not in result.content_type.lower():
            return ()
        address = entity_crawl_key(result.final_url, self._primary_domain) or result.final_url
        parts = [
            ["address", address, urlsplit(result.final_url).query],
            ["bytes", hashlib.sha256(result.body_bytes).hexdigest()],
        ]
        try:
            page = self._parser.parse(
                result.body_bytes, content_type=result.content_type, url=result.final_url
            )
        except Exception:  # noqa: BLE001 - reported by the ingest of the page, which parses again
            page = None
        if page is not None and (text := " ".join(page.markdown.split())):
            parts.append(["text", page.title or "", text])
        return tuple(hashlib.sha256(json.dumps(part).encode()).digest() for part in parts)

    def first(self, keys: tuple[bytes, ...]) -> str | None:
        """The address of the page taken that has one of ``keys``."""
        return next((self._first[key] for key in keys if key in self._first), None)

    def take(self, url: str, keys: tuple[bytes, ...]) -> None:
        """Record a new page. A repeat is not recorded: its own text may not be stored."""
        self.in_a_row = 0
        for key in keys:
            self._first.setdefault(key, url)

    def repeat(self, *, stored: bool) -> None:
        """Count a repeat."""
        self.repeats += 1
        self.in_a_row += 1
        self.not_stored += not stored


class RepeatFilter:
    """A :class:`~adapters.fetcher.Fetcher` that raises :class:`RepeatedPageError` for a repeat.

    A repeat whose final address was not taken and for which ``keep(final_url)`` is true is returned
    like any page. ``keys`` and ``first`` describe the last page returned; ``first`` is None for a
    new one."""

    def __init__(self, inner: Fetcher, taken: TakenPages, keep: Callable[[str], bool]) -> None:
        self._inner = inner
        self._taken = taken
        self._keep = keep
        self.keys: tuple[bytes, ...] = ()
        self.first: str | None = None

    def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
        self.keys, self.first = (), None
        result = self._inner.fetch(url, render_js=render_js)
        if 200 <= result.status <= 299:  # any other answer is not a page: the ingest skips it
            self.keys = self._taken.keys(result)
            self.first = self._taken.first(self.keys)
            if self.first is not None:
                same_address = self._taken.first(self.keys[:1]) is not None
                if same_address or not self._keep(result.final_url):
                    raise RepeatedPageError(result, self.first)
        return result
