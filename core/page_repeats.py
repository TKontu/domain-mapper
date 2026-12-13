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

The HTML parser is injected (``read``), so this module imports no adapter.

Scale: at most three 32-byte digests and one address per page taken, so bounded by the page limit;
no body is held. Each HTML page is parsed once more than before.

Production callers: ``_crawl_entity``, ``_Crawler.crawl`` and ``_RepeatFilter`` in ``app/cli.py``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Final
from urllib.parse import urlsplit

from core.links import entity_crawl_key

MAX_REPEATS_IN_A_ROW: Final = 10
"""A crawl past its page limit ends here. The longest run of repeats with a new page after it was 4
in the 193 measured entity crawls."""


class TakenPages:
    """The pages one entity crawl took, and how many fetched pages repeated one of them.

    ``read(body, content_type, url)`` gives the title and the extracted text of an HTML page."""

    def __init__(
        self, primary_domain: str, read: Callable[[bytes, str, str], tuple[str | None, str]]
    ) -> None:
        self._primary_domain = primary_domain
        self._read = read
        self._first: dict[bytes, str] = {}  # digest -> address of the page taken
        self.repeats = 0
        self.not_stored = 0
        self.in_a_row = 0  # repeats since the last new page; a failed address changes nothing

    def keys(self, body: bytes, content_type: str, final_url: str) -> tuple[bytes, ...]:
        """What identifies a fetched page, its final address first; empty if it is not HTML."""
        if "html" not in content_type.lower():
            return ()
        address = entity_crawl_key(final_url, self._primary_domain) or final_url
        parts = [
            ["address", address, urlsplit(final_url).query],
            ["bytes", hashlib.sha256(body).hexdigest()],
        ]
        try:
            title, text = self._read(body, content_type, final_url)
        except Exception:  # noqa: BLE001 - reported by the ingest of the page, which parses again
            title, text = None, ""
        if text := " ".join(text.split()):
            parts.append(["text", title or "", text])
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
